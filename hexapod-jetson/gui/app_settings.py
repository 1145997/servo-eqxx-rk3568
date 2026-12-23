"""Reglages applicatifs persistes de la GUI (preferences utilisateur).

Source unique pour les preferences stockees dans
``~/.config/hexapod/settings.json``. Distinct de la calibration servo
(servo_calibration.json) et du mapping manette (gamepad_mapping.json).

Stdlib pur (pas de Qt) : importe aussi par le watcher headless
deploy/gamepad-autolaunch.py (qui lit l'action de connexion manette).

Consommateurs (source unique) :
- deploy/gamepad-autolaunch.py : `gamepad_connect_action()` -> GUI / pilotage / rien
- gui/gamepad_thread.py        : `quit_hold_seconds()`      -> appui long PS
- gui/gamepad_widget.py        : les 3 (menu manette + onglet)
"""

import json
from pathlib import Path

SETTINGS_PATH = Path.home() / ".config" / "hexapod" / "settings.json"

# Action declenchee par le watcher quand une manette se connecte :
#   "gui"   -> lance la GUI complete (gui/app.py)
#   "pilot" -> lance le pilotage headless (controller/gamepad.py, sans fenetre)
#   "none"  -> ne rien lancer
CONNECT_ACTIONS = ("gui", "pilot", "none")

# Choix proposes pour la duree d'appui long PS (secondes).
QUIT_HOLD_CHOICES = (1.0, 1.5, 2.0, 2.5)

DEFAULTS = {
    "gamepad_connect_action": "gui",
    # Duree (s) de maintien du bouton PS pour declencher l'arret complet.
    "quit_hold_seconds": 1.5,
    # Activer le controle manette automatiquement a l'ouverture de la GUI.
    "gamepad_autoactivate": True,
}


def _migrate(data: dict) -> dict:
    """Migre l'ancien flag booleen `autolaunch_gui_on_gamepad` vers la nouvelle
    action 3-valeurs `gamepad_connect_action`. Retire l'ancienne cle."""
    if "autolaunch_gui_on_gamepad" in data:
        data = dict(data)
        legacy = data.pop("autolaunch_gui_on_gamepad")
        data.setdefault("gamepad_connect_action", "gui" if legacy else "none")
    return data


def load_settings() -> dict:
    """Lit le fichier de reglages, fusionne avec les defauts. Tolerant :
    fichier absent ou corrompu -> defauts."""
    try:
        data = json.loads(SETTINGS_PATH.read_text())
        if isinstance(data, dict):
            return {**DEFAULTS, **_migrate(data)}
    except (OSError, ValueError):
        pass
    return dict(DEFAULTS)


def save_settings(settings: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps({**DEFAULTS, **settings}, indent=2))


def get_setting(key: str):
    return load_settings().get(key, DEFAULTS.get(key))


def set_setting(key: str, value) -> None:
    s = load_settings()
    s[key] = value
    save_settings(s)


def gamepad_connect_action() -> str:
    """Action a la connexion d'une manette : 'gui' | 'pilot' | 'none'."""
    val = get_setting("gamepad_connect_action")
    return val if val in CONNECT_ACTIONS else "gui"


def quit_hold_seconds() -> float:
    """Duree de maintien du bouton PS pour l'arret complet (bornee 0.3-5.0 s)."""
    try:
        v = float(get_setting("quit_hold_seconds"))
    except (TypeError, ValueError):
        v = DEFAULTS["quit_hold_seconds"]
    return max(0.3, min(5.0, v))


def gamepad_autoactivate() -> bool:
    """Activer le controle manette automatiquement a l'ouverture de la GUI."""
    return bool(get_setting("gamepad_autoactivate"))
