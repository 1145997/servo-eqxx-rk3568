#!/usr/bin/env python3
"""Mesure locale du débit H.264 partagé (PLAN_H264.md étape 1).

À lancer SUR la Jetson, GUI arrêtée (Argus n'accepte qu'un client par
capteur) :

    python3 scripts/mesure_h264_local.py [--duree 60] [--sortie /tmp/mesure.h264]

Critère du plan : débit < 1,5 Mbit/s à ~20 i/s en boucle locale. Le fichier
de sortie est le train de NAL Annex-B brut, vérifiable avec ffprobe/ffplay.
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QCoreApplication, Qt          # noqa: E402
from gui.camera import (                                  # noqa: E402
    CameraController, CameraMode, has_h264_encoder)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Mesure du débit H.264 en boucle locale (PLAN_H264 étape 1)")
    ap.add_argument("--duree", type=float, default=60.0,
                    help="durée de mesure en secondes (défaut : 60)")
    ap.add_argument("--sortie", default="/tmp/mesure.h264",
                    help="fichier Annex-B brut (défaut : /tmp/mesure.h264)")
    args = ap.parse_args()

    if not has_h264_encoder():
        print("x264enc/h264parse indisponibles : rien à mesurer ici")
        return 1

    app = QCoreApplication([])   # noqa: F841 — QThread/QImage sans écran

    echantillons: list[tuple[float, int, bool]] = []   # (t, octets, keyframe)
    fichier = open(args.sortie, "wb")

    def collecte(data: bytes, keyframe: bool):
        echantillons.append((time.monotonic(), len(data), keyframe))
        fichier.write(data)

    cam = CameraController()
    cam.add_h264_listener(collecte)
    threads = cam.start([0], CameraMode.CSI)
    for t in threads:
        # DirectConnection : pas de boucle d'événements Qt ici, les slots
        # s'exécutent dans le thread émetteur — juste pour voir les erreurs.
        t.error_occurred.connect(lambda m: print(f"  ERREUR caméra : {m}"),
                                 Qt.ConnectionType.DirectConnection)
        t.started_capture.connect(lambda d: print(f"  capture : {d}"),
                                  Qt.ConnectionType.DirectConnection)

    # Première access unit (le démarrage Argus prend ~1-2 s)
    limite = time.monotonic() + 15.0
    while not echantillons and time.monotonic() < limite:
        time.sleep(0.1)
    if not echantillons:
        print("Aucune donnée H.264 après 15 s — GUI encore ouverte ? "
              "nvargus-daemon vivant ?")
        cam.stop()
        cam.wait_all()
        fichier.close()
        return 1

    debut = echantillons[0][0]
    print(f"mesure sur {args.duree:.0f} s…")
    while time.monotonic() - debut < args.duree:
        time.sleep(10.0)
        n = len(echantillons)
        fenetre = echantillons[-1][0] - debut
        octets = sum(e[1] for e in echantillons)
        if fenetre > 0:
            print(f"  {fenetre:5.1f} s : {n:4d} images, "
                  f"{octets * 8 / fenetre / 1000:5.0f} kbit/s, "
                  f"RGB {threads[0].actual_fps} i/s")

    cam.stop()
    cam.wait_all()
    fichier.close()

    # ── Bilan ──
    ech = list(echantillons)
    duree = ech[-1][0] - ech[0][0]
    n = len(ech)
    octets = sum(e[1] for e in ech)
    kbps = octets * 8 / duree / 1000
    ips = (n - 1) / duree

    # Débit pic sur fenêtre glissante de 1 s : les à-coups (IDR, convergence
    # du débit au démarrage) comptent autant que la moyenne pour un lien
    # radio au bord de la saturation. L'horodatage distingue les deux cas.
    pic, pic_t, j = 0.0, 0.0, 0
    for i in range(n):
        while ech[i][0] - ech[j][0] > 1.0:
            j += 1
        debit_fen = sum(e[1] for e in ech[j:i + 1]) * 8 / 1000
        if debit_fen > pic:
            pic, pic_t = debit_fen, ech[i][0] - ech[0][0]

    cles = [i for i, e in enumerate(ech) if e[2]]
    ecart_cles = ((cles[-1] - cles[0]) / (len(cles) - 1)
                  if len(cles) > 1 else float("nan"))

    print()
    print(f"images         : {n} en {duree:.1f} s  ({ips:.1f} i/s)")
    print(f"débit moyen    : {kbps:.0f} kbit/s   "
          f"(pic 1 s : {pic:.0f} kbit/s à t={pic_t:.0f} s)")
    print(f"taille moyenne : {octets / n / 1024:.1f} Ko/image")
    print(f"images clés    : {len(cles)}, une toutes les {ecart_cles:.0f} images")
    print(f"fichier        : {args.sortie} ({octets / 1024:.0f} Ko)")
    ok_debit = kbps < 1500
    ok_ips = 19.0 <= ips <= 21.0
    print(f"critère plan   : débit < 1500 kbit/s → {'OK' if ok_debit else 'ÉCHEC'} ; "
          f"~20 i/s → {'OK' if ok_ips else 'ÉCHEC'}")
    return 0 if (ok_debit and ok_ips) else 1


if __name__ == "__main__":
    sys.exit(main())
