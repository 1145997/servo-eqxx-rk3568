"""Tests du remappage des touches — sans Qt, sans evdev, sans robot.

Le fichier de mapping est LA configuration du robot, partagée avec la manette
branchée en local : une écriture fautive casserait aussi le pilotage local.
D'où ces tests sur une copie de travail.

Lancement : python3 tests/test_gamepad_remap.py
"""

import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Console Windows en cp1252 : sans ça, un message d'échec contenant une flèche
# lève UnicodeEncodeError et masque la vraie cause.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from gui.gamepad_remap import assigner, assigner_touche, canonique, lire

REEL = Path(__file__).resolve().parent.parent / "controller" / "gamepad_mapping.json"


def require(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def copie(tmp):
    """Copie du VRAI mapping : les tests valent sur la config réelle."""
    dest = Path(tmp) / "mapping.json"
    shutil.copy(REEL, dest)
    return dest


def touche_de(chemin, action):
    return next((e["touche"] for e in lire(chemin) if e["action"] == action), None)


def test_lecture():
    with tempfile.TemporaryDirectory() as tmp:
        entrees = lire(copie(tmp))
        actions = {e["action"] for e in entrees}
        require("stand" in actions and "torque" in actions, f"actions lues : {actions}")
        require("mode:standard" in actions, "les directions du D-pad doivent être lues")
        stand = next(e for e in entrees if e["action"] == "stand")
        require(stand["libelle"] == "Croix", f"libellé lisible attendu : {stand}")
        options = next(e for e in entrees if e["action"] == "open_remap_menu")
        require(options["verrouille"], "Options doit être marqué verrouillé")
    print("  lecture (actions, libellés, verrou) OK")


def test_assignation_simple():
    with tempfile.TemporaryDirectory() as tmp:
        m = copie(tmp)
        avant_bounce = touche_de(m, "bounce")          # BTN_WEST (Carré)
        require(assigner(m, "bounce", 3) == "", "assignation Triangle refusée")
        require(touche_de(m, "bounce") == "BTN_NORTH",
                f"bounce a {touche_de(m, 'bounce')}")
        # Triangle était pris par "home" : il doit avoir récupéré l'ancienne
        # touche de bounce, pas se retrouver sans rien.
        require(touche_de(m, "home") == avant_bounce,
                f"home devait récupérer {avant_bounce}, a {touche_de(m, 'home')}")
    print("  assignation + échange des touches OK")


def test_bouton_vers_dpad():
    with tempfile.TemporaryDirectory() as tmp:
        m = copie(tmp)
        # "beep" (clic touchpad) part sur la direction haut du D-pad, qui est
        # occupée par mode:standard → échange entre les deux sections.
        require(assigner(m, "beep", 12) == "", "assignation D-pad refusée")
        require(touche_de(m, "beep") == "ABS_HAT0Y=-1", touche_de(m, "beep"))
        require(touche_de(m, "mode:standard") == "BTN_LEFT",
                f"mode:standard → {touche_de(m, 'mode:standard')}")
        # Le fichier reste cohérent : la section dpad ne garde que des axes.
        data = json.loads(m.read_text(encoding="utf-8"))
        for cfg in data["dpad"].values():
            require("axis" in cfg and "code" not in cfg, f"entrée dpad bâtarde : {cfg}")
        for cfg in data["buttons"].values():
            require("code" in cfg and "axis" not in cfg, f"entrée bouton bâtarde : {cfg}")
    print("  déplacement bouton ↔ D-pad OK")


def test_options_intouchable():
    with tempfile.TemporaryDirectory() as tmp:
        m = copie(tmp)
        avant = touche_de(m, "open_remap_menu")
        require(assigner(m, "open_remap_menu", 0) != "", "Options ne doit pas bouger")
        require(assigner(m, "stand", 9) != "", "on ne doit pas voler la touche Options")
        require(touche_de(m, "open_remap_menu") == avant, "Options a bougé")
        require(touche_de(m, "stand") == "BTN_SOUTH", "stand ne devait pas changer")
    print("  Options réservé au menu OK")


def test_menu_local():
    """Le menu manette de la GUI passe par le MEME module (assigner_touche) :
    il capture un nom evdev, pas un index W3C. Sa garde maison protegeait
    BTN_TR2 (= R2) en croyant proteger Options — Options etait donc volable,
    ce qui enfermait l'utilisateur hors du menu."""
    with tempfile.TemporaryDirectory() as tmp:
        m = copie(tmp)
        require(assigner_touche(m, "stand", "BTN_START") != "",
                "Options doit rester inviolable, meme depuis le menu local")
        require(touche_de(m, "open_remap_menu") == "BTN_START", "Options a bouge")
        require(assigner_touche(m, "sit", "BTN_TR2") == "",
                "R2 doit etre assignable (l'ancienne garde le refusait)")
        require(touche_de(m, "sit") == "BTN_TR2", touche_de(m, "sit"))
        require(touche_de(m, "race_hold") == "BTN_EAST",
                f"race_hold devait recuperer Rond, a {touche_de(m, 'race_hold')}")
    print("  menu local : Options protege, R2 assignable OK")


def test_refus_divers():
    with tempfile.TemporaryDirectory() as tmp:
        m = copie(tmp)
        require(assigner(m, "stand", 99) != "", "index inconnu doit être refusé")
        require(assigner(m, "action_qui_nexiste_pas", 0) != "", "action inconnue refusée")
        require(assigner(m, "stand", 0) == "", "réassigner la même touche = sans effet")
        require(touche_de(m, "stand") == "BTN_SOUTH", "stand doit être resté sur Croix")
    print("  refus (index inconnu, action inconnue, no-op) OK")


def test_fichier_toujours_valide():
    with tempfile.TemporaryDirectory() as tmp:
        m = copie(tmp)
        for action, index in (("sit", 5), ("torque", 1), ("keep", 12), ("crab", 7)):
            assigner(m, action, index)
        data = json.loads(m.read_text(encoding="utf-8"))
        require("deadzone" in data and "axes" in data, "sections non touchées perdues")
        actions = [c["action"] for s in ("buttons", "dpad") for c in data[s].values()]
        require(len(actions) == len(set(actions)), f"action en double : {actions}")
        touches = []
        for s in ("buttons", "dpad"):
            for c in data[s].values():
                touches.append(canonique(c.get("code") or f"{c['axis']}={c['value']}"))
        require(len(touches) == len(set(touches)), f"touche en double : {touches}")
    print("  fichier valide après plusieurs remappages OK")


if __name__ == "__main__":
    print("=== Test remappage des touches ===")
    test_lecture()
    test_assignation_simple()
    test_bouton_vers_dpad()
    test_options_intouchable()
    test_menu_local()
    test_refus_divers()
    test_fichier_toujours_valide()
    print("=== Tous les tests de remappage passent ===")
