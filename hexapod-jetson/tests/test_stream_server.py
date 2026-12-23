"""Tests du serveur de flux (PLAN_DEPORT_VIDEO étape 2) — sans Qt ni caméra.

Le serveur est exercé sur de vraies sockets localhost (port éphémère), avec
des sources injectées : JPEG synthétiques, télémétrie et détections factices.
C'est la contrainte du plan §5 : tout doit être testable depuis le PC fixe.

Lancement : python3 tests/test_stream_server.py
"""

import base64
import http.client
import json
import socket
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gui.stream_server import (
    StreamServer, PROTOCOL_VERSION, BOUNDARY, _VideoFeed)

FAKE_JPEG = b"\xff\xd8\xff\xe0" + b"x" * 100 + b"\xff\xd9"


def require(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def read_raw(port, path, max_bytes=4096, duration_s=0.8):
    """GET brut, lit jusqu'à max_bytes pendant duration_s (flux infinis)."""
    s = socket.create_connection(("127.0.0.1", port), timeout=1.0)
    s.sendall(f"GET {path} HTTP/1.1\r\nHost: t\r\n\r\n".encode())
    s.settimeout(0.1)
    data = b""
    deadline = time.monotonic() + duration_s
    while time.monotonic() < deadline and len(data) < max_bytes:
        try:
            chunk = s.recv(2048)
        except socket.timeout:
            continue
        except (ConnectionResetError, OSError):
            break
        if not chunk:
            break
        data += chunk
    s.close()
    return data


def test_static():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "index.html").write_text("<h1>hexapod</h1>", encoding="utf-8")
        (root / "app.js").write_text("// js", encoding="utf-8")

        srv = StreamServer(port=0, web_root=root)
        srv.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2)

            conn.request("GET", "/")
            r = conn.getresponse()
            body = r.read()
            require(r.status == 200, f"/ -> {r.status}, attendu 200")
            require(b"hexapod" in body, "index.html non servi sur /")
            require("text/html" in r.getheader("Content-Type", ""),
                    "mauvais Content-Type pour /")

            conn.request("GET", "/app.js")
            r = conn.getresponse()
            r.read()
            require(r.status == 200, "asset /app.js non servi")

            conn.request("GET", "/inexistant.html")
            r = conn.getresponse()
            r.read()
            require(r.status == 404, "fichier absent doit faire 404")

            # Traversée de chemin : ne doit jamais sortir de web_root
            conn.request("GET", "/../test_stream_server.py")
            r = conn.getresponse()
            r.read()
            require(r.status == 404, "traversée ../ doit faire 404")

            conn.close()
        finally:
            srv.stop()
    print("  statique (/, asset, 404, anti-traversée) OK")


def test_stream_multipart():
    # L'équivalent du critère du plan : `curl -s /stream | head -c 2000`
    # montre les frontières multipart et un en-tête JPEG.
    srv = StreamServer(jpeg_source=lambda: FAKE_JPEG, port=0)
    srv.start()
    try:
        data = read_raw(srv.port, "/stream", max_bytes=2000)
    finally:
        srv.stop()

    require(b"200" in data.split(b"\r\n", 1)[0], "statut != 200 sur /stream")
    require(b"multipart/x-mixed-replace" in data, "Content-Type multipart absent")
    require(BOUNDARY.encode() in data, "frontière multipart absente")
    require(b"Content-Type: image/jpeg" in data, "en-tête de partie JPEG absent")
    require(b"\xff\xd8" in data, "magic JPEG absent du flux")
    require(data.count(b"--" + BOUNDARY.encode()) >= 2,
            "moins de 2 frames en 0,8 s (cadence ~20 fps attendue)")
    print("  /stream multipart + JPEG OK")


