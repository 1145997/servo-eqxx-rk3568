"""Manette réseau (PLAN_DEPORT_VIDEO étape 5) — Gamepad API → triplets evdev.

Le client (navigateur) envoie des instantanés d'état complets à ~50 Hz sur le
WS /input : {seq, axes: [4 floats -1..1], buttons: [[pressed, value], ...]}
aux index du "standard mapping" W3C (vérifié sur la DS4 à l'étape 3).

Ce module les convertit en triplets evdev (type, code, value) IDENTIQUES à ce
qu'aurait produit hid-playstation pour la même gestuelle : mêmes codes, mêmes
plages de valeurs (sticks/gâchettes 0..255, D-pad ±1), même comportement
"uniquement les changements". Tout l'aval de gui/gamepad_thread.py (mapping,
deadzones, dispatch, pump 50 Hz) fonctionne donc sans savoir que la manette
est à l'autre bout du réseau.

Contrainte : importable SANS evdev et SANS Qt (développement et tests sur le
PC, cf. plan 2.8) — les codes evdev sont des constantes numériques de l'ABI
kernel, recopiées ici avec leur nom.
"""

import threading
import time
from typing import List, Optional, Tuple

# Types d'événements evdev
EV_KEY = 1
EV_ABS = 3

# Codes evdev (linux/input-event-codes.h — ABI stable)
ABS_X, ABS_Y, ABS_Z = 0, 1, 2          # stick G x/y, gâchette L2
ABS_RX, ABS_RY, ABS_RZ = 3, 4, 5       # stick D x/y, gâchette R2
ABS_HAT0X, ABS_HAT0Y = 16, 17          # D-pad

# Table statique : index "standard mapping" de la Gamepad API → code evdev.
# Pure correspondance (le mapping des ACTIONS reste dans gamepad_mapping.json).
AXIS_TABLE = {0: ABS_X, 1: ABS_Y, 2: ABS_RX, 3: ABS_RY}
BUTTON_TABLE = {
    0: 304,   # BTN_SOUTH (Croix)
    1: 305,   # BTN_EAST (Rond)
    2: 308,   # BTN_WEST (Carré)
    3: 307,   # BTN_NORTH (Triangle)
    4: 310,   # BTN_TL (L1)
    5: 311,   # BTN_TR (R1)
    6: 312,   # BTN_TL2 (L2 — aussi ABS_Z, cf. TRIGGER_ABS)
    7: 313,   # BTN_TR2 (R2 — aussi ABS_RZ)
    8: 314,   # BTN_SELECT (Share)
    9: 315,   # BTN_START (Options)
    10: 317,  # BTN_THUMBL (L3)
    11: 318,  # BTN_THUMBR (R3)
    # 12-15 : D-pad → axes HAT (cf. _hat_from_buttons)
    16: 316,  # BTN_MODE (PS)
    17: 272,  # BTN_LEFT — clic touchpad DS4, index NON standard exposé par
              # Chrome (point ouvert §9 du plan) : beep si présent, rien sinon
}
TRIGGER_ABS = {6: ABS_Z, 7: ABS_RZ}    # valeur analogique des gâchettes

# Battement (failsafe étape 1) : frais = frame reçue il y a < 300 ms.
FRESH_S = 0.3
# Trou de frames au-delà duquel on force une ré-émission de l'état (le
# watchdog C++ a pu couper le pilote à 600 ms : sans resync, la déduplication
# de HexapodController laisserait le robot arrêté stick tenu — cf. PROTOCOL.md).
RESYNC_GAP_S = 0.6


class _AbsRange:
    """Le minimum dont normalize_axis a besoin (attributs .min/.max)."""
    def __init__(self, lo: int, hi: int):
        self.min = lo
        self.max = hi


def _stick_raw(v: float) -> int:
    """[-1, 1] → 0..255 (convention hid-playstation, centre 128)."""
    v = max(-1.0, min(1.0, v))
    return max(0, min(255, round((v + 1.0) * 127.5)))


def _trigger_raw(v: float) -> int:
    """0..1 → 0..255."""
    return max(0, min(255, round(max(0.0, min(1.0, v)) * 255)))


