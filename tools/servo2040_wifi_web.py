"""Serve the Wi-Fi settings page without restarting the motion WebUI."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address, ip_network
import json
from pathlib import Path
import socket


STATIC = Path(__file__).resolve().parent / "servo_web"
SOCKET = "/run/servo2040-network/control.sock"
AP_ADDRESS = "192.168.77.1"
AP_SUBNET = ip_network("192.168.77.0/24")
FILES = {
    "/": ("network.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/network.js": ("network.js", "text/javascript; charset=utf-8"),
}


def query(packet):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(6)
        conn.connect(SOCKET)
        conn.sendall(json.dumps(packet, ensure_ascii=False).encode() + b"\n")
        with conn.makefile("rb") as response:
            return json.loads(response.readline(16384))


class Handler(BaseHTTPRequestHandler):
    def allowed(self):
        address, port = self.connection.getsockname()[:2]
        hosts = {f"{address}:{port}"}
        if address == "127.0.0.1":
            hosts.add(f"localhost:{port}")
        host = self.headers.get("Host")
        return host in hosts and self.headers.get("Origin") in (None, f"http://{host}")

    def respond(self, status, mime, body):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def json(self, status, data):
        self.respond(status, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode())

    def from_hotspot(self):
        return self.connection.getsockname()[0] == AP_ADDRESS and ip_address(self.client_address[0]) in AP_SUBNET

    def forward(self, packet):
        try:
            result = query(packet)
        except (OSError, ValueError):
            return self.json(503, {"error": "配网服务暂未就绪。"})
        if packet["action"] == "state":
            result["setup_key_required"] = not self.from_hotspot()
        self.json(400 if "error" in result else 202 if result.get("accepted") else 200, result)

    def do_GET(self):
        if not self.allowed():
            return self.json(403, {"error": "请用板卡 IP 打开配网页。"})
        if self.path in FILES:
            filename, mime = FILES[self.path]
            return self.respond(200, mime, (STATIC / filename).read_bytes())
        if self.path == "/api/network":
            return self.forward({"action": "state"})
        if self.path == "/api/networks":
            return self.forward({"action": "scan"})
        self.json(404, {"error": "页面不存在。"})

    def do_POST(self):
        if not self.allowed() or self.headers.get("Sec-Fetch-Site") == "cross-site":
            return self.json(403, {"error": "请从配网页提交设置。"})
        action = {"/api/network": "configure", "/api/hotspot": "hotspot"}.get(self.path)
        if action is None:
            return self.json(404, {"error": "页面不存在。"})
        self.connection.settimeout(5)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 2048 or self.headers.get_content_type() != "application/json":
                raise ValueError
            packet = json.loads(self.rfile.read(length))
            if not isinstance(packet, dict):
                raise ValueError
        except (ValueError, OSError):
            return self.json(400, {"error": "配网参数无效。"})
        self.forward({**packet, "action": action, "from_ap": self.from_hotspot()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
