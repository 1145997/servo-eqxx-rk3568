"""One-click desktop entry for the Servo 2040 WebUI.

The Android bridge is tried first. If it is not reachable, an already running
local Python WebUI is opened; otherwise the local WebUI is started in the
background and the browser is opened after it responds.
"""

import ctypes
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

BRIDGE_URL = "http://servo2040.local:8765/"
LOCAL_URL = "http://127.0.0.1:8766/"
HTTP_PORT = 8766
WEBUI_MARKER = 'id="drive-pad"'
ROOT = Path(__file__).resolve().parent.parent
SERVER = Path(__file__).resolve().parent / "servo2040_web.py"
LOG = ROOT / "build" / "servo2040_web.log"
TITLE = "Servo 2040 控制台"


def webui_ready(url, timeout=1.5):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            if response.status != 200:
                return False
            page = response.read(200000).decode("utf-8", "replace")
    except (OSError, urllib.error.URLError, TimeoutError):
        return False
    return WEBUI_MARKER in page


def notify(text, error=False):
    flags = 0x10 if error else 0x40
    try:
        ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags)
    except Exception:
        pass


def open_browser(url):
    if webbrowser.open(url, new=2):
        return True
    notify(f"无法打开默认浏览器，请手动访问：\n{url}", error=True)
    return False


def start_local():
    LOG.parent.mkdir(parents=True, exist_ok=True)
    interpreter = Path(sys.executable)
    pythonw = interpreter.with_name("pythonw.exe")
    if pythonw.exists():
        interpreter = pythonw
    flags = 0x08000000 if os.name == "nt" else 0
    log = open(LOG, "ab", buffering=0)
    try:
        subprocess.Popen(
            [
                str(interpreter),
                "-X",
                "utf8",
                "-u",
                str(SERVER),
                "--port",
                str(HTTP_PORT),
            ],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
    except OSError as error:
        log.close()
        notify(f"无法启动本机 WebUI：\n{error}", error=True)
        return False
    log.close()
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        if webui_ready(LOCAL_URL, timeout=0.6):
            return True
        time.sleep(0.25)
    return False


def main():
    if webui_ready(BRIDGE_URL, timeout=1.8):
        open_browser(BRIDGE_URL)
        return
    if webui_ready(LOCAL_URL, timeout=1.0):
        open_browser(LOCAL_URL)
        return
    if not SERVER.exists():
        notify(
            "找不到 tools\\servo2040_web.py。\n请确认本快捷方式位于项目的 tools 目录内。",
            error=True,
        )
        return
    if not start_local():
        notify(
            "未发现手机桥接，且本机 WebUI 启动失败。\n"
            "请确认手机上的「Servo 2040 桥接」正在运行并与本机处于同一 Wi-Fi，"
            "或查看 build\\servo2040_web.log。\n"
            f"本机备用地址：{LOCAL_URL}",
            error=True,
        )
        return
    notify(
        "未发现正在运行的安卓桥接，已启动本机串口 WebUI。\n"
        "如果控制板连接在手机上，请先在手机上打开「Servo 2040 桥接」并确认与本机在同一 Wi-Fi。"
    )
    open_browser(LOCAL_URL)


if __name__ == "__main__":
    main()