def _hat_from_buttons(buttons) -> Tuple[int, int]:
    """D-pad boutons 12..15 → (hat_x, hat_y) evdev (-1/0/+1, +y = bas)."""
    def pressed(i):
        return len(buttons) > i and bool(buttons[i][0])
    return (int(pressed(15)) - int(pressed(14)),
            int(pressed(13)) - int(pressed(12)))


class NetworkGamepadSource:
    """Source d'événements pour GamepadThread, alimentée par le WS /input.

    push_state()/close() sont appelés depuis le thread WS du stream_server ;
    poll()/fresh()/take_resync() depuis le GamepadThread. Synchronisation par
    Condition (poll dort dessus au lieu du select evdev).
    """

    wants_beat = True   # pilote annoncé : le pump enverra "beat" (étape 1)

    def __init__(self):
        self._cond = threading.Condition()
        self._pending: List[dict] = []
        self._closed = False
        self._last_push = 0.0
        self._resync = False
        # État précédent (baseline neutre : sticks centrés, tout relâché)
        self._axes = [0.0, 0.0, 0.0, 0.0]
        self._buttons = [(0, 0.0)] * 18
        self._hat = (0, 0)

    # ── Côté WS (stream_server) ──

    def push_state(self, state: dict):
        with self._cond:
            if self._closed:
                return
            now = time.monotonic()
            if self._last_push and now - self._last_push > RESYNC_GAP_S:
                self._resync = True
            self._last_push = now
            self._pending.append(state)
            self._cond.notify()

    def close(self):
        with self._cond:
            self._closed = True
            self._cond.notify()

    # ── Interface source (GamepadThread) ──

    def open(self):
        pass

    def abs_info(self):
        r255 = _AbsRange(0, 255)
        return {ABS_X: r255, ABS_Y: r255, ABS_RX: r255, ABS_RY: r255,
                ABS_Z: r255, ABS_RZ: r255,
                ABS_HAT0X: _AbsRange(-1, 1), ABS_HAT0Y: _AbsRange(-1, 1)}

    def poll(self, timeout_s: float) -> List[Tuple[int, int, int]]:
        with self._cond:
            if not self._pending and not self._closed:
                self._cond.wait(timeout_s)
            if self._closed:
                raise OSError("pilote réseau déconnecté")
            states, self._pending = self._pending, []
        events: List[Tuple[int, int, int]] = []
        for s in states:
            events.extend(self._diff(s))
        return events

    def fresh(self) -> bool:
        return time.monotonic() - self._last_push < FRESH_S

    def take_resync(self) -> bool:
        with self._cond:
            r, self._resync = self._resync, False
            return r

    # ── Diff état → triplets (uniquement les changements, comme evdev) ──

    def _diff(self, state: dict) -> List[Tuple[int, int, int]]:
        events = []
        buttons = state.get("buttons") or []
        axes = state.get("axes") or []

        # Boutons : fronts appuyé/relâché
        for idx, code in BUTTON_TABLE.items():
            pressed = 1 if (len(buttons) > idx and buttons[idx][0]) else 0
            if pressed != self._buttons[idx][0]:
                events.append((EV_KEY, code, pressed))
        # Gâchettes : valeur analogique en plus du front (comme hid-playstation)
        for idx, code in TRIGGER_ABS.items():
            value = float(buttons[idx][1]) if len(buttons) > idx else 0.0
            raw = _trigger_raw(value)
            if raw != _trigger_raw(self._buttons[idx][1]):
                events.append((EV_ABS, code, raw))
        # D-pad → axes HAT
        hat = _hat_from_buttons(buttons)
        if hat[0] != self._hat[0]:
            events.append((EV_ABS, ABS_HAT0X, hat[0]))
        if hat[1] != self._hat[1]:
            events.append((EV_ABS, ABS_HAT0Y, hat[1]))
        # Sticks
        for idx, code in AXIS_TABLE.items():
            v = float(axes[idx]) if len(axes) > idx else 0.0
            raw = _stick_raw(v)
            if raw != _stick_raw(self._axes[idx]):
                events.append((EV_ABS, code, raw))

        self._buttons = [
            (1 if (len(buttons) > i and buttons[i][0]) else 0,
             float(buttons[i][1]) if len(buttons) > i else 0.0)
            for i in range(18)
        ]
        self._axes = [float(axes[i]) if len(axes) > i else 0.0 for i in range(4)]
        self._hat = hat
        return events
