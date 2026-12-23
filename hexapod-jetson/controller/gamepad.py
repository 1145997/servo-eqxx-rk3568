#!/usr/bin/env python3
"""
Controleur DS4 pour hexapod. Lit la manette via evdev, traduit en commandes
TCP du serveur C++ (port 8888). Etat local : gait courant (cycle L1/R1),
mode courant, R2 = race temporaire (release = retour mode precedent).

Usage:
    python3 gamepad.py [--device /dev/input/eventX] [--host HOST] [--port PORT]
                       [--list] [--mapping FILE]
"""

import argparse
import json
import os
import select
import socket
import sys
import time
from pathlib import Path

import evdev
from evdev import ecodes


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8888
DEFAULT_MAPPING = Path(__file__).parent / "gamepad_mapping.json"
SEND_INTERVAL = 0.02  # 50 Hz periodic send des sticks
RECONNECT_DELAY = 3.0

GAITS = ["walk1", "walk2", "walk3", "walkwave", "walk15", "walk25"]
GAIT_LABELS = {
    "walk1": "tripod", "walk2": "wave", "walk3": "ripple",
    "walkwave": "wave-seq", "walk15": "amble", "walk25": "ripple-ext",
}


# --- Mapping ----------------------------------------------------------------

def resolve_ecode(name):
    val = getattr(ecodes, name, None)
    if val is None:
        raise ValueError(f"Code evdev inconnu : {name}")
    return val[0] if isinstance(val, list) else val


class GamepadMapping:
    """Charge mapping JSON. Structure declarative ; la logique est dans Controller."""

    def __init__(self, path):
        with open(path) as f:
            data = json.load(f)
        dz = data.get("deadzone", {})
        self.dz_left = float(dz.get("left_stick", 0.10))
        self.dz_right = float(dz.get("right_stick", 0.10))
        self.trig_threshold = float(dz.get("trigger", 0.20))
        self.axes = {
            name: (resolve_ecode(cfg["code"]), bool(cfg.get("inverted", False)))
            for name, cfg in data.get("axes", {}).items()
        }
        self.buttons = {
            resolve_ecode(cfg["code"]): cfg["action"]
            for cfg in data.get("buttons", {}).values()
        }
        self.dpad = {
            (resolve_ecode(cfg["axis"]), int(cfg["value"])): cfg["action"]
            for cfg in data.get("dpad", {}).values()
        }

    def axis(self, name):
        return self.axes.get(name, (None, False))


# --- TCP --------------------------------------------------------------------

