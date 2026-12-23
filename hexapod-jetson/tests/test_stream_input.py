"""Tests du WS /input du serveur de flux (étape 5) — sans Qt, sans robot.

Un client WebSocket minimal (frames masquées RFC 6455 construites à la main)
contre le vrai serveur sur socket localhost : handshake, réception d'états,
ping/pong, close, slot pilote unique (409), récupération des fantômes.

Lancement : python3 tests/test_stream_input.py
"""

import base64
import hashlib
import json
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gui.stream_server import StreamServer, _WS_GUID


def require(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def ws_connect(port, timeout=2.0):
    """Handshake client. Retourne (socket, réponse_http)."""
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    key = base64.b64encode(b"0123456789abcdef").decode()
    s.sendall((f"GET /input HTTP/1.1\r\nHost: t\r\n"
               f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\n"
               f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        chunk = s.recv(1024)
        if not chunk:
            break
        resp += chunk
    return s, resp.decode(errors="replace"), key


def ws_frame(payload: bytes, opcode=1) -> bytes:
    """Frame CLIENT (masquée) — petite (< 126 octets étendus gérés)."""
    mask = b"\x11\x22\x33\x44"
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    if len(payload) < 126:
        return bytes([0x80 | opcode, 0x80 | len(payload)]) + mask + masked
    return bytes([0x80 | opcode, 0x80 | 126]) + len(payload).to_bytes(2, "big") + mask + masked


def send_state(s, seq=0, axes=(0, 0, 0, 0)):
    payload = json.dumps({"seq": seq, "axes": list(axes),
                          "buttons": [[0, 0.0]] * 17}).encode()
    s.sendall(ws_frame(payload))


def test_handshake_et_etats():
    received, opened, closed = [], [], []
    srv = StreamServer(port=0,
                       input_open=lambda: opened.append(1) or True,
                       input_state=lambda d: received.append(d),
                       input_closed=lambda: closed.append(1))
    srv.start()
    try:
        s, resp, key = ws_connect(srv.port)
        require("101" in resp.split("\r\n")[0], f"pas de 101 : {resp!r}")
        attendu = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode()).digest()).decode()
        require(f"Sec-WebSocket-Accept: {attendu}" in resp,
                "Sec-WebSocket-Accept incorrect")
        require(opened == [1], "input_open non appelé")

        send_state(s, seq=1, axes=(0, -1, 0, 0))
        send_state(s, seq=2, axes=(0.5, 0, 0, 0))
        for _ in range(50):
            if len(received) >= 2:
                break
            time.sleep(0.02)
        require(len(received) == 2, f"états reçus : {len(received)}")
        require(received[0]["seq"] == 1 and received[0]["axes"][1] == -1,
                "contenu du 1er état")

        # ping → pong
        s.sendall(ws_frame(b"vivant", opcode=9))
        pong = s.recv(64)
        require(pong[:1] == b"\x8a" and pong[2:] == b"vivant", f"pong : {pong!r}")

        # close propre → input_closed
        s.sendall(ws_frame(b"", opcode=8))
        for _ in range(50):
            if closed:
                break
            time.sleep(0.02)
        require(closed == [1], "input_closed non appelé après close")
        s.close()
    finally:
        srv.stop()
    print("  handshake + états + ping/pong + close OK")


def test_slot_unique_puis_liberation():
    closed = []
    srv = StreamServer(port=0, input_state=lambda d: None,
                       input_closed=lambda: closed.append(1))
    srv.start()
    try:
        s1, resp1, _ = ws_connect(srv.port)
        require("101" in resp1, "1er pilote refusé")

        s2, resp2, _ = ws_connect(srv.port)
        require("409" in resp2.split("\r\n")[0],
                f"2e pilote devrait recevoir 409 : {resp2.splitlines()[0]}")
        s2.close()

        s1.sendall(ws_frame(b"", opcode=8))   # le 1er s'en va
        for _ in range(50):
            if closed:
                break
            time.sleep(0.02)
        s1.close()

        s3, resp3, _ = ws_connect(srv.port)   # le slot est libéré
        require("101" in resp3, "slot non libéré après close")
        s3.close()
        time.sleep(0.1)
    finally:
        srv.stop()
    print("  slot pilote unique (409) + libération OK")


def test_fantome_reaper():
    # Client qui se tait (téléphone endormi) : fermé après input_idle_s,
    # le slot redevient disponible.
    closed = []
    srv = StreamServer(port=0, input_state=lambda d: None,
                       input_closed=lambda: closed.append(1),
                       input_idle_s=0.4)
    srv.start()
    try:
        s1, resp1, _ = ws_connect(srv.port)
        require("101" in resp1, "connexion initiale")
        time.sleep(0.9)                       # silence > input_idle_s
        require(closed == [1], "fantôme non récupéré par le timeout")
        s1.close()
        s2, resp2, _ = ws_connect(srv.port)
        require("101" in resp2, "slot non libéré après le fantôme")
        s2.close()
    finally:
        srv.stop()
    print("  fantôme silencieux récupéré (timeout) OK")


def test_refus_input_open():
    # input_open False = moteur injoignable → 503, pas de input_closed
    closed = []
    srv = StreamServer(port=0, input_open=lambda: False,
                       input_state=lambda d: None,
                       input_closed=lambda: closed.append(1))
    srv.start()
    try:
        s, resp, _ = ws_connect(srv.port)
        require("503" in resp.split("\r\n")[0], f"503 attendu : {resp!r}")
        require(not closed, "input_closed ne doit pas être appelé si open a échoué")
        s.close()
        time.sleep(0.1)
        s2, resp2, _ = ws_connect(srv.port)   # le slot n'est pas resté bloqué
        require("503" in resp2.split("\r\n")[0], "slot bloqué après un refus")
        s2.close()
    finally:
        srv.stop()
    print("  refus input_open (503) sans fuite de slot OK")


def test_input_state_false_termine():
    # Le pont peut terminer la session (ex: thread pilote mort) en renvoyant False
    closed = []
    srv = StreamServer(port=0, input_state=lambda d: False,
                       input_closed=lambda: closed.append(1))
    srv.start()
    try:
        s, resp, _ = ws_connect(srv.port)
        require("101" in resp, "connexion")
        send_state(s)
        for _ in range(50):
            if closed:
                break
            time.sleep(0.02)
        require(closed == [1], "session non terminée sur input_state False")
        s.close()
    finally:
        srv.stop()
    print("  input_state False -> fin de session OK")


if __name__ == "__main__":
    print("=== Test WS /input (étape 5) ===")
    test_handshake_et_etats()
    test_slot_unique_puis_liberation()
    test_fantome_reaper()
    test_refus_input_open()
    test_input_state_false_termine()
    print("=== Tous les tests /input passent ===")
