"""Module controller : logique de pilotage gamepad reutilisable.

Expose les classes utilisees a la fois par le CLI standalone
(controller/gamepad.py) et par la GUI (gui/gamepad_thread.py).
"""

from .gamepad import (
    GamepadMapping,
    HexapodController,
    GAITS,
    GAIT_LABELS,
    normalize_axis,
    apply_deadzone,
    find_gamepad,
    list_devices,
    handle_action,
    DEFAULT_MAPPING,
)

__all__ = [
    "GamepadMapping",
    "HexapodController",
    "GAITS",
    "GAIT_LABELS",
    "normalize_axis",
    "apply_deadzone",
    "find_gamepad",
    "list_devices",
    "handle_action",
    "DEFAULT_MAPPING",
]
