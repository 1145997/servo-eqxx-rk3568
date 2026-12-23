#!/usr/bin/env python3
"""Watcher de session : lance la GUI Hexapod quand une manette se connecte.

Demarre avec la session graphique via ~/.config/autostart/
(deploy/hexapod-gamepad-autolaunch.desktop, installe par install.sh). Comme il
tourne DANS la session, il a le DISPLAY -> il peut ouvrir la fenetre GUI
(un process lance depuis udev/root ne le pourrait pas).

Comportement :
  - poll evdev toutes les POLL_S secondes ;
  - au FRONT MONTANT (une manette vient d'apparaitre), selon le reglage
    `gamepad_connect_action` :
      * "gui"   -> lance la GUI complete (si pas deja lancee) ;
      * "pilot" -> lance le pilotage headless controller/gamepad.py (si ni la
                   GUI ni un pilotage ne tournent deja - les deux grabbent la
                   manette en exclusif, un seul a la fois) ;
      * "none"  -> ne rien lancer ;
  - ne ferme RIEN a la deconnexion : le bouton EXIT de la GUI reste maitre
    (on ne reintroduit pas le service qui respawn, retire exprement).

Reglage : page "Parametres" du menu manette (appui Options) ou onglet Manette
de la GUI -> ~/.config/hexapod/settings.json. Relu a chaque front montant,
donc l'effet est immediat sans redemarrer le watcher.
"""

import subprocess
import sys
import time

PROJECT_DIR = "/home/will/Applications/Hexapod"

# Meme commande que le lanceur bureau (deploy/hexapod-gui.desktop).
# PAS d'override DISPLAY : ce watcher tourne DANS la session, il herite
# du bon display. Le figer (":1") casse des que gdm change de numero --
# c'est arrive en activant l'autologin, qui fait passer la session a ":0".
GUI_CMD = [
    "/usr/bin/python3",
    f"{PROJECT_DIR}/gui/app.py", "--port", "8888",
]
# Pilotage headless : le CLI standalone se connecte au moteur C++ (TCP :8888)
# et auto-detecte la manette. Pas de fenetre -> pas besoin de DISPLAY.
PILOT_CMD = [
    "/usr/bin/python3", f"{PROJECT_DIR}/controller/gamepad.py",
    "--host", "127.0.0.1", "--port", "8888",
]
POLL_S = 2

# Modules partages du projet (source unique). gui/__init__.py est vide et
# gamepad_detect/app_settings sont sans Qt -> import headless OK.
sys.path.insert(0, PROJECT_DIR)
from gui.gamepad_detect import gamepad_present        # noqa: E402
from gui.app_settings import gamepad_connect_action   # noqa: E402


def _running(pattern: str) -> bool:
    return subprocess.run(
        ["pgrep", "-f", pattern],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0


def gui_running() -> bool:
    return _running("gui/app.py")


def pilot_running() -> bool:
    return _running("controller/gamepad.py")


def _launch(cmd):
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _on_gamepad_connected():
    """Front montant : lance l'action choisie par l'utilisateur."""
    action = gamepad_connect_action()
    if action == "gui":
        if not gui_running():
            _launch(GUI_CMD)
    elif action == "pilot":
        # GUI et pilotage headless grabbent tous deux la manette en exclusif :
        # ne lancer le CLI que si rien d'autre ne la tient deja.
        if not gui_running() and not pilot_running():
            _launch(PILOT_CMD)
    # action == "none" -> rien


def main():
    prev = False
    while True:
        try:
            cur = gamepad_present()
            if cur and not prev:
                _on_gamepad_connected()
            prev = cur
        except Exception:
            # Watcher resilient : ne meurt jamais sur une erreur transitoire
            # (device qui disparait pendant l'enumeration, etc.).
            pass
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