def test_stream_sans_frame_puis_camera():
    # Caméra arrêtée : la connexion reste ouverte sans données ; les frames
    # arrivent quand la caméra démarre (comportement décidé pour que le
    # navigateur connecté en avance reçoive la vidéo sans recharger).
    state = {"on": False}
    srv = StreamServer(
        jpeg_source=lambda: FAKE_JPEG if state["on"] else None, port=0)
    srv.start()
    try:
        s = socket.create_connection(("127.0.0.1", srv.port), timeout=1.0)
        s.sendall(b"GET /stream HTTP/1.1\r\nHost: t\r\n\r\n")
        s.settimeout(0.1)

        data = b""
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            try:
                data += s.recv(2048)
            except socket.timeout:
                continue
        require(b"multipart/x-mixed-replace" in data,
                "les en-têtes doivent partir même sans frame")
        require(b"\xff\xd8" not in data, "aucune frame attendue caméra arrêtée")

        state["on"] = True  # la caméra "démarre"
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and b"\xff\xd8" not in data:
            try:
                data += s.recv(2048)
            except socket.timeout:
                continue
        require(b"\xff\xd8" in data, "les frames doivent arriver au démarrage caméra")
        s.close()
    finally:
        srv.stop()
    print("  /stream caméra arrêtée puis démarrée OK")


def test_events():
    telemetry = {"v": 7.4, "i": 1.2, "mode": "standard", "gait": "tripod",
                 "torque": True, "touch": [False] * 6}
    detections = [{"cls": "person", "score": 0.91,
                   "x": 0.1, "y": 0.2, "w": 0.3, "h": 0.5}]
    srv = StreamServer(telemetry_source=lambda: telemetry,
                       detections_source=lambda: detections, port=0)
    srv.start()
    try:
        data = read_raw(srv.port, "/events", max_bytes=4096, duration_s=0.5)
    finally:
        srv.stop()

    require(b"text/event-stream" in data, "Content-Type SSE absent")
    lines = [l for l in data.split(b"\n") if l.startswith(b"data: ")]
    require(len(lines) >= 2, "moins de 2 événements en 0,5 s (10 Hz attendu)")
    payload = json.loads(lines[0][len(b"data: "):])
    require(payload["protocol_version"] == PROTOCOL_VERSION,
            "protocol_version incorrect")
    require(payload["telemetry"] == telemetry, "télémétrie non relayée")
    require(payload["detections"] == detections, "détections non relayées")
    print("  /events SSE 10 Hz OK")


def test_events_sans_sources():
    srv = StreamServer(port=0)  # aucune source injectée
    srv.start()
    try:
        data = read_raw(srv.port, "/events", max_bytes=2048, duration_s=0.3)
    finally:
        srv.stop()
    lines = [l for l in data.split(b"\n") if l.startswith(b"data: ")]
    require(len(lines) >= 1, "aucun événement sans sources")
    payload = json.loads(lines[0][len(b"data: "):])
    require(payload["telemetry"] == {}, "télémétrie par défaut != {}")
    require(payload["detections"] == [], "détections par défaut != []")
    print("  /events sans sources OK")


def test_stop_avec_client_connecte():
    srv = StreamServer(jpeg_source=lambda: FAKE_JPEG, port=0)
    srv.start()
    port = srv.port
    s = socket.create_connection(("127.0.0.1", port), timeout=1.0)
    s.sendall(b"GET /stream HTTP/1.1\r\nHost: t\r\n\r\n")
    time.sleep(0.2)  # le flux tourne

    t0 = time.monotonic()
    srv.stop()
    require(time.monotonic() - t0 < 2.0, "stop() doit rendre la main vite")
    s.close()

    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        require(False, "le port doit être fermé après stop()")
    except OSError:
        pass
    print("  stop() avec client connecté OK")


