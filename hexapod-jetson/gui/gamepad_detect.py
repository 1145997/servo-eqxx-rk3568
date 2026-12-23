"""Detection des manettes evdev — source unique partagee.

Utilise par l'onglet Manette (gui/gamepad_widget.py : combo des devices +
auto-activation) ET par le watcher d'auto-lancement de la GUI
(deploy/gamepad-autolaunch.py). Conformement au principe "source unique" du
projet, la logique vit ici et n'est pas recopiee.

Stdlib + evdev uniquement (pas de Qt) : le watcher headless doit pouvoir
l'importer sans tirer PySide6.
"""

import os

import evdev
from evdev import ecodes


# --- Cache de scan -----------------------------------------------------------
#
# POURQUOI : le scan complet OUVRE chaque /dev/input/event* (13 sur cette
# machine), interroge ses capacites puis le referme. C'est de l'I/O bloquante,
# et gamepad_widget l'appelle sur un QTimer toutes les 1.5s DANS LE THREAD
# PRINCIPAL Qt. Mesure au profileur (py-spy sur la GUI reelle) : ~220 ms
# bloques par appel, soit ~13% du temps total -> l'interface gelait environ une
# demi-seconde toutes les deux secondes. Symptome initialement attribue a la
# camera, alors qu'elle n'y etait pour rien.
#
# COMMENT : on ne refait le scan complet que si l'ensemble des devices a
# vraiment change. La signature (chemin, inode) se calcule avec de simples
# stat() — sans ouvrir les devices — donc elle coute quelques microsecondes.
# L'inode est inclus pour detecter un debranchement/rebranchement qui
# reattribuerait le meme chemin (le noeud recree a un inode different).
_scan_signature = None
_scan_result: list = []


def _devices_signature():
    sig = []
    for p in evdev.list_devices():        # simple glob + test d'acces
        try:
            st = os.stat(p)
            sig.append((p, st.st_ino))
        except OSError:
            continue
    return tuple(sorted(sig))


def detect_gamepads(force: bool = False):
    """Liste [(path, name)] des /dev/input/event* qui sont de vrais gamepads.

    Critere : stick gauche (ABS_X) + bouton gamepad (BTN_GAMEPAD = BTN_SOUTH).
    Ecarte les sous-devices DS4 crees par hid-playstation (Touchpad, Motion
    Sensors) qui ont un ABS_X mais pas de bouton gamepad.

    Resultat mis en cache tant que l'ensemble des devices ne bouge pas
    (cf. commentaire ci-dessus) ; force=True impose un scan complet."""
    global _scan_signature, _scan_result

    signature = _devices_signature()
    if not force and signature == _scan_signature:
        return list(_scan_result)

    out = []
    for p in evdev.list_devices():
        try:
            d = evdev.InputDevice(p)
        except (FileNotFoundError, PermissionError):
            continue
        try:
            caps = d.capabilities()
            if ecodes.EV_ABS not in caps or ecodes.EV_KEY not in caps:
                continue
            abs_codes = {c for c, _ in caps[ecodes.EV_ABS]}
            key_codes = set(caps[ecodes.EV_KEY])
            if ecodes.ABS_X in abs_codes and ecodes.BTN_GAMEPAD in key_codes:
                out.append((d.path, d.name))
        except Exception:
            continue
        finally:
            try:
                d.close()
            except Exception:
                pass

    _scan_signature, _scan_result = signature, out
    return list(out)


def gamepad_present():
    """True s'il y a au moins un gamepad connecte (utilise par le watcher)."""
    return bool(detect_gamepads())
