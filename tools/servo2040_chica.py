"""Access the native Chica-compatible gait engine without opening a serial port."""

from ctypes import CDLL, POINTER, c_double, c_int, c_void_p
from pathlib import Path


Gait = {
    "auto": (0, "模式默认"), "tripod": (5, "三足"), "ripple": (6, "涟波"),
    "wave": (7, "波浪"), "amble": (8, "交替"), "ripple_ext": (9, "扩展涟波"),
    "sequential": (10, "顺序"),
}
Modes = {
    "standard": (0, "标准 · Standard", 1.0), "race": (1, "竞速 · Race", 2.0),
    "offroad": (2, "越野 · Offroad", 0.6), "custom": (3, "自定义 · Custom", 1.0),
    "quadruped": (4, "四足 · Quadruped", 0.8),
}
Actions = {
    "stand": (1, "站立"), "sit": (2, "坐下"), "bounce": (3, "弹动"),
    "jump": (4, "跳跃预演"), "pose": (5, "机身姿态"), "block": (6, "收腿 · Block"),
}
PoseAxes = {"x": 30.0, "y": 30.0, "roll": 18.0, "pitch": 18.0, "yaw": 22.0, "z": 20.0}
SCALE = 900
LIBRARY = Path(__file__).resolve().parent.parent / "build" / "libservo2040-chica.so"


def load_library():
    if not LIBRARY.is_file():
        return None
    native = CDLL(str(LIBRARY))
    native.chica_create.argtypes = [c_int, c_int, c_int, c_double, c_int, c_int, POINTER(c_double)]
    native.chica_create.restype = c_void_p
    native.chica_step.argtypes = [c_void_p, c_double, c_double, c_double, c_double, POINTER(c_int)]
    native.chica_step.restype = c_int
    native.chica_destroy.argtypes = [c_void_p]
    native.chica_destroy.restype = None
    return native


class ChicaMotion:
    def __init__(self, library, settings, cadence, action=None, pose=None):
        self.library = library
        self.output = (c_int * 18)()
        values = [float((pose or {}).get(axis, 0)) for axis in PoseAxes]
        for index, axis in enumerate(("roll", "pitch", "yaw"), start=2):
            values[index] /= PoseAxes[axis]
        self.handle = library.chica_create(
            Modes[settings["mode"]][0], Gait[settings["gait"]][0], settings["style"],
            cadence, settings["crab"], Actions[action][0] if action else 0, (c_double * 6)(*values),
        )
        if not self.handle:
            raise RuntimeError("无法初始化 Chica 实时步态。")

    def step(self, interval, axes):
        state = self.library.chica_step(self.handle, interval, *axes, self.output)
        if state < 0:
            raise RuntimeError("Chica 逆运动学未生成有效关节角。")
        return tuple(self.output), bool(state)

    def close(self):
        self.library.chica_destroy(self.handle)