def test_mapping():
    """GET/POST /mapping (étape 7) : le menu de l'appli remappe les touches
    dans la config du robot, celle que partage la manette locale."""
    import shutil
    from gui.gamepad_remap import assigner, lire

    with tempfile.TemporaryDirectory() as tmp:
        fichier = Path(tmp) / "mapping.json"
        shutil.copy(Path(__file__).resolve().parent.parent
                    / "controller" / "gamepad_mapping.json", fichier)
        rechargements = []

        srv = StreamServer(port=0,
                           mapping_source=lambda: lire(fichier),
                           mapping_set=lambda a_, i: (assigner(fichier, a_, i)
                                                      or rechargements.append(a_) or ""))
        srv.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2)

            conn.request("GET", "/mapping")
            r = conn.getresponse()
            touches = json.loads(r.read())["touches"]
            require(r.status == 200, f"GET /mapping -> {r.status}")
            require(any(t["action"] == "stand" for t in touches), "actions absentes")
            require(any(t["verrouille"] for t in touches), "Options doit être verrouillé")

            # Assignation acceptée : le corps renvoie l'état À JOUR, pour que
            # l'appli affiche la nouvelle touche sans second aller-retour.
            conn.request("POST", "/mapping",
                         json.dumps({"action": "bounce", "index": 3}),
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            corps = json.loads(r.read())
            require(r.status == 200, f"POST /mapping -> {r.status}")
            require(corps["ok"] is True, corps)
            nouvelle = next(t["touche"] for t in corps["touches"]
                            if t["action"] == "bounce")
            require(nouvelle == "BTN_NORTH", f"bounce a {nouvelle}")
            require(rechargements == ["bounce"], "le rechargement doit être notifié")

            # Refus : 409 + raison lisible (à afficher, pas une erreur HTTP nue).
            conn.request("POST", "/mapping",
                         json.dumps({"action": "stand", "index": 9}),
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            corps = json.loads(r.read())
            require(r.status == 409, f"vol d'Options -> {r.status}, attendu 409")
            require("Options" in corps["raison"], corps)
        finally:
            srv.stop()

    # Sans callbacks (GUI sans pilote réseau) : la route n'existe pas.
    srv = StreamServer(port=0)
    srv.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2)
        conn.request("GET", "/mapping")
        r = conn.getresponse()
        r.read()
        require(r.status == 404, f"/mapping sans source -> {r.status}, attendu 404")
    finally:
        srv.stop()
    print("  GET/POST /mapping (lecture, assignation, refus, 404) OK")


# ── WS /video (PLAN_H264 étape 2) ──

def ws_video_connect(port, timeout=2.0):
    """Handshake client sur /video. Retourne (socket, réponse_http)."""
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    key = base64.b64encode(b"0123456789abcdef").decode()
    s.sendall((f"GET /video HTTP/1.1\r\nHost: t\r\n"
               f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\n"
               f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        chunk = s.recv(1024)
        if not chunk:
            break
        resp += chunk
    return s, resp.decode(errors="replace")


def recv_exact(s, n):
    data = b""
    while len(data) < n:
        chunk = s.recv(n - len(data))
        if not chunk:
            raise ConnectionError("flux interrompu")
        data += chunk
    return data


def ws_read_frame(s, timeout=2.0):
    """Frame SERVEUR (non masquée), longueurs étendues comprises."""
    s.settimeout(timeout)
    hdr = recv_exact(s, 2)
    opcode = hdr[0] & 0x0F
    n = hdr[1] & 0x7F
    if n == 126:
        n = int.from_bytes(recv_exact(s, 2), "big")
    elif n == 127:
        n = int.from_bytes(recv_exact(s, 8), "big")
    return opcode, recv_exact(s, n)


def test_video_feed():
    """L'invariant de _VideoFeed : jamais de séquence indécodable — démarre
    à une clé, resynchronise à la clé suivante après débordement."""
    f = _VideoFeed(max_au=4)
    f.push(b"delta-avant-cle", False)
    require(f.pop(0) is None, "un delta avant toute clé doit être ignoré")

    f.push(b"cle1", True)
    f.push(b"d2", False)
    require(f.pop(0) == b"cle1", "la clé doit sortir en premier")
    require(f.pop(0) == b"d2", "ordre FIFO attendu")

    # Débordement : file pleine → tout est jeté, reprise à la clé suivante
    f.push(b"cle3", True)
    for i in range(3):
        f.push(b"d%d" % i, False)          # file pleine (4 AU)
    f.push(b"d-deborde", False)             # 5e → vidage + attente de clé
    require(f.pop(0) is None, "après débordement la file doit être vide")
    f.push(b"d-encore", False)              # toujours ignoré (pas une clé)
    require(f.pop(0) is None, "delta ignoré tant que pas de clé de resync")
    f.push(b"cle4", True)
    f.push(b"d5", False)
    require(f.pop(0) == b"cle4" and f.pop(0) == b"d5",
            "reprise à la clé suivante après resynchronisation")
    print("  _VideoFeed (départ sur clé, FIFO, resynchronisation) OK")


def test_video_ws():
    """Handshake, départ sur image clé, intégrité des 3 encodages de
    longueur RFC 6455, désabonnement à la déconnexion."""
    abonnes = []
    srv = StreamServer(port=0, h264_subscribe=abonnes.append,
                       h264_unsubscribe=lambda cb: abonnes.remove(cb))
    srv.start()
    try:
        s, resp = ws_video_connect(srv.port)
        require("101" in resp.split("\r\n")[0], f"pas de 101 : {resp!r}")

        deadline = time.monotonic() + 2.0
        while not abonnes and time.monotonic() < deadline:
            time.sleep(0.01)
        require(len(abonnes) == 1, "le client doit s'abonner au flux H.264")
        push = abonnes[0]

        petite_cle = b"\x00\x00\x00\x01\x67" + b"K" * 80          # < 126
        delta_moyen = b"\x00\x00\x00\x01\x41" + b"d" * 3000       # 16 bits
        grosse_cle = b"\x00\x00\x00\x01\x67" + b"G" * 70000       # 64 bits

        push(b"delta-avant-cle", False)     # ignoré : pas encore de clé
        push(petite_cle, True)
        push(delta_moyen, False)
        push(grosse_cle, True)

        for attendu in (petite_cle, delta_moyen, grosse_cle):
            opcode, payload = ws_read_frame(s)
            require(opcode == 2, f"opcode {opcode}, attendu 2 (binaire)")
            require(payload == attendu,
                    f"payload altéré ({len(payload)} octets, "
                    f"attendu {len(attendu)})")

        # Déconnexion → désabonnement (détecté à l'écriture suivante)
        s.close()
        deadline = time.monotonic() + 3.0
        while abonnes and time.monotonic() < deadline:
            push(b"\x00\x00\x00\x01\x67detect", True)
            time.sleep(0.05)
        require(not abonnes, "désabonnement attendu après déconnexion")
    finally:
        srv.stop()
    print("  WS /video (101, clé d'abord, 3 longueurs RFC 6455, désabo) OK")


def test_video_404_sans_camera():
    srv = StreamServer(port=0)     # pas de h264_subscribe injecté
    srv.start()
    try:
        s, resp = ws_video_connect(srv.port)
        require("404" in resp.split("\r\n")[0],
                f"/video sans caméra -> {resp.splitlines()[0]}, attendu 404")
        s.close()
    finally:
        srv.stop()
    print("  /video sans source H.264 -> 404 OK")


if __name__ == "__main__":
    print("=== Test StreamServer (étape 2) ===")
    test_static()
    test_stream_multipart()
    test_stream_sans_frame_puis_camera()
    test_events()
    test_events_sans_sources()
    test_stop_avec_client_connecte()
    test_mapping()
    test_video_feed()
    test_video_ws()
    test_video_404_sans_camera()
    print("=== Tous les tests StreamServer passent ===")
