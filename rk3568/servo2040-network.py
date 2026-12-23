#!/usr/bin/env python3
"""Manage Wi-Fi provisioning and the recovery AP independently of robot motion."""

import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
from contextlib import suppress
import re
import secrets
import socketserver
import subprocess
from threading import Lock, Thread
import time
from uuid import NAMESPACE_DNS, uuid4, uuid5


STATE = Path("/var/lib/servo2040-network")
SOCKET = Path("/run/servo2040-network/control.sock")
AP_INTERFACE = "servoap0"
AP_ADDRESS = "192.168.77.1"
BOOT_GRACE = 25
RETRY_SECONDS = 45
AP_GRACE = 20
NM = "org.freedesktop.NetworkManager"


class NetworkError(Exception):
    pass


def command(*args, timeout=5):
    try:
        result = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NetworkError(f"{Path(args[0]).name} 暂不可用。") from error
    if result.returncode:
        raise NetworkError(f"{Path(args[0]).name} 操作失败。")
    return result.stdout


def write_file(path, content):
    pending = path.with_suffix(".tmp")
    pending.write_text(content, encoding="utf-8")
    pending.replace(path)


def parse_wifi(payload):
    ssid, password, hidden = payload.get("ssid"), payload.get("password"), payload.get("hidden", False)
    if not isinstance(ssid, str) or any(ord(ch) < 32 for ch in ssid) or not 1 <= len(ssid.encode()) <= 32:
        raise NetworkError("Wi-Fi 名称需要为 1–32 个 UTF-8 字节。")
    if not isinstance(password, str) or (password and not (
        re.fullmatch(r"[ -~]{8,63}", password) or re.fullmatch(r"[0-9A-Fa-f]{64}", password)
    )):
        raise NetworkError("WPA 密码须为 8–63 个可打印英文字符，或 64 位十六进制密钥。开放网络留空。")
    if type(hidden) is not bool:
        raise NetworkError("隐藏网络设置无效。")
    return ssid, password, hidden


def nm_fields(line):
    fields, value, escaped = [], [], False
    for ch in line:
        if escaped:
            value.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == ":":
            fields.append("".join(value))
            value = []
        else:
            value.append(ch)
    return fields + ["".join(value)]


