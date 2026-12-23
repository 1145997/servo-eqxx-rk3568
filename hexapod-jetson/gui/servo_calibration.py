"""Source de verite unique pour la calibration servos cote GUI Python.

Ce module est l'endroit *unique* ou vivent les donnees partagees par tous
les widgets qui manipulent des positions servo : servo_test_widget,
servo_config_widget, hexapod_gl_view, hexapod_3d_view.

Flow :
  servo_calibration.json  (ecrit par le panel Config)
          │
          ▼  load_calibration()  (au premier import)
        CALIB dict
          │
          ├── SERVO_DATA     (format historique test_widget : gpio/min/max/mid)
          ├── SERVO_GPIO     (list[6][3] GPIO par leg/joint)
          ├── SERVO_CALIB    (list[6][3] tuples (cal_a, cal_b))
          ├── DEFAULT_CALIB  (dump du fallback hardcode, pour bouton "Defaut")
          └── pwm_to_angle() (helper partage)

Si le JSON n'existe pas ou est corrompu, le module retombe sur les
valeurs ODS hardcodees ci-dessous (DEFAULT_CALIB). Les sauvegardes
faites depuis le panel Config prennent effet au prochain lancement
de la GUI — pas de hot reload.

Cote C++ : include/ik_solver.h contient encore un SERVO_CALIB hardcode
separe qu'il faut resynchroniser a la main apres un changement (pas de
loader JSON cote firmware/moteur C++).
"""

from __future__ import annotations

import json
import os


LEG_NAMES = ["L1", "L2", "L3", "R1", "R2", "R3"]
JOINT_NAMES = ["coxa", "femur", "tibia"]

# Offsets mecaniques (degres) — doivent matcher include/ik_solver.h.
# Utilises par pwm_to_angle (inverse de angle_to_pwm du C++).
COXA_ATTACH = [-8.0, 0.0, 8.0, -8.0, 0.0, 8.0]  # L1, L2, L3, R1, R2, R3
FEMUR_ATTACH = 35.0
TIBIA_ATTACH = 68.0


# Valeurs par defaut depuis Servo_Calibration.ods :
#   cal_a = PWM a -45deg mech (colonne "Min" ODS)
#   cal_b = PWM a +45deg mech (colonne "Max" ODS)
# Ce dict sert aussi de filet de securite si le JSON est absent/corrompu.
DEFAULT_CALIB: dict = {
    "L1": {
        "coxa":  {"gpio": 15, "cal_a": 1940, "cal_b": 1020},
        "femur": {"gpio": 16, "cal_a": 2000, "cal_b": 1020},
        "tibia": {"gpio": 17, "cal_a": 1980, "cal_b": 1000},
    },
    "L2": {
        "coxa":  {"gpio":  9, "cal_a": 1940, "cal_b": 1060},
        "femur": {"gpio": 10, "cal_a": 2050, "cal_b": 1050},
        "tibia": {"gpio": 11, "cal_a": 1970, "cal_b": 1010},
    },
    "L3": {
        "coxa":  {"gpio":  3, "cal_a": 1960, "cal_b": 1060},
        "femur": {"gpio":  4, "cal_a": 2000, "cal_b": 1010},
        "tibia": {"gpio":  5, "cal_a": 1980, "cal_b": 1010},
    },
    "R1": {
        "coxa":  {"gpio": 12, "cal_a": 1910, "cal_b":  996},
        "femur": {"gpio": 13, "cal_a": 1960, "cal_b":  980},
        "tibia": {"gpio": 14, "cal_a": 1970, "cal_b": 1030},
    },
    "R2": {
        "coxa":  {"gpio":  6, "cal_a": 1980, "cal_b": 1110},
        "femur": {"gpio":  7, "cal_a": 1940, "cal_b": 1000},
        "tibia": {"gpio":  8, "cal_a": 1960, "cal_b":  990},
    },
    "R3": {
        "coxa":  {"gpio":  0, "cal_a": 1940, "cal_b": 1040},
        "femur": {"gpio":  1, "cal_a": 1960, "cal_b": 1020},
        "tibia": {"gpio":  2, "cal_a": 1960, "cal_b": 1000},
    },
}