class HexapodConnection:
    def __init__(self, host, port):
        self.host, self.port = host, port
        self.sock = None

    def connect(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(3.0)
            s.connect((self.host, self.port))
            s.settimeout(0.5)
            try:
                s.recv(64)  # handshake "ack" du serveur
            except OSError:
                pass
            s.settimeout(None)
            s.setblocking(False)
            self.sock = s
            return True
        except OSError:
            self.close()
            return False

    def send(self, command):
        if not self.sock:
            return False
        try:
            self.sock.sendall((command + "\n").encode())
            return True
        except (BrokenPipeError, OSError):
            self.close()
            return False

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    @property
    def connected(self):
        return self.sock is not None


# --- Controller (etat + logique) -------------------------------------------

class HexapodController:
    """
    Etat local du pilote, agnostique du transport. Toutes les commandes
    passent par send_callback(cmd_str). Reutilise tel quel par :
    - le CLI (controller/gamepad.py main, callback = HexapodConnection.send)
    - la GUI (gui/gamepad_thread.py, callback = signal Qt vers tcp_client)

    Etat :
    - current_gait : prefixe walk* utilise pour les commandes stick
    - current_mode : dernier mode envoye (refleche par les D-pad/race)
    - race_active : vrai pendant que R2 maintenu, restore previous_mode au release
    """

    def __init__(self, send_callback):
        self._send = send_callback
        self.current_gait = "walk1"
        self.current_mode = "standard"
        self.race_active = False
        self.previous_mode = "standard"
        self.last_walk = None  # (gait, x, y) ou None
        self.last_body = None  # (rot, pitch) ou None

    def reset_state(self):
        """Re-init etat (utile apres reconnexion ou changement de manette)."""
        self.last_walk = None
        self.last_body = None
        self.race_active = False

    # -- Sticks (envoi periodique) --

    def update_walk(self, x, y):
        if abs(x) > 1e-3 or abs(y) > 1e-3:
            new = (self.current_gait, round(x, 3), round(y, 3))
            if new != self.last_walk:
                self._send(f"{self.current_gait}:{x:.3f},{y:.3f}")
                self.last_walk = new
        elif self.last_walk is not None:
            self._send("walkclear")
            self.last_walk = None

    def update_body(self, rot, pitch):
        if abs(rot) > 1e-3 or abs(pitch) > 1e-3:
            new = (round(rot, 3), round(pitch, 3))
            if new != self.last_body:
                self._send(f"setrotate:{rot:.3f}")
                self._send(f"setdive:{pitch:.3f},0.000")
                self.last_body = new
        elif self.last_body is not None:
            self._send("setclear")
            self.last_body = None

    # -- Cycle gait --

    def cycle_gait(self, direction):
        i = (GAITS.index(self.current_gait) + direction) % len(GAITS)
        self.current_gait = GAITS[i]
        # Si walk en cours, switch immediat avec les coords courantes
        if self.last_walk is not None:
            _, x, y = self.last_walk
            self._send(f"{self.current_gait}:{x:.3f},{y:.3f}")
            self.last_walk = (self.current_gait, x, y)

    # -- Modes --

    def set_mode(self, mode):
        # D-pad pendant R2 hold = annule l'override race (mode permanent).
        if mode == self.current_mode and not self.race_active:
            return
        self._send(mode)
        self.current_mode = mode
        if self.race_active:
            self.race_active = False  # user a explicitement choisi un autre mode

    def race_modifier(self, active):
        """R2 hold -> mode race temporaire ; release -> retour previous_mode."""
        if active and not self.race_active:
            self.previous_mode = (
                self.current_mode if self.current_mode != "race" else "standard"
            )
            self.race_active = True
            if self.current_mode != "race":
                self._send("race")
                self.current_mode = "race"
        elif not active and self.race_active:
            self.race_active = False
            if self.current_mode != self.previous_mode:
                self._send(self.previous_mode)
                self.current_mode = self.previous_mode

    def fire_action(self, action):
        self._send(action)


# --- Normalisation axes -----------------------------------------------------

def normalize_axis(code, value, abs_info):
    """Normalise un stick a [-1, 1] depuis sa range native (centre = milieu)."""
    info = abs_info.get(code)
    if not info:
        return 0.0
    center = (info.min + info.max) / 2
    half = (info.max - info.min) / 2
    return (value - center) / half if half > 0 else 0.0


def apply_deadzone(v, dz):
    if abs(v) < dz:
        return 0.0
    return ((abs(v) - dz) / (1.0 - dz)) * (1.0 if v > 0 else -1.0)


# --- Discovery --------------------------------------------------------------

def list_devices():
    paths = evdev.list_devices()
    if not paths:
        print("Aucun device evdev. Verifie les permissions (groupe input ou ACL logind).")
        return
    print(f"{'Path':<22} {'Name':<35} {'Phys'}")
    print("-" * 80)
    for p in paths:
        try:
            d = evdev.InputDevice(p)
        except (FileNotFoundError, PermissionError):
            continue
        print(f"{d.path:<22} {d.name:<35} {d.phys or ''}")


def find_gamepad():
    """Heuristique : evdev avec EV_ABS + EV_KEY + ABS_X + ABS_RX (deux sticks)."""
    for p in evdev.list_devices():
        try:
            d = evdev.InputDevice(p)
        except (FileNotFoundError, PermissionError):
            continue
        caps = d.capabilities()
        if ecodes.EV_ABS not in caps or ecodes.EV_KEY not in caps:
            continue
        abs_codes = {c for c, _ in caps[ecodes.EV_ABS]}
        if ecodes.ABS_X in abs_codes and ecodes.ABS_RX in abs_codes:
            return d
    return None


# --- Action dispatch --------------------------------------------------------

def handle_action(controller, action):
    """Route une action issue d'un bouton ou D-pad event."""
    if action == "gait_prev":
        controller.cycle_gait(-1)
        print(f"  > gait : {GAIT_LABELS[controller.current_gait]}")
    elif action == "gait_next":
        controller.cycle_gait(+1)
        print(f"  > gait : {GAIT_LABELS[controller.current_gait]}")
    elif action.startswith("mode:"):
        mode = action.split(":", 1)[1]
        controller.set_mode(mode)
        print(f"  > mode : {mode}")
    elif action == "quit":
        raise KeyboardInterrupt
    else:
        controller.fire_action(action)
        print(f"  > {action}")


# --- Main loop --------------------------------------------------------------

def main_loop(device, controller, mapping, conn):
    abs_info = dict(device.capabilities()[ecodes.EV_ABS])
    axis_state = {}
    last_send = 0.0
    last_reconnect = 0.0

    walk_x_code, walk_x_inv = mapping.axis("walk_x")
    walk_y_code, walk_y_inv = mapping.axis("walk_y")
    body_rot_code, body_rot_inv = mapping.axis("body_rotate")
    body_pitch_code, body_pitch_inv = mapping.axis("body_pitch")

    print(f"\n=== Hexapod gamepad ===")
    print(f"Manette : {device.name} ({device.path})")
    print(f"Serveur : {conn.host}:{conn.port}  "
          f"[{'connecte' if conn.connected else 'deconnecte'}]")
    print(f"Gait initial : {GAIT_LABELS[controller.current_gait]}")
    print(f"Ctrl-C pour quitter\n")

    try:
        while True:
            r, _, _ = select.select([device.fd], [], [], 0.005)
            if r:
                try:
                    for ev in device.read():
                        if ev.type == ecodes.EV_ABS:
                            axis_state[ev.code] = normalize_axis(ev.code, ev.value, abs_info)
                            action = mapping.dpad.get((ev.code, ev.value))
                            if action:
                                handle_action(controller, action)
                        elif ev.type == ecodes.EV_KEY:
                            action = mapping.buttons.get(ev.code)
                            if action == "race_hold":
                                controller.race_modifier(ev.value == 1)
                            elif action and ev.value == 1:
                                handle_action(controller, action)
                except OSError:
                    print("Manette deconnectee.")
                    break

            now = time.monotonic()
            if now - last_send >= SEND_INTERVAL:
                last_send = now

                wx = axis_state.get(walk_x_code, 0.0)
                wy = axis_state.get(walk_y_code, 0.0)
                if walk_x_inv: wx = -wx
                if walk_y_inv: wy = -wy
                wx = apply_deadzone(wx, mapping.dz_left)
                wy = apply_deadzone(wy, mapping.dz_left)

                rot = axis_state.get(body_rot_code, 0.0)
                pitch = axis_state.get(body_pitch_code, 0.0)
                if body_rot_inv: rot = -rot
                if body_pitch_inv: pitch = -pitch
                rot = apply_deadzone(rot, mapping.dz_right)
                pitch = apply_deadzone(pitch, mapping.dz_right)

                if conn.connected:
                    controller.update_walk(wx, wy)
                    controller.update_body(rot, pitch)
                elif now - last_reconnect > RECONNECT_DELAY:
                    last_reconnect = now
                    if conn.connect():
                        print(f"[{time.strftime('%H:%M:%S')}] Reconnecte au serveur")
                        controller.reset_state()

    except KeyboardInterrupt:
        pass
    finally:
        if conn.connected:
            conn.send("walkclear")
            conn.send("setclear")
        print("\nController arrete.")


# --- Entry point ------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Controleur gamepad hexapod (DS4)")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--device", help="Chemin device (ex: /dev/input/event9)")
    parser.add_argument("--mapping", default=str(DEFAULT_MAPPING))
    parser.add_argument("--list", action="store_true", help="Liste les peripheriques")
    args = parser.parse_args()

    if args.list:
        list_devices()
        return

    if not os.path.exists(args.mapping):
        print(f"Mapping introuvable : {args.mapping}")
        sys.exit(1)
    mapping = GamepadMapping(args.mapping)

    if args.device:
        try:
            device = evdev.InputDevice(args.device)
        except (FileNotFoundError, PermissionError) as e:
            print(f"Impossible d'ouvrir {args.device} : {e}")
            sys.exit(1)
    else:
        device = find_gamepad()
        if device is None:
            print("Aucune manette detectee. Utilise --list pour voir les devices.")
            sys.exit(1)

    try:
        device.grab()
    except OSError:
        print("Avertissement : grab exclusif impossible (deja ouvert ailleurs ?)")

    conn = HexapodConnection(args.host, args.port)
    if conn.connect():
        print(f"Connecte a {args.host}:{args.port}")
    else:
        print(f"Serveur indisponible -- reconnexion auto activee")

    controller = HexapodController(conn.send)
    try:
        main_loop(device, controller, mapping, conn)
    finally:
        try:
            device.ungrab()
        except OSError:
            pass
        conn.close()


if __name__ == "__main__":
    main()
