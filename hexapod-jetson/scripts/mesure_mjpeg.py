#!/usr/bin/env python3
"""Mesure du flux MJPEG /stream (PLAN_H264 étape 5).

Reconstruit l'outil des relevés `avant-h264` : mêmes métriques
(mesure_commun.bilan_ecarts) pour le face-à-face MJPEG / H.264 sur le même
lien. Le MJPEG reste servi en repli et diagnostic — cette mesure ne
disparaîtra pas avec la migration.

    python3 scripts/mesure_mjpeg.py --host 192.168.1.83 --duree 120
"""

import argparse
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mesure_commun import bilan_ecarts   # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Mesure du flux MJPEG /stream (PLAN_H264 étape 5)")
    ap.add_argument("--host", default="192.168.1.81",
                    help="adresse du robot (maison wifi : 192.168.1.83 ; "
                         "terrain : 10.42.0.1)")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--duree", type=float, default=120.0)
    args = ap.parse_args()

    s = socket.create_connection((args.host, args.port), timeout=5.0)
    s.settimeout(5.0)
    s.sendall((f"GET /stream HTTP/1.1\r\nHost: {args.host}\r\n"
               f"Connection: close\r\n\r\n").encode())
    f = s.makefile("rb")
    statut = f.readline().decode(errors="replace").strip()
    if "200" not in statut:
        print(f"réponse inattendue : {statut}")
        return 1
    print(f"connecté à http://{args.host}:{args.port}/stream")

    horodatages: list[float] = []
    octets = 0
    content_length = -1
    prochain_point = 30.0
    try:
        while True:
            ligne = f.readline()
            if not ligne:
                print("  flux fermé par le serveur")
                break
            ligne = ligne.strip()
            if ligne.lower().startswith(b"content-length:"):
                content_length = int(ligne.split(b":", 1)[1])
            elif ligne == b"" and content_length > 0:
                data = f.read(content_length)
                content_length = -1
                if len(data) < 2:
                    break
                horodatages.append(time.monotonic())
                octets += len(data)
                ecoule = horodatages[-1] - horodatages[0]
                if ecoule >= args.duree:
                    break
                if ecoule >= prochain_point:
                    prochain_point += 30.0
                    print(f"  {ecoule:5.0f} s : {len(horodatages)} images, "
                          f"{octets * 8 / ecoule / 1000:.0f} kbit/s")
    except socket.timeout:
        print("  5 s sans image — caméra arrêtée côté robot ?")
    s.close()

    if len(horodatages) < 2:
        print("aucune image reçue")
        return 1
    duree = horodatages[-1] - horodatages[0]
    print()
    print("MJPEG  " + bilan_ecarts(horodatages))
    print(f"débit  : {octets * 8 / duree / 1000:.0f} kbit/s "
          f"({octets / len(horodatages) / 1024:.1f} Ko/image)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