_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(_PROJECT_ROOT, "servo_calibration.json")


def _deep_copy(calib: dict) -> dict:
    return {leg: {j: dict(calib[leg][j]) for j in JOINT_NAMES} for leg in LEG_NAMES}


def load_calibration(path: str = CONFIG_FILE) -> dict:
    """Charge la calibration depuis un JSON, avec fallback sur DEFAULT_CALIB.

    Merge cle-par-cle : les entrees manquantes du JSON gardent leur
    defaut, ce qui protege contre un fichier partiel/corrompu.
    """
    calib = _deep_copy(DEFAULT_CALIB)
    try:
        with open(path) as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return calib

    if not isinstance(data, dict):
        return calib

    for leg in LEG_NAMES:
        if leg not in data or not isinstance(data[leg], dict):
            continue
        for joint in JOINT_NAMES:
            src = data[leg].get(joint)
            if not isinstance(src, dict):
                continue
            dst = calib[leg][joint]
            for key in ("gpio", "cal_a", "cal_b"):
                if key in src:
                    try:
                        dst[key] = int(src[key])
                    except (TypeError, ValueError):
                        pass
    return calib


# Calibration active (JSON si present, sinon defaut). Les widgets importent
# directement SERVO_DATA / SERVO_GPIO / SERVO_CALIB — les 3 vues derivees
# de CALIB ci-dessous.
CALIB: dict = load_calibration()


def _derive_servo_data(calib: dict) -> dict:
    """Format attendu par servo_test_widget : dict[leg][joint]{gpio,min,max,mid}."""
    out = {}
    for leg in LEG_NAMES:
        out[leg] = {}
        for joint in JOINT_NAMES:
            d = calib[leg][joint]
            lo = min(d["cal_a"], d["cal_b"])
            hi = max(d["cal_a"], d["cal_b"])
            out[leg][joint] = {
                "gpio": d["gpio"],
                "min": lo,
                "max": hi,
                "mid": (lo + hi) // 2,
            }
    return out


def _derive_gpio_matrix(calib: dict) -> list:
    """[(coxa_gpio, femur_gpio, tibia_gpio), ...] indexe par leg (0..5)."""
    return [
        tuple(calib[leg][j]["gpio"] for j in JOINT_NAMES)
        for leg in LEG_NAMES
    ]


def _derive_calib_pairs(calib: dict) -> list:
    """[[(cal_a, cal_b)*3]*6] indexe par leg puis joint (format vues 3D)."""
    return [
        [(calib[leg][j]["cal_a"], calib[leg][j]["cal_b"]) for j in JOINT_NAMES]
        for leg in LEG_NAMES
    ]


SERVO_DATA: dict = _derive_servo_data(CALIB)
SERVO_GPIO: list = _derive_gpio_matrix(CALIB)
SERVO_CALIB: list = _derive_calib_pairs(CALIB)


def pwm_to_angle(pwm_us: float, leg: int, joint: int) -> float:
    """Convertit un PWM servo (us) en angle software (degres).

    Inverse de angle_to_pwm() cote C++ (ik_solver.cpp). Utilise par les
    vues 3D pour reconstruire la geometrie des pattes a partir des
    impulsions reellement envoyees aux servos.
    """
    cal_a, cal_b = SERVO_CALIB[leg][joint]
    right = leg > 2
    mid = (cal_a + cal_b) // 2
    scale = (cal_b - cal_a) / 90.0
    if abs(scale) < 1e-9:
        return 0.0
    raw = (pwm_us - mid) / scale
    if right:
        raw = -raw
    if joint == 0:
        return -raw + COXA_ATTACH[leg]
    elif joint == 1:
        return raw + FEMUR_ATTACH
    else:
        return -raw + TIBIA_ATTACH
