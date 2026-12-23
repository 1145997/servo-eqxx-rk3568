"""Remappage des touches (PLAN_DEPORT_VIDEO étape 7 — menu de l'appli).

L'appli Android envoie des index du « standard mapping » W3C ; ce module les
traduit en entrées de `controller/gamepad_mapping.json`, LA configuration du
robot — celle qu'utilise aussi la manette branchée en local (décision user :
une seule source de vérité, un remappage vaut partout).

Deux sections du fichier sont concernées :
  - `buttons` : {nom: {code: "BTN_A", action: "stand"}}
  - `dpad`    : {nom: {axis: "ABS_HAT0Y", value: -1, action: "mode:standard"}}
Les sticks (`axes`) ne sont pas remappables ici : leur rôle est structurel
(marche, orientation), pas une action ponctuelle.

Conflit : réassigner une touche déjà prise ÉCHANGE les deux actions plutôt
que d'en laisser une orpheline — après un remappage, tout reste jouable.

Importable sans Qt ni evdev : uniquement de la manipulation de JSON, donc
testable sur le poste de dev (cf. plan §5).
"""

import json
import os
import threading
from pathlib import Path
from typing import Optional

# Le menu de l'appli (thread HTTP) et le menu manette de la GUI (thread Qt)
# écrivent le même fichier : une assignation est un lire-modifier-écrire, donc
# à sérialiser. Même processus pour les deux, un verrou de module suffit.
_ecriture = threading.Lock()

# Index du standard mapping W3C → code evdev tel qu'écrit dans le fichier.
# Même table que gui/gamepad_net.py, côté noms (le fichier stocke des noms).
# ⚠️ PIÈGE : evdev appelle BTN_X le TRIANGLE (BTN_NORTH) et BTN_Y le CARRÉ
# (BTN_WEST) — l'inverse des noms Android (KEYCODE_BUTTON_X = Carré). On
# n'écrit donc que les noms canoniques SOUTH/EAST/NORTH/WEST, sans ambiguïté,
# et ALIAS ramène les autres écritures à ceux-là pour les comparaisons.
INDEX_VERS_CODE = {
    0: "BTN_SOUTH", 1: "BTN_EAST", 2: "BTN_WEST", 3: "BTN_NORTH",
    4: "BTN_TL", 5: "BTN_TR", 6: "BTN_TL2", 7: "BTN_TR2",
    8: "BTN_SELECT", 9: "BTN_START",
    10: "BTN_THUMBL", 11: "BTN_THUMBR",
    16: "BTN_MODE", 17: "BTN_LEFT",
}
# D-pad : pas des boutons mais des axes « chapeau ».
INDEX_VERS_DPAD = {
    12: ("ABS_HAT0Y", -1), 13: ("ABS_HAT0Y", 1),
    14: ("ABS_HAT0X", -1), 15: ("ABS_HAT0X", 1),
}

# Écritures équivalentes du même bouton physique (le fichier historique mélange
# les deux conventions) : sans cette normalisation, deux actions pouvaient
# atterrir sur la même touche sans que le conflit soit détecté (test à l'appui).
ALIAS = {
    "BTN_A": "BTN_SOUTH", "BTN_B": "BTN_EAST",
    "BTN_X": "BTN_NORTH", "BTN_Y": "BTN_WEST",
}


def canonique(cle: str) -> str:
    return ALIAS.get(cle, cle)


# Noms lisibles pour l'appli (pas de jargon evdev à l'écran).
LIBELLES = {
    "BTN_A": "Croix", "BTN_B": "Rond", "BTN_X": "Carré", "BTN_Y": "Triangle",
    "BTN_SOUTH": "Croix", "BTN_EAST": "Rond", "BTN_WEST": "Carré", "BTN_NORTH": "Triangle",
    "BTN_TL": "L1", "BTN_TR": "R1", "BTN_TL2": "L2", "BTN_TR2": "R2",
    "BTN_SELECT": "Share", "BTN_START": "Options",
    "BTN_THUMBL": "L3", "BTN_THUMBR": "R3",
    "BTN_MODE": "PS", "BTN_LEFT": "Touchpad",
    "ABS_HAT0Y=-1": "D-pad haut", "ABS_HAT0Y=1": "D-pad bas",
    "ABS_HAT0X=-1": "D-pad gauche", "ABS_HAT0X=1": "D-pad droite",
}

# Noms lisibles des ACTIONS. Ici et pas dans chaque interface : le menu manette
# de la GUI, l'onglet Manette et l'appli Android affichent les mêmes intitulés.
LIBELLES_ACTION = {
    "stand": "Stand (lever)",
    "sit": "Sit (assis)",
    "home": "Home (retour)",
    "bounce": "Bounce",
    "gait_prev": "Gait precedent",
    "gait_next": "Gait suivant",
    "race_hold": "Race (maintenu)",
    "torque": "Torque on/off",
    "beep": "Beep",
    "crab": "Crabe (lateral)",
    "keep": "Keep (pattes figees)",
    "follow_hold": "Suivi de cible (maintenu)",
    "quit": "Quitter (appui long : arret + GUI)",
    "open_remap_menu": "Menu manette",
}


