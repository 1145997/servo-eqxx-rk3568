#!/usr/bin/env python3
"""Client de vérification du WS /video (PLAN_H264.md étape 2).

Se connecte à ws://HOST:PORT/video, concatène les access units reçues dans
un fichier .h264 (Annex-B brut, lisible tel quel : ffplay, cv2, decodebin)
et rapporte cadence, débit et délai de première image.

    python3 scripts/capture_video_ws.py --host 192.168.1.81 --duree 30

Vérifie aussi la garantie « tête de connexion » : la première frame doit
commencer par SPS (NAL type 7), puis PPS (8) et image clé IDR (5).
"""

import argparse
import base64
import os
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mesure_commun import bilan_ecarts   # noqa: E402

NOMS_NAL = {1: "non-IDR", 5: "IDR", 6: "SEI", 7: "SPS", 8: "PPS", 9: "AUD"}


def recv_exact(s: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = s.recv(n - len(data))
        if not chunk:
            raise ConnectionError("connexion fermée par le serveur")
        data += chunk
    return data


def lire_frame(s: socket.socket):
    """Frame WebSocket serveur (non masquée). Retourne (opcode, payload)."""
    hdr = recv_exact(s, 2)
    opcode = hdr[0] & 0x0F
    n = hdr[1] & 0x7F
    if n == 126:
        n = int.from_bytes(recv_exact(s, 2), "big")
    elif n == 127:
        n = int.from_bytes(recv_exact(s, 8), "big")
    return opcode, recv_exact(s, n)


def types_nal(au: bytes, max_n: int = 6) -> list[int]:
    """Types des premiers NAL d'une access unit Annex-B."""
    types, i = [], 0
    while len(types) < max_n:
        j = au.find(b"\x00\x00\x01", i)
        if j < 0:
            break
        types.append(au[j + 3] & 0x1F)
        i = j + 3
    return types


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Capture du flux WS /video en .h264 brut (PLAN_H264 étape 2)")
    ap.add_argument("--host", default="192.168.1.81",
                    help="adresse du robot (défaut : 192.168.1.81 ; "
                         "terrain : 10.42.0.1)")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--duree", type=float, default=30.0)
    ap.add_argument("--sortie", default="capture.h264")
    args = ap.parse_args()

    s = socket.create_connection((args.host, args.port), timeout=5.0)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall((f"GET /video HTTP/1.1\r\nHost: {args.host}\r\n"
               f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\n"
               f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        resp += s.recv(1024)
    statut = resp.split(b"\r\n", 1)[0].decode(errors="replace")
    if "101" not in statut:
        print(f"handshake refusé : {statut}")
        return 1
    print(f"connecté à ws://{args.host}:{args.port}/video")

    s.settimeout(5.0)
    t_connexion = time.monotonic()
    echantillons: list[tuple[float, int]] = []   # (t, octets)
    premiere: bytes | None = None
    with open(args.sortie, "wb") as fichier:
        while time.monotonic() - t_connexion < args.duree:
            try:
                opcode, payload = lire_frame(s)
            except socket.timeout:
                print("  5 s sans frame — caméra arrêtée côté robot ?")
                continue
            except ConnectionError as e:
                print(f"  {e}")
                break
            if opcode != 2:
                continue                     # contrôle éventuel : ignoré
            if premiere is None:
                premiere = payload
                print(f"première access unit après "
                      f"{time.monotonic() - t_connexion:.2f} s "
                      f"({len(payload)} octets)")
            echantillons.append((time.monotonic(), len(payload)))
            fichier.write(payload)
    s.close()

    if not echantillons:
        print("aucune access unit reçue")
        return 1

    duree = echantillons[-1][0] - echantillons[0][0]
    octets = sum(e[1] for e in echantillons)
    n = len(echantillons)
    tetes = types_nal(premiere)
    print()
    # Mêmes métriques que les relevés avant-h264 (cf. mesure_commun) :
    # comparables au MJPEG (mesure_mjpeg.py) et au logcat Android.
    print("H.264  " + bilan_ecarts([e[0] for e in echantillons]))
    if duree > 0:
        print(f"débit  : {octets * 8 / duree / 1000:.0f} kbit/s "
              f"({octets / n / 1024:.1f} Ko/image)")
    print(f"tête de flux : NAL {tetes} "
          f"({', '.join(NOMS_NAL.get(t, str(t)) for t in tetes)})")
    print(f"fichier      : {args.sortie} ({octets / 1024:.0f} Ko) — "
          f"à lire avec : ffplay {args.sortie}")

    # Un AUD (9) ou un SEI (6) peuvent précéder — seuls comptent SPS, PPS
    # et IDR, dans la PREMIÈRE access unit reçue (garantie tête de connexion).
    ok = {7, 8, 5} <= set(tetes)
    print(f"tête de connexion SPS/PPS+IDR : {'OK' if ok else 'ÉCHEC'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