class NetworkManager:
    def __init__(self, station):
        self.station = station

    def save(self, uuid, iface, ssid, password, hidden=False, ap=False):
        # Add/update the NetworkManager profile over D-Bus so secrets never enter process arguments.
        import dbus

        bus = dbus.SystemBus()
        api = dbus.Interface(bus.get_object(NM, "/org/freedesktop/NetworkManager/Settings"), NM + ".Settings")
        profile = {
            "connection": {"id": "Servo2040 Recovery" if ap else "Servo2040 Wi-Fi", "uuid": uuid,
                           "type": "802-11-wireless", "interface-name": iface, "autoconnect": not ap},
            "802-11-wireless": {"ssid": dbus.ByteArray(ssid.encode()), "mode": "ap" if ap else "infrastructure"},
            "ipv4": {"method": "shared" if ap else "auto"},
            "ipv6": {"method": "ignore" if ap else "auto"},
        }
        if ap:
            profile["802-11-wireless"].update(band="bg", channel=dbus.UInt32(6))
            profile["ipv4"]["address-data"] = dbus.Array(
                [dbus.Dictionary({"address": AP_ADDRESS, "prefix": dbus.UInt32(24)}, signature="sv")], signature="a{sv}",
            )
        else:
            profile["connection"]["autoconnect-priority"] = dbus.Int32(20)
            profile["802-11-wireless"]["hidden"] = hidden
        if password:
            profile["802-11-wireless-security"] = {"key-mgmt": "wpa-psk", "psk": password}
            if ap:
                profile["802-11-wireless-security"]["proto"] = dbus.Array(["rsn"], signature="s")
        values = dbus.Dictionary({key: dbus.Dictionary(value, signature="sv") for key, value in profile.items()},
                                 signature="sa{sv}")
        try:
            try:
                existing = api.GetConnectionByUuid(uuid, timeout=5)
            except dbus.DBusException as error:
                if error.get_dbus_name() not in (NM + ".Settings.ConnectionNotFound", NM + ".Settings.InvalidConnection"):
                    raise
                api.AddConnection(values, timeout=6)
            else:
                dbus.Interface(bus.get_object(NM, existing), NM + ".Settings.Connection").Update(values, timeout=6)
        except dbus.DBusException as error:
            raise NetworkError("NetworkManager 无法保存这个无线配置。") from error

    def connections(self):
        return {device: uuid for line in command("nmcli", "-t", "-f", "UUID,DEVICE", "connection", "show", "--active").splitlines()
                for uuid, _, device in [line.partition(":")] if device}

    def address(self, iface):
        devices = json.loads(command("ip", "-json", "-4", "address", "show", "dev", iface))
        return next((row["local"] for device in devices for row in device.get("addr_info", [])
                     if row.get("scope") == "global"), None)

    def ssid(self, uuid):
        return command("nmcli", "-g", "802-11-wireless.ssid", "connection", "show", "uuid", uuid).rstrip("\n")

    def station_up(self, uuid):
        command("nmcli", "-w", "18", "connection", "up", "uuid", uuid, "ifname", self.station, timeout=20)

    def ap_up(self, iface, ssid, key):
        uuid = self.ap_uuid(iface)
        created = False
        try:
            if iface != self.station:
                if not Path("/sys/class/net", iface).exists():
                    phy = Path("/sys/class/net", self.station, "phy80211").resolve(strict=True).name
                    command("iw", "phy", phy, "interface", "add", iface, "type", "__ap")
                    created = True
                command("nmcli", "device", "set", iface, "managed", "yes")
            self.save(uuid, iface, ssid, key, ap=True)
            command("nmcli", "-w", "12", "connection", "up", "uuid", uuid, "ifname", iface, timeout=14)
        except (NetworkError, OSError):
            if created:
                with suppress(NetworkError):
                    command("iw", "dev", iface, "del")
            raise

    def ap_down(self, iface):
        command("nmcli", "-w", "6", "connection", "down", "uuid", self.ap_uuid(iface), timeout=8)
        if iface != self.station:
            with suppress(NetworkError):
                command("iw", "dev", iface, "del")

    @staticmethod
    def ap_uuid(iface):
        return str(uuid5(NAMESPACE_DNS, "servo2040-recovery-" + iface))

    def scan(self):
        lines = command("nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                        "ifname", self.station, "--rescan", "no").splitlines()
        networks = {}
        for line in lines:
            data = nm_fields(line)
            if len(data) != 3:
                continue
            ssid, signal, security = data
            if ssid and signal.isdecimal() and int(signal) > networks.get(ssid, {}).get("signal", -1):
                networks[ssid] = {"ssid": ssid, "signal": int(signal), "open": security in ("", "--")}
        return sorted(networks.values(), key=lambda network: -network["signal"])[:30]


class Provisioner:
    def __init__(self, backend, state, key, ap_ssid):
        self.backend, self.state, self.key = backend, state, key
        self.station = backend.station
        self.ap_ssid = ap_ssid
        self.config = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
        self.jobs = Queue(maxsize=1)
        self.lock = Lock()
        self.status = {}
        self.pending = False
        self.retry_at = 0
        self.disconnected_at = time.monotonic()
        self.connected_at = None
        self.detail = ""

    def snapshot(self):
        with self.lock:
            return {**self.status, "pending": self.pending}

    def submit(self, payload):
        key = payload.get("key")
        if not isinstance(key, str) or not secrets.compare_digest(key.encode(), self.key.encode()):
            raise NetworkError("配网密钥不正确。")
        wifi = parse_wifi(payload)
        with self.lock:
            if self.pending:
                raise NetworkError("正在应用上一项配网设置。")
            try:
                self.jobs.put_nowait(wifi)
            except Full as error:
                raise NetworkError("正在应用上一项配网设置。") from error
            self.pending = True
        return {"accepted": True}

    def links(self):
        active = self.backend.connections()
        hotspot = next((iface for iface in (AP_INTERFACE, self.station)
                        if active.get(iface) == self.backend.ap_uuid(iface)), None)
        current = active.get(self.station) if hotspot != self.station else None
        address = self.backend.address(self.station) if current else None
        return current, address, hotspot

    def start_hotspot(self, allow_primary):
        try:
            self.backend.ap_up(AP_INTERFACE, self.ap_ssid, self.key)
        except (NetworkError, OSError):
            if allow_primary:
                self.backend.ap_up(self.station, self.ap_ssid, self.key)

    def attempt(self, uuid):
        self.retry_at = time.monotonic() + RETRY_SECONDS
        try:
            self.backend.station_up(uuid)
            self.detail = ""
        except NetworkError:
            self.detail = "目标 Wi-Fi 暂时连接不上。"

    def apply(self, ssid, password, hidden):
        with self.lock:
            self.status.update(ready=False, detail="正在应用无线配置。")
        try:
            # Give the HTTP response time to reach the browser before a route changes.
            time.sleep(0.8)
            current, address, hotspot = self.links()
            uuid = self.config.get("uuid") or str(uuid4())
            self.backend.save(uuid, self.station, ssid, password, hidden)
            self.config = {"uuid": uuid, "ssid": ssid}
            write_file(self.state, json.dumps(self.config, ensure_ascii=False) + "\n")
            self.connected_at = None
            self.disconnected_at = time.monotonic() - BOOT_GRACE
            if not hotspot and current and address:
                self.start_hotspot(allow_primary=False)
            self.attempt(uuid)
        except (NetworkError, OSError) as error:
            self.detail = str(error)
        finally:
            with self.lock:
                self.status.update(detail=self.detail, preferred_ssid=self.config.get("ssid"))
                self.pending = False

    def tick(self, now):
        current, address, hotspot = self.links()
        preferred = self.config.get("uuid")
        ready = address and (not preferred or current == preferred)
        if ready:
            self.disconnected_at = now
            if self.connected_at is None:
                self.connected_at = now
            if hotspot and now - self.connected_at >= AP_GRACE:
                self.backend.ap_down(hotspot)
                hotspot = None
            self.detail = ""
        else:
            self.connected_at = None
            if not hotspot and now - self.disconnected_at >= BOOT_GRACE:
                self.start_hotspot(allow_primary=True)
                current, address, hotspot = self.links()
            if preferred and hotspot != self.station and now >= self.retry_at:
                self.attempt(preferred)
                current, address, hotspot = self.links()
            ready = address and (not preferred or current == preferred)
        connected = {"ssid": self.backend.ssid(current), "address": address} if address else None
        with self.lock:
            self.status = {"available": True, "connected": connected, "ready": bool(ready), "detail": self.detail,
                           "preferred_ssid": self.config.get("ssid"), "hotspot_ssid": self.ap_ssid,
                           "hotspot_address": AP_ADDRESS, "hotspot_active": bool(hotspot),
                           "concurrent_hotspot": hotspot == AP_INTERFACE}

    def run(self):
        while True:
            try:
                self.tick(time.monotonic())
            except (NetworkError, OSError, ValueError):
                with self.lock:
                    self.status.update(available=True, detail="无线状态暂不可读取，正在重试。")
            try:
                wifi = self.jobs.get(timeout=3)
            except Empty:
                continue
            self.apply(*wifi)


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(6)
        try:
            raw = self.rfile.readline(4097)
            if not raw or len(raw) > 4096:
                raise NetworkError("配网请求无效。")
            packet = json.loads(raw)
            service = self.server.provisioner
            action = packet.get("action") if isinstance(packet, dict) else None
            if action == "state":
                response = service.snapshot()
            elif action == "scan":
                response = {"networks": service.backend.scan()}
            elif action == "configure":
                response = service.submit(packet)
            else:
                raise NetworkError("未知的配网操作。")
        except (NetworkError, ValueError, OSError) as error:
            response = {"error": str(error) if isinstance(error, NetworkError) else "配网请求失败。"}
        try:
            self.wfile.write(json.dumps(response, ensure_ascii=False).encode() + b"\n")
        except OSError:
            pass


def main():
    os.umask(0o077)
    station = os.environ.get("WIFI_INTERFACE", "wlan0")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", station) or station.startswith("-") or station == AP_INTERFACE:
        raise SystemExit("Invalid WIFI_INTERFACE")
    key_path = STATE / "setup-key"
    if not key_path.exists():
        write_file(key_path, secrets.token_urlsafe(12) + "\n")
    mac = Path("/sys/class/net", station, "address").read_text().strip().replace(":", "")
    wifi = Provisioner(NetworkManager(station), STATE / "station.json", key_path.read_text().strip(),
                       "Servo2040-" + mac[-4:].upper())
    if SOCKET.is_socket():
        SOCKET.unlink()
    with socketserver.ThreadingUnixStreamServer(str(SOCKET), Handler) as server:
        SOCKET.chmod(0o660)
        server.daemon_threads = True
        server.provisioner = wifi
        Thread(target=wifi.run, name="wifi-provisioner", daemon=True).start()
        server.serve_forever()


if __name__ == "__main__":
    main()