def libelle_action(action: str) -> str:
    if action.startswith("mode:"):
        return f"Mode {action.split(':', 1)[1]}"
    return LIBELLES_ACTION.get(action, action)


# Options ouvre le menu de réglages de l'appli : la seule touche intouchable
# (sinon plus aucun moyen d'accéder aux réglages, remappage compris).
ACTION_VERROUILLEE = "open_remap_menu"


def _cle(entree: dict) -> str:
    """Clé d'une entrée : "BTN_A" ou "ABS_HAT0Y=-1"."""
    if "code" in entree:
        return entree["code"]
    return f"{entree['axis']}={entree['value']}"


def _cle_index(index: int) -> Optional[str]:
    if index in INDEX_VERS_CODE:
        return INDEX_VERS_CODE[index]
    if index in INDEX_VERS_DPAD:
        axe, valeur = INDEX_VERS_DPAD[index]
        return f"{axe}={valeur}"
    return None


def lire(chemin) -> list:
    """Entrées affichables : [{action, touche, libelle, verrouille}]."""
    data = json.loads(Path(chemin).read_text(encoding="utf-8"))
    entrees = []
    for section in ("buttons", "dpad"):
        for cfg in data.get(section, {}).values():
            cle = canonique(_cle(cfg))
            entrees.append({
                "action": cfg["action"],
                "touche": cle,
                "libelle": LIBELLES.get(cle, cle),
                "libelle_action": libelle_action(cfg["action"]),
                "verrouille": cfg["action"] == ACTION_VERROUILLEE,
            })
    entrees.sort(key=lambda e: e["action"])
    return entrees


def assigner(chemin, action: str, index: int) -> str:
    """Donne à `action` la touche d'index W3C `index` (appli Android)."""
    cible = _cle_index(index)
    if cible is None:
        return "touche non remappable"
    return assigner_touche(chemin, action, cible)


def assigner_touche(chemin, action: str, cible: str) -> str:
    """Donne la touche `cible` ("BTN_A" ou "ABS_HAT0Y=-1") à `action`.

    Retourne "" si tout va bien, sinon la raison du refus. Échange les touches
    si la cible est déjà prise. Point d'entrée COMMUN au menu de l'appli et au
    menu manette de la GUI locale : une seule implémentation décide ce qui est
    permis et ce que devient le fichier."""
    if action == ACTION_VERROUILLEE or canonique(cible) == "BTN_START":
        return "Options est réservé au menu"
    with _ecriture:
        return _assigner(Path(chemin), action, cible)


def _assigner(chemin: Path, action: str, cible: str) -> str:
    data = json.loads(chemin.read_text(encoding="utf-8"))

    # Localiser l'action à remapper et l'éventuel occupant de la touche.
    place_action = place_occupant = None
    for section in ("buttons", "dpad"):
        for nom, cfg in data.get(section, {}).items():
            if cfg["action"] == action:
                place_action = (section, nom)
            if canonique(_cle(cfg)) == canonique(cible):
                place_occupant = (section, nom)
    if place_action is None:
        return "action inconnue"
    if place_occupant is not None and data[place_occupant[0]][place_occupant[1]]["action"] \
            == ACTION_VERROUILLEE:
        return "Options est réservé au menu"

    ancienne = canonique(_cle(data[place_action[0]][place_action[1]]))
    if ancienne == canonique(cible):
        return ""   # déjà en place, rien à faire

    def poser(section_nom, cle):
        """Écrit la touche `cle` sur l'entrée, en la déplaçant de section si
        besoin (un bouton et une direction de croix ne vivent pas au même
        endroit dans le fichier)."""
        section, nom = section_nom
        cfg = data[section].pop(nom)
        cfg.pop("code", None)
        cfg.pop("axis", None)
        cfg.pop("value", None)
        # Le commentaire annonce la touche avant le « -> » : le laisser mentir
        # après un remappage rendrait le fichier trompeur pour qui l'ouvre.
        if "comment" in cfg:
            reste = cfg["comment"].split("->", 1)
            cfg["comment"] = f"{LIBELLES.get(cle, cle)} ->{reste[1]}" \
                if len(reste) == 2 else cfg["comment"]
        # `device: touchpad` ne vaut que pour le clic du pavé tactile.
        if cle != "BTN_LEFT":
            cfg.pop("device", None)
        if "=" in cle:
            axe, valeur = cle.split("=")
            cfg["axis"], cfg["value"] = axe, int(valeur)
            data.setdefault("dpad", {})[nom] = cfg
        else:
            cfg["code"] = cle
            data.setdefault("buttons", {})[nom] = cfg

    # Échange : l'occupant récupère l'ancienne touche, sinon il resterait
    # sans aucune touche assignée.
    if place_occupant is not None:
        poser(place_occupant, ancienne)
    poser(place_action, cible)

    # Écriture par fichier temporaire puis renommage : un remplacement atomique
    # garantit qu'un rechargement concurrent ne lise jamais un mapping tronqué
    # — ce serait une manette sans aucune touche, en pleine marche.
    tampon = chemin.with_suffix(chemin.suffix + ".tmp")
    tampon.write_text(json.dumps(data, indent=4, ensure_ascii=False) + "\n",
                      encoding="utf-8")
    os.replace(tampon, chemin)
    return ""
