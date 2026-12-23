"""Test de la source manette réseau (étape 5) — sans evdev, sans Qt, sans robot.

Le critère du plan : une séquence d'états synthétique (ce que le navigateur
envoie sur /input) doit produire le MÊME flux de triplets (type, code, value)
que ce qu'evdev/hid-playstation aurait rapporté pour la même gestuelle —
mêmes codes, mêmes plages (sticks 0..255, D-pad ±1), uniquement les
changements.

Lancement : python3 tests/test_gamepad_net.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gui.gamepad_net import (
    NetworkGamepadSource, EV_KEY, EV_ABS,
    ABS_X, ABS_Y, ABS_RX, ABS_RY, ABS_Z, ABS_RZ, ABS_HAT0X, ABS_HAT0Y,
)

BTN_SOUTH, BTN_TR2, BTN_START = 304, 313, 315


def require(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def state(axes=None, pressed=(), triggers=None):
    """Construit un instantané Gamepad API (standard mapping)."""
    buttons = [[0, 0.0] for _ in range(17)]
    for i in pressed:
        buttons[i] = [1, 1.0]
    for i, v in (triggers or {}).items():
        buttons[i] = [1 if v > 0 else 0, v]
    return {"seq": 0, "axes": list(axes or [0, 0, 0, 0]), "buttons": buttons}


def normalize(raw, lo, hi):
    """Réplique de controller.normalize_axis (importable ici sans evdev)."""
    center, half = (lo + hi) / 2, (hi - lo) / 2
    return (raw - center) / half


def test_stick():
    src = NetworkGamepadSource()
    # Stick gauche poussé à fond en avant (Gamepad API : haut = -1 sur l'axe 1)
    src.push_state(state(axes=[0, -1, 0, 0]))
    ev = src.poll(0.1)
    require(ev == [(EV_ABS, ABS_Y, 0)], f"stick avant: {ev}")
    # Même valeur re-poussée : evdev ne rapporte que les changements → rien
    src.push_state(state(axes=[0, -1, 0, 0]))
    require(src.poll(0.05) == [], "état identique ne doit rien émettre")
    # Retour au centre → 128 (convention hid-playstation 0..255)
    src.push_state(state())
    ev = src.poll(0.1)
    require(ev == [(EV_ABS, ABS_Y, 128)], f"stick centre: {ev}")
    # La valeur raw doit se renormaliser comme un vrai evdev DS4
    info = src.abs_info()[ABS_Y]
    require(abs(normalize(0, info.min, info.max) - (-1.0)) < 0.01,
            "raw 0 doit renormaliser vers -1")
    require(abs(normalize(128, info.min, info.max)) < 0.01,
            "raw 128 doit renormaliser vers 0")
    print("  sticks (codes, 0..255, changements seuls) OK")


def test_demi_stick():
    src = NetworkGamepadSource()
    src.push_state(state(axes=[0.5, 0, 0, 0]))
    ev = src.poll(0.1)
    require(len(ev) == 1 and ev[0][:2] == (EV_ABS, ABS_X), f"demi-stick: {ev}")
    info = src.abs_info()[ABS_X]
    require(abs(normalize(ev[0][2], info.min, info.max) - 0.5) < 0.01,
            f"raw {ev[0][2]} devrait renormaliser vers +0.5")
    print("  demi-course round-trip OK")


def test_boutons():
    src = NetworkGamepadSource()
    src.push_state(state(pressed=(0,)))          # Croix appuyée
    require(src.poll(0.1) == [(EV_KEY, BTN_SOUTH, 1)], "front appui Croix")
    src.push_state(state(pressed=(0,)))          # maintenue
    require(src.poll(0.05) == [], "maintien ne réémet pas")
    src.push_state(state())                      # relâchée
    require(src.poll(0.1) == [(EV_KEY, BTN_SOUTH, 0)], "front relâché Croix")
    # Options (index 9) = BTN_START — le bouton du menu local
    src.push_state(state(pressed=(9,)))
    require(src.poll(0.1) == [(EV_KEY, BTN_START, 1)], "Options → BTN_START")
    print("  boutons (fronts appui/relâché) OK")


def test_gachette():
    src = NetworkGamepadSource()
    # R2 (index 7) mi-course : front bouton + valeur analogique, comme
    # hid-playstation qui émet BTN_TR2 ET ABS_RZ
    src.push_state(state(triggers={7: 0.5}))
    ev = src.poll(0.1)
    require((EV_KEY, BTN_TR2, 1) in ev, f"front R2 absent: {ev}")
    require((EV_ABS, ABS_RZ, 128) in ev, f"analogique R2 absent: {ev}")
    src.push_state(state())
    ev = src.poll(0.1)
    require((EV_KEY, BTN_TR2, 0) in ev and (EV_ABS, ABS_RZ, 0) in ev,
            f"relâché R2: {ev}")
    print("  gâchettes (front + analogique) OK")


def test_dpad():
    src = NetworkGamepadSource()
    src.push_state(state(pressed=(12,)))         # D-pad haut
    require(src.poll(0.1) == [(EV_ABS, ABS_HAT0Y, -1)], "D-pad haut → HAT0Y=-1")
    src.push_state(state())
    require(src.poll(0.1) == [(EV_ABS, ABS_HAT0Y, 0)], "relâché → HAT0Y=0")
    src.push_state(state(pressed=(15,)))         # D-pad droite
    require(src.poll(0.1) == [(EV_ABS, ABS_HAT0X, 1)], "D-pad droite → HAT0X=1")
    print("  D-pad -> axes HAT OK")


def test_fraicheur_et_resync():
    src = NetworkGamepadSource()
    src.push_state(state())
    src.poll(0.05)
    require(src.fresh(), "frais juste après une frame")
    require(not src.take_resync(), "pas de resync sans trou")
    # Trou de frames > RESYNC_GAP_S (perte réseau, coupure watchdog probable)
    src._last_push -= 1.0   # simule 1 s d'ancienneté sans attendre
    require(not src.fresh(), "plus frais après le trou")
    src.push_state(state(axes=[0, -1, 0, 0]))
    src.poll(0.05)
    require(src.take_resync(), "resync attendu après un trou de frames")
    require(not src.take_resync(), "resync consommé une seule fois")
    print("  fraîcheur (battement) + resync après trou OK")


def test_fermeture():
    src = NetworkGamepadSource()
    src.close()
    try:
        src.poll(0.05)
        require(False, "poll doit lever OSError après close")
    except OSError:
        pass
    print("  fermeture -> OSError (chemin deconnexion manette) OK")


if __name__ == "__main__":
    print("=== Test NetworkGamepadSource (étape 5) ===")
    test_stick()
    test_demi_stick()
    test_boutons()
    test_gachette()
    test_dpad()
    test_fraicheur_et_resync()
    test_fermeture()
    print("=== Tous les tests gamepad_net passent ===")
