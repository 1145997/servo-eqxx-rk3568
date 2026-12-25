"""本机 Servo 2040 手动校准界面。"""

import argparse
import copy
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import cycle
import json
import math
import mimetypes
from pathlib import Path
import signal
from threading import Event, RLock, Thread
import time
from uuid import uuid4

import serial
from serial.tools.list_ports import comports

from servo2040_check import (
    CHANNEL_COUNT, RELAY, SELF_TEST_MODE,
    get_values, set_pulse_and_read_back, set_value, set_values,
)
from servo2040_logic import LogicError, ServoLogic
from servo2040_program import ProgramControl
from servo2040_projects import PROJECT_API, REQUEST_LIMIT, ProjectError, ProjectLibrary
from servo2040_vision import Camera, CameraConfigurationError
import servo2040_chica as chica


ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "tools" / "servo_web"
CONFIG = ROOT / "hexapod-jetson" / "servo_calibration.json"
DRAFT = ROOT / "build" / "servo-calibration-draft.json"
BODY_LIBRARY = ROOT / "tools" / "servo2040_body_tests.json"
BODY_FRAME_SECONDS = 0.04
WALK_FRAME_SECONDS = 0.02
WALK_PWM_STEP_US = 60
POSE_PWM_STEP_US = 20
DRIVE_TIMEOUT_SECONDS = 0.9
MIN_DRIVE_SPEED, MAX_DRIVE_SPEED = 0.5, 1.5
MIN_RACE_FACTOR, MAX_RACE_FACTOR = 0.5, 3.0
DEFAULT_RACE_FACTOR = object()
MIN_US, MAX_US = 500, 2500
POINTS = ("cal_a", "cal_b")
JOINT_TYPES = ("coxa", "femur", "tibia")


class RequestError(Exception):
    pass


@dataclass
class DriveRun:
    token: str
    deadline: float
    cadence: float
    lease_seconds: float = DRIVE_TIMEOUT_SECONDS
    axes: tuple = (0.0, 0.0, 0.0)
    stopping: str = ""
    last_sample: int = -1
    cancelled: Event = field(default_factory=Event)


@dataclass(frozen=True)
class DriveProfile:
    label: str
    description: str
    cadence: float
    home: list
    cycles: list


def valid_frames(frames, scale):
    return bool(frames) and all(
        len(frame) == CHANNEL_COUNT and all(type(value) is int and abs(value) < scale for value in frame)
        for frame in frames
    )


def calibrated_frame(frame, channels, scale):
    pulses = [0] * CHANNEL_COUNT
    for (index, a, b), value in zip(channels, frame):
        pulses[index] = (a + b) // 2 + int(value * (b - a) / (2 * scale))
    return pulses


def drive_frame(cycles, home, axes, phase):
    x, y, turn = axes
    if turn:
        first = second = cycles[8 if turn > 0 else 9]
        blend = 0
        amplitude = abs(turn)
    else:
        direction = (math.atan2(y, x) / math.tau * 8) % 8
        index = int(direction) % 8
        first, second = cycles[index], cycles[(index + 1) % 8]
        blend = direction - int(direction)
        amplitude = min(1.0, math.hypot(x, y))
    position = phase * len(first)
    index = int(position) % len(first)
    following = (index + 1) % len(first)
    fraction = position - int(position)
    result = []
    for neutral, a, b, c, d in zip(home, first[index], first[following], second[index], second[following]):
        low = a + (b - a) * fraction
        high = c + (d - c) * fraction
        result.append(neutral + (low + (high - low) * blend - neutral) * amplitude)
    return result


def ramp_frames(current, goal, max_step=POSE_PWM_STEP_US):
    deltas = [end - start for start, end in zip(current, goal)]
    steps = max(1, (max(map(abs, deltas)) + max_step - 1) // max_step)
    for step in range(1, steps + 1):
        yield [start + round(delta * step / steps) for start, delta in zip(current, deltas)]


def wait_for_frame(cancelled, deadline, period):
    # Pace against the prior deadline so Windows timer rounding and serial
    # write time do not accumulate once per frame.
    now = time.monotonic()
    deadline = max(deadline + period, now)
    cancelled.wait(deadline - now)
    return deadline


class Calibrator:
    def __init__(self, config, draft):
        self.config = config
        self.draft = draft
        self.samples = json.loads(draft.read_text(encoding="utf-8")) if draft.exists() else {}
        self.joints = {
            f"{leg}{ring}": {"leg": leg, "joint": joint, "ring": ring, "channel": values[joint]["gpio"] + 1}
            for leg, values in config.items()
            for ring, joint in enumerate(JOINT_TYPES, 1)
        }
        self.lock = RLock()
        self.port = None
        self.enabled = False
        self.self_test = False
        self.supports_self_test = False
        self.pulses = []
        self.notice = ""
        self.body_run = None
        self.body_status = ""
        self.drive_run = None
        self.drive_status = ""
        self.body_library = self.load_body_library()
        try:
            self.chica_library = chica.load_library()
        except (OSError, AttributeError) as error:
            print(f"Chica runtime: {error}", flush=True)
            self.chica_library = None

    def load_body_library(self):
        try:
            library = json.loads(BODY_LIBRARY.read_text(encoding="utf-8"))
            labels, scale, tests = library["joints"], library["scale"], library["tests"]
            indices = [self.index(label) for label in labels]
            if sorted(indices) != list(range(CHANNEL_COUNT)) or type(scale) is not int or scale <= 0:
                raise ValueError
            motions = {}
            for test in tests:
                info = {key: test[key] for key in ("id", "group", "label", "description")}
                locomotion = test.get("locomotion", False)
                frames = test["frames"]
                if (
                    any(not isinstance(value, str) or not value for value in info.values())
                    or info["id"] in motions
                    or type(locomotion) is not bool
                    or not valid_frames(frames, scale) or frames[0] != frames[-1]
                ):
                    raise ValueError
                motions[info["id"]] = ({**info, "locomotion": locomotion}, frames)
        except (OSError, KeyError, TypeError, ValueError, RequestError):
            return [], [], 1, {}, {}

        profiles = {}
        try:
            for drive in library["drive"]:
                mode, label, description, cadence = (drive[name] for name in ("id", "label", "description", "cadence"))
                home, translation = drive["home"], drive["translation"]
                cycles = [*translation, drive["left"], drive["right"]]
                if (
                    not all(isinstance(value, str) and value for value in (mode, label, description))
                    or mode in profiles
                    or type(cadence) not in (int, float) or not 0.25 <= cadence <= 2.0
                    or len(home) != 1 or not valid_frames(home, scale)
                    or len(translation) != 8 or len(cycles[0]) < 2
                    or not all(len(cycle) == len(cycles[0]) and valid_frames(cycle, scale) for cycle in cycles)
                ):
                    raise ValueError
                profiles[mode] = DriveProfile(label, description, cadence, home[0], cycles)
        except (KeyError, TypeError, ValueError):
            profiles = {}
        return labels, indices, scale, motions, profiles

    def available_ports(self):
        return [p.device for p in comports() if (p.vid, p.pid) == (0x2E8A, 0x000A)]

    def state(self):
        ports = self.available_ports()
        drive_profiles = self.body_library[4]
        if self.port and self.port.port not in ports:
            self.cancel_body_test("全身测试因 USB 断开而中止。")
            self.cancel_drive("USB 已断开，遥控已中止。")
            self.notice = "USB 连接已断开，PWM 状态未知。重新接入后请重新连接。"
            self.port.close()
            self.port = None
            self.enabled = False
            self.self_test = False
            self.supports_self_test = False
            self.pulses = []
        return {
            "ports": ports,
            "port": self.port.port if self.port else None,
            "enabled": self.enabled,
            "self_test": self.self_test,
            "supports_self_test": self.supports_self_test,
            "body_running": self.body_run is not None,
            "body_status": self.body_status,
            "body_tests": [info for info, _ in self.body_library[3].values()],
            "drive_ready": bool(drive_profiles),
            "chica_ready": self.chica_library is not None,
            "chica_modes": [{"id": key, "label": label, "description": f"实时步态 · 速度因子 {speed:g}"}
                            for key, (_, label, speed) in chica.Modes.items()],
            "chica_gaits": [{"id": key, "label": label} for key, (_, label) in chica.Gait.items()],
            "chica_actions": [{"id": key, "label": label} for key, (_, label) in chica.Actions.items()],
            "drive_modes": [
                {"id": mode, "label": profile.label, "description": profile.description}
                for mode, profile in drive_profiles.items()
            ],
            "drive_running": self.drive_run is not None,
            "drive_status": self.drive_status,
            "forward_running": self.body_run is not None,
            "forward_status": self.body_status,
            "joints": self.joints,
            "pulses": self.pulses,
            "samples": self.samples,
            "limits": [MIN_US, MAX_US],
            "notice": self.notice,
        }

    def connect(self, device):
        if device not in self.available_ports():
            raise RequestError("请选择已识别的 Servo 2040 串口。")
        if self.port:
            self.disconnect()
        port = serial.Serial(device, 115200, timeout=0.7, write_timeout=0.7)
        try:
            # The stock calibration firmware treats the first byte as a keypress.
            time.sleep(2.6)
            if port.read_all():
                raise RequestError("板上固件在输出串口文本。请使用项目的 Chica 通信固件。")
            get_values(port, 0, CHANNEL_COUNT)
            set_value(port, RELAY, 0)
            self.pulses = get_values(port, 0, CHANNEL_COUNT)
            try:
                self.supports_self_test = get_values(port, SELF_TEST_MODE, 1) == [0]
            except RuntimeError:
                # Older Chica firmware does not expose the self-test register.
                self.supports_self_test = False
        except BaseException:
            port.close()
            raise
        self.port = port
        self.notice = ""
        self.drive_status = ""

    def disconnect(self):
        self.cancel_body_test("全身测试已中止。")
        self.cancel_drive("遥控已中止。")
        if self.port is None:
            return
        try:
            set_value(self.port, RELAY, 0)
        finally:
            self.port.close()
            self.port = None
            self.enabled = False
            self.self_test = False
            self.supports_self_test = False
            self.pulses = []

    def index(self, name):
        if not isinstance(name, str) or name not in self.joints:
            raise RequestError("请选择一个关节。")
        return self.joints[name]["channel"] - 1

    def power(self, enabled):
        if self.port is None:
            raise RequestError("请先连接 Servo 2040。")
        if type(enabled) is not bool:
            raise RequestError("PWM 状态无效。")
        if enabled and self.self_test:
            raise RequestError("请先退出舵机自检。")
        if not enabled:
            self.cancel_body_test("全身测试已中止。")
            self.cancel_drive("遥控已中止。")
        set_value(self.port, RELAY, int(enabled))
        self.pulses = get_values(self.port, 0, CHANNEL_COUNT)
        self.enabled = enabled
        self.self_test = False

    def set_self_test(self, enabled):
        if self.port is None:
            raise RequestError("请先连接 Servo 2040。")
        if not self.supports_self_test:
            raise RequestError("当前固件没有自检模式。")
        if type(enabled) is not bool:
            raise RequestError("自检模式状态无效。")
        if self.self_test == enabled:
            return
        set_value(self.port, SELF_TEST_MODE, int(enabled))
        if get_values(self.port, SELF_TEST_MODE, 1) != [int(enabled)]:
            raise RuntimeError("自检模式回读不一致。")
        self.pulses = get_values(self.port, 0, CHANNEL_COUNT)
        self.self_test = enabled
        self.enabled = False

    def read_joint(self, index):
        if self.port is None or not self.enabled:
            raise RequestError("请先连接并启用 PWM。")
        current, = get_values(self.port, index, 1)
        self.pulses[index] = current
        return current

    def move(self, payload, *, cancelled=None):
        index = self.index(payload.get("joint"))
        current = self.read_joint(index)
        if "delta" in payload:
            delta = payload["delta"]
            if type(delta) is not int or delta not in (-20, -5, 5, 20):
                raise RequestError("请选择 5 µs 或 20 µs 的微调步长。")
            pulse = min(MAX_US, max(MIN_US, current + delta))
        else:
            pulse = payload.get("pulse")
            if type(pulse) is not int or not MIN_US <= pulse <= MAX_US:
                raise RequestError(f"脉宽须为 {MIN_US}–{MAX_US} µs 的整数。")
        if not MIN_US <= current <= MAX_US:
            raise RequestError(f"当前回读 {current} µs 超出这批舵机的校准范围。")
        step = 20 if pulse > current else -20
        for waypoint in range(current + step, pulse, step):
            if cancelled and cancelled():
                raise RequestError("舵机动作已中断。")
            set_value(self.port, index, waypoint)
            self.pulses[index] = waypoint
            time.sleep(0.03)
        if cancelled and cancelled():
            raise RequestError("舵机动作已中断。")
        set_pulse_and_read_back(self.port, index + 1, pulse, show=False)
        self.pulses[index] = pulse

    def calibration_endpoints(self, labels):
        endpoints = {}
        missing = []
        for label in labels:
            sample = self.samples.get(label, {})
            a, b = (sample.get(key) for key in POINTS)
            if not all(type(pulse) is int and MIN_US <= pulse <= MAX_US for pulse in (a, b)) or a == b:
                missing.append(label)
            else:
                endpoints[label] = a, b
        if missing:
            raise RequestError(f"请先完成 {'、'.join(missing)} 的两点校准。")
        return endpoints

    def move_leg(self, leg, angle):
        if not isinstance(leg, str) or leg not in self.config:
            raise RequestError("请选择一条腿。")
        if type(angle) is not int or angle not in (45, -45, 0):
            raise RequestError("联动角度须为 +45°、−45° 或 0°。")
        self.move_group((f"{leg}{ring}" for ring in range(1, len(JOINT_TYPES) + 1)), angle, leg)

    def move_ring(self, ring, angle):
        if type(ring) is not int or not 1 <= ring <= len(JOINT_TYPES):
            raise RequestError("请选择第一、第二或第三圈。")
        if type(angle) is not int or not -45 <= angle <= 45:
            raise RequestError("联动角度须为 −45° 到 +45° 的整数。")
        self.move_group((f"{leg}{ring}" for leg in self.config), angle, f"第 {ring} 圈")

    def move_group(self, labels, angle, name, *, cancelled=None):
        if self.port is None or not self.enabled or self.self_test:
            raise RequestError("请先连接并启用手动 PWM。")
        targets = {}
        for label, (a, b) in self.calibration_endpoints(labels).items():
            center = (a + b) // 2
            endpoint = a if angle < 0 else b
            targets[self.index(label)] = round(center + (endpoint - center) * abs(angle) / 45)
        first, last = min(targets), max(targets)
        count = last - first + 1
        current = get_values(self.port, first, count)
        if any(not MIN_US <= current[index - first] <= MAX_US for index in targets):
            raise RequestError(f"{name}有一路脉宽超出范围，请先检查当前设置。")
        goal = [targets.get(first + offset, pulse) for offset, pulse in enumerate(current)]
        for frame in ramp_frames(current, goal):
            if cancelled and cancelled():
                raise RequestError("舵机动作已中断。")
            set_values(self.port, first, frame)
            self.pulses[first:first + count] = frame
            if frame != goal:
                time.sleep(0.03)
        actual = get_values(self.port, first, count)
        if actual != goal:
            raise RuntimeError(f"{name}脉宽回读不一致：设定 {goal}，回读 {actual}")
        self.pulses[first:first + count] = actual

    def start_body_test(self, selection, *, repeat=False):
        labels, indices, scale, motions, _ = self.body_library
        if not motions:
            raise RequestError("无法读取全身测试动作库。")
        if not isinstance(selection, str) or selection not in motions:
            raise RequestError("请选择一个全身测试动作。")
        if self.port is None or not self.enabled or self.self_test:
            raise RequestError("请先连接并启用手动 PWM。")
        endpoints = self.calibration_endpoints(self.joints)
        info, frames = motions[selection]
        if repeat and (info["locomotion"] or len(frames) < 2):
            raise RequestError("待机循环需使用原地动作组。")
        channels = [(index, *endpoints[label]) for label, index in zip(labels, indices)]
        targets = [calibrated_frame(frame, channels, scale) for frame in frames]
        current = get_values(self.port, 0, CHANNEL_COUNT)
        if any(not MIN_US <= pulse <= MAX_US for pulse in current):
            raise RequestError("当前有舵机脉宽超出范围，请先检查设置。")

        run = Event()
        self.body_run = run
        self.body_status = "正在进入标准站姿…"
        Thread(target=self.run_body_test, args=(run, info, current, targets, repeat), daemon=True).start()

    def cancel_body_test(self, status):
        if self.body_run is not None:
            self.body_run.set()
            self.body_run = None
            self.body_status = status

    def run_body_test(self, run, info, current, targets, repeat=False):
        label = info["label"]
        walking = info["locomotion"]
        playback_period = WALK_FRAME_SECONDS if walking else BODY_FRAME_SECONDS
        playback_step = WALK_PWM_STEP_US if walking else POSE_PWM_STEP_US
        playback = []
        for start, goal in zip(targets, targets[1:]):
            playback.extend(ramp_frames(start, goal, playback_step))
        stages = [("正在进入标准站姿…", ramp_frames(current, targets[0]), targets[0], BODY_FRAME_SECONDS)]
        if repeat:
            # The playback ends at the first pose. Its next frame already leaves that pose.
            stages.append((f"正在循环 {label}…", cycle(playback), targets[-1], playback_period))
        elif playback:
            stages.append((f"正在测试 {label}…", playback, targets[-1], playback_period))
        try:
            for status, frames, goal, period in stages:
                deadline = time.monotonic()
                for frame in frames:
                    with self.lock:
                        if run.is_set():
                            return
                        self.body_status = status
                        set_values(self.port, 0, frame)
                        if repeat:
                            self.pulses = frame.copy()
                    deadline = wait_for_frame(run, deadline, period)
                with self.lock:
                    if run.is_set():
                        return
                    self.pulses = get_values(self.port, 0, CHANNEL_COUNT)
                    if self.pulses != goal:
                        raise RuntimeError("全身测试脉宽回读不一致。")
            with self.lock:
                if not run.is_set():
                    self.body_run = None
                    self.body_status = f"{label}完成，当前保持标准站姿。18 路 PWM 回读通过。"
        except (OSError, RuntimeError) as error:
            with self.lock:
                if not run.is_set():
                    self.handle_serial_error(error)
                    self.body_status = f"{label}测试失败。"

    def drive_profile(self, mode="standard", speed=1.0, race_factor=DEFAULT_RACE_FACTOR):
        profiles = self.body_library[4]
        if not profiles:
            raise RequestError("无法读取遥控步态。")
        if not isinstance(mode, str) or mode not in profiles:
            raise RequestError("请选择有效的行进模式。")
        if type(speed) not in (int, float) or not MIN_DRIVE_SPEED <= speed <= MAX_DRIVE_SPEED:
            raise RequestError("速度倍率须为 0.5–1.5。")
        profile = profiles[mode]
        cadence = profile.cadence * speed
        if race_factor is not DEFAULT_RACE_FACTOR:
            if mode != "race":
                raise RequestError("Race 系数只适用于竞速模式。")
            if type(race_factor) not in (int, float) or not MIN_RACE_FACTOR <= race_factor <= MAX_RACE_FACTOR:
                raise RequestError("Race 系数须为 0.5–3.0。")
            cadence = race_factor
        return profile, cadence

    def drive_options(self, payload):
        if not isinstance(payload, dict):
            raise RequestError("请检查虚拟摇杆的行进设置。")
        options = {"mode": payload.get("mode", "standard"), "speed": payload.get("speed", 1.0)}
        if "race_factor" in payload:
            options["race_factor"] = payload["race_factor"]
        engine = payload.get("engine", "legacy")
        if engine == "chica":
            options.update(engine=engine, gait=payload.get("gait", "auto"),
                           style=payload.get("style", -1), crab=payload.get("crab", False))
            self.chica_cadence(**options)
            return options
        if engine != "legacy":
            raise RequestError("请选择有效的动作引擎。")
        self.drive_profile(**options)
        return options

    def chica_cadence(self, mode, speed, engine, gait, style, crab, race_factor=DEFAULT_RACE_FACTOR):
        if not self.chica_library:
            raise RequestError("Chica 实时引擎未安装。")
        if not isinstance(mode, str) or mode not in chica.Modes:
            raise RequestError("请选择有效的 Chica 行进模式。")
        if not isinstance(gait, str) or gait not in chica.Gait or type(style) is not int or not -1 <= style <= 7:
            raise RequestError("请选择有效的步态或步态风格。")
        if type(crab) is not bool:
            raise RequestError("横行模式设置无效。")
        if type(speed) not in (int, float) or not MIN_DRIVE_SPEED <= speed <= MAX_DRIVE_SPEED:
            raise RequestError("速度倍率须为 0.5–1.5。")
        if race_factor is DEFAULT_RACE_FACTOR:
            return chica.Modes[mode][2] * speed
        if mode != "race" or type(race_factor) not in (int, float) or not MIN_RACE_FACTOR <= race_factor <= MAX_RACE_FACTOR:
            raise RequestError("Race 系数须为 0.5–3.0，且只用于竞速模式。")
        return race_factor

    def start_drive(self, mode="standard", speed=1.0, race_factor=DEFAULT_RACE_FACTOR,
                    *, lease_seconds=DRIVE_TIMEOUT_SECONDS, engine="legacy", gait="auto", style=-1, crab=False):
        if engine == "chica":
            options = {"mode": mode, "speed": speed, "engine": engine, "gait": gait, "style": style,
                       "crab": crab, "race_factor": race_factor}
            return self.start_chica(options, lease_seconds)
        profile, cadence = self.drive_profile(mode, speed, race_factor)
        labels, indices, scale, _, _ = self.body_library
        if self.port is None or not self.enabled or self.self_test:
            raise RequestError("请先连接并启用手动 PWM。")
        endpoints = self.calibration_endpoints(self.joints)
        channels = [(index, *endpoints[label]) for label, index in zip(labels, indices)]
        current = get_values(self.port, 0, CHANNEL_COUNT)
        if any(not MIN_US <= pulse <= MAX_US for pulse in current):
            raise RequestError("当前有舵机脉宽超出范围，请先检查设置。")

        run = DriveRun(uuid4().hex, time.monotonic() + lease_seconds, cadence, lease_seconds)
        self.drive_run = run
        self.drive_status = f"等待摇杆输入（{profile.label}）。"
        Thread(target=self.run_drive, args=(run, current, channels, scale, profile), daemon=True).start()
        return run.token

    def start_chica_action(self, payload):
        action, pose = payload.get("action"), payload.get("pose", {})
        if not isinstance(action, str) or action not in chica.Actions or not isinstance(pose, dict):
            raise RequestError("请选择有效的 Chica 动作。")
        for axis, limit in chica.PoseAxes.items():
            value = pose.get(axis, 0)
            if type(value) not in (int, float) or not -limit <= value <= limit:
                raise RequestError(f"机身姿态的 {axis} 超出 ±{limit:g}。")
        options = self.drive_options({**payload, "engine": "chica"})
        self.start_chica(options, 12, action, pose)

    def start_chica(self, options, lease_seconds, action=None, pose=None):
        cadence = self.chica_cadence(**options)
        if self.port is None or not self.enabled or self.self_test:
            raise RequestError("请先连接并启用手动 PWM。")
        if self.drive_run or self.body_run:
            raise RequestError("请先等待当前动作结束。")
        endpoints = self.calibration_endpoints(self.joints)
        labels = [f"{leg}{joint}" for leg in ("L1", "L2", "L3", "R1", "R2", "R3") for joint in (1, 2, 3)]
        channels = [(self.joints[label]["channel"] - 1, *endpoints[label]) for label in labels]
        current = get_values(self.port, 0, CHANNEL_COUNT)
        if any(not MIN_US <= pulse <= MAX_US for pulse in current):
            raise RequestError("当前有舵机脉宽超出范围，请先检查设置。")
        try:
            motion = chica.ChicaMotion(self.chica_library, options, cadence, action, pose)
        except RuntimeError as error:
            raise RequestError(str(error)) from error
        run = DriveRun(uuid4().hex, time.monotonic() + lease_seconds, cadence, lease_seconds)
        self.drive_run = run
        label = chica.Actions[action][1] if action else chica.Modes[options["mode"]][1]
        self.drive_status = f"Chica · {label}"
        Thread(target=self.run_chica, args=(run, current, channels, motion, label, action), daemon=True).start()
        return run.token

    def run_chica(self, run, current, channels, motion, label, action):
        started = False
        deadline = time.monotonic()
        try:
            while not run.cancelled.is_set():
                with self.lock:
                    if run.cancelled.is_set():
                        return
                    if not run.stopping and time.monotonic() >= run.deadline:
                        if action:
                            self.cancel_drive(f"Chica · {label}超时。")
                            return
                        run.stopping = "控制超时。"
                    axes = (0.0, 0.0, 0.0) if run.stopping else run.axes
                    started = started or bool(action) or any(axes)
                    if started:
                        try:
                            frame, moving = motion.step(WALK_FRAME_SECONDS, axes)
                        except RuntimeError as error:
                            self.cancel_drive(str(error))
                            return
                        goal = calibrated_frame(frame, channels, chica.SCALE)
                        if current != goal:
                            current = next(ramp_frames(current, goal, POSE_PWM_STEP_US if action or run.stopping else WALK_PWM_STEP_US))
                            set_values(self.port, 0, current)
                            self.pulses = current
                        if not moving and current == goal and (run.stopping or action):
                            self.cancel_drive(f"Chica · {label}已结束。")
                            return
                    elif run.stopping:
                        self.cancel_drive("Chica 遥控已结束。")
                        return
                deadline = wait_for_frame(run.cancelled, deadline, WALK_FRAME_SECONDS)
        except (OSError, RuntimeError) as error:
            with self.lock:
                if not run.cancelled.is_set():
                    self.handle_serial_error(error)
                    self.drive_status = "Chica 因串口异常已中止。"
        finally:
            motion.close()

    def update_drive(self, payload, *, valid_until=None, require_active=True):
        run = self.drive_run
        stopping = payload.get("stop") is True
        if run is None or payload.get("token") != run.token or run.stopping:
            if stopping or not require_active:
                return False
            if run and payload.get("token") == run.token and "超时" in run.stopping:
                raise RequestError("遥控信号已超时，请重新按住摇杆。")
            raise RequestError("本次遥控已结束，请重新按住摇杆。")
        if stopping:
            run.stopping = "已松开摇杆。"
            return True
        now = time.monotonic()
        if now >= run.deadline:
            run.stopping = "遥控信号超时。"
            if not require_active:
                return False
            raise RequestError("遥控信号已超时，请重新按住摇杆。")

        sample = payload.get("sample")
        if sample is not None:
            if type(sample) is not int or sample < 0:
                raise RequestError("摇杆采样序号无效。")
            if sample <= run.last_sample:
                return True

        axes = tuple(payload.get(name) for name in ("x", "y", "turn"))
        if any(type(value) not in (int, float) or not -1 <= value <= 1 for value in axes):
            raise RequestError("摇杆输入超出范围。")
        x, y, turn = axes
        if turn and (x or y):
            raise RequestError("请选择平移或原地转向。")
        magnitude = abs(turn) if turn else math.hypot(x, y)
        gain = (min(1.0, magnitude) - 0.12) / (0.88 * magnitude) if magnitude > 0.12 else 0
        if sample is not None:
            run.last_sample = sample
        run.axes = (x * gain, y * gain, turn * gain)
        run.deadline = now + run.lease_seconds
        if valid_until is not None:
            run.deadline = min(run.deadline, valid_until)
        return True

    def cancel_drive(self, status):
        if self.drive_run is not None:
            self.drive_run.cancelled.set()
            self.drive_run = None
            self.drive_status = status

    def run_drive(self, run, current, channels, scale, profile):
        home = profile.home
        standing = calibrated_frame(home, channels, scale)
        phase = 0.0
        axes = (0.0, 0.0, 0.0)
        started = False
        approaching = True
        deadline = time.monotonic()
        try:
            while not run.cancelled.is_set():
                max_step = POSE_PWM_STEP_US
                phase_step = 0.0
                with self.lock:
                    if run.cancelled.is_set():
                        return
                    if not run.stopping and time.monotonic() >= run.deadline:
                        run.stopping = "遥控信号超时。"
                    goal = current
                    if run.stopping or not any(run.axes):
                        axes, phase, approaching = (0.0, 0.0, 0.0), 0.0, True
                        if started:
                            goal = standing
                        self.drive_status = "正在落脚回到站姿…" if goal != current else "等待摇杆输入。"
                    else:
                        started = True
                        approaching = approaching and current != standing
                        if approaching:
                            goal = standing
                            self.drive_status = f"正在进入站姿（{profile.label}）…"
                        else:
                            axes = tuple(old + 0.3 * (new - old) for old, new in zip(axes, run.axes))
                            goal = calibrated_frame(drive_frame(profile.cycles, home, axes, phase), channels, scale)
                            speed = min(1.0, math.hypot(*axes))
                            cadence = (0.5 + 0.5 * speed) * run.cadence
                            phase_step = cadence * WALK_FRAME_SECONDS
                            max_step = WALK_PWM_STEP_US
                            self.drive_status = f"正在遥控（{profile.label}）。"

                    if current != goal:
                        current = next(ramp_frames(current, goal, max_step))
                        set_values(self.port, 0, current)
                        self.pulses = current
                    if current == goal:
                        phase = (phase + phase_step) % 1
                    if run.stopping and (not started or current == standing):
                        if started:
                            self.pulses = get_values(self.port, 0, CHANNEL_COUNT)
                            if self.pulses != standing:
                                raise RuntimeError("遥控停车站姿的脉宽回读不一致。")
                        suffix = f"已回到站姿（{profile.label}）。" if started else "遥控已结束。"
                        self.cancel_drive(run.stopping + suffix)
                        return
                deadline = wait_for_frame(run.cancelled, deadline, WALK_FRAME_SECONDS)
        except (OSError, RuntimeError) as error:
            with self.lock:
                if not run.cancelled.is_set():
                    self.handle_serial_error(error)
                    self.drive_status = "遥控因串口异常已中止。"

    def handle_serial_error(self, error):
        try:
            self.disconnect()
            self.notice = f"操作失败，已断开串口。{error}"
        except OSError:
            self.notice = f"串口通信异常，PWM 状态未知。{error}"

    def save_samples(self, samples):
        self.draft.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.draft.with_suffix(".tmp")
        temporary.write_text(json.dumps(samples, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.draft)
        self.samples = samples
        self.body_status = ""
        self.drive_status = ""

    def set_midpoint(self, name, pulse):
        self.index(name)
        a, b = self.calibration_endpoints([name])[name]
        if type(pulse) is not int:
            raise RequestError("中位脉宽须为整数。")

        midpoint = (a + b) // 2
        lower = midpoint + MIN_US - min(a, b)
        upper = midpoint + MAX_US - max(a, b)
        if not lower <= pulse <= upper:
            raise RequestError(f"本路中位可设为 {lower}–{upper} µs，确保两个端点都在范围内。")
        offset = pulse - midpoint
        if offset:
            row = {**self.samples[name], "cal_a": a + offset, "cal_b": b + offset}
            self.save_samples({**self.samples, name: row})

    def record(self, name, point):
        index = self.index(name)
        if point not in POINTS:
            raise RequestError("请选择 −45° 或 +45°。")
        pulse = self.read_joint(index)
        if not MIN_US <= pulse <= MAX_US:
            raise RequestError("脉宽超出校准范围。")
        row = dict(self.samples.get(name, {}))
        other = POINTS[1] if point == POINTS[0] else POINTS[0]
        if row.get(other) == pulse:
            raise RequestError("两个角度的脉宽相同，请继续微调后再记录。")
        row[point] = pulse
        self.save_samples({**self.samples, name: row})

    def clear(self, name):
        self.index(name)
        self.save_samples({label: row for label, row in self.samples.items() if label != name})

    def export(self):
        config = copy.deepcopy(self.config)
        for name, joint in self.joints.items():
            row = self.samples.get(name, {})
            if all(point in row for point in POINTS) and row["cal_a"] != row["cal_b"]:
                config[joint["leg"]][joint["joint"]].update(row)
        return config


class Handler(BaseHTTPRequestHandler):
    def send_data(self, status, body, content_type, download=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, status=200, download=None):
        body = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        self.send_data(status, body, "application/json; charset=utf-8", download)

    def authorized(self):
        address = self.connection.getsockname()[0]
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        names = {address, *self.server.allowed_hosts}
        if address == "127.0.0.1":
            names.add("localhost")
        return (host in {f"{name}:{self.server.server_port}" for name in names}
                and origin in (None, f"http://{host}")
                and self.headers.get("Sec-Fetch-Site") not in ("cross-site", "same-site"))

    def do_GET(self):
        if not self.authorized():
            self.send_json({"error": "请使用控制主机的 IP 地址和 WebUI 端口。"}, 403)
            return
        if self.path == PROJECT_API or self.path.startswith(PROJECT_API + "/"):
            self.project_get()
            return
        if self.path == "/api/program":
            self.send_json(self.server.program.status())
            return
        if self.path == "/api/vision":
            camera, logic = self.server.camera, self.server.logic
            self.send_json({"configured": camera is not None, "camera": camera.snapshot() if camera else None,
                            **logic.snapshot()})
            return
        if self.path == "/api/vision/stream":
            self.stream_camera()
            return
        if self.path in ("/api/state", "/api/export"):
            with self.server.calibrator.lock:
                export = self.path == "/api/export"
                data = self.server.calibrator.export() if export else self.server.calibrator.state()
            self.send_json(data, download="servo_calibration.json" if export else None)
            return
        static_files = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/app.js": ("app.js", "text/javascript; charset=utf-8"),
            "/joystick.js": ("joystick.js", "text/javascript; charset=utf-8"),
            "/vision.js": ("vision.js", "text/javascript; charset=utf-8"),
            "/program.js": ("program.js", "text/javascript; charset=utf-8"),
            "/program_blocks.js": ("program_blocks.js", "text/javascript; charset=utf-8"),
            "/program_worker.js": ("program_worker.js", "text/javascript; charset=utf-8"),
            "/program_sandbox.html": ("program_sandbox.html", "text/html; charset=utf-8"),
            "/style.css": ("style.css", "text/css; charset=utf-8"),
        }
        if self.path.startswith("/blockly/"):
            asset = (STATIC / self.path[1:]).resolve()
            vendor = STATIC / "blockly"
            if asset.is_relative_to(vendor) and asset.is_file():
                mime = mimetypes.guess_type(asset)[0] or "application/octet-stream"
                self.send_data(200, asset.read_bytes(), mime)
                return
        if self.path not in static_files:
            self.send_json({"error": "页面不存在。"}, 404)
            return
        filename, mime = static_files[self.path]
        self.send_data(200, (STATIC / filename).read_bytes(), mime)

    def project_get(self):
        try:
            if self.path == PROJECT_API:
                self.send_json({"projects": self.server.projects.list()})
                return
            project_id, _, item = self.path[len(PROJECT_API) + 1:].partition("/")
            if item and item != "code":
                raise ProjectError("工程资源不存在。", 404)
            record = self.server.projects.get(project_id)
            if item == "code":
                if record["code"] is None:
                    raise ProjectError("这个草稿还没有生成 JavaScript。", 404)
                self.send_data(200, record["code"].encode("utf-8"), "text/plain; charset=utf-8",
                               download=f"{project_id}.js")
            else:
                self.send_json(record)
        except ProjectError as error:
            self.send_json({"error": str(error)}, error.status)
        except (OSError, ValueError, KeyError, TypeError):
            self.send_json({"error": "板端工程无法读取。"}, 503)

    def project_post(self, payload):
        project_id = None if self.path == PROJECT_API else self.path[len(PROJECT_API) + 1:]
        try:
            result = self.server.projects.save(project_id, payload)
            self.send_json(result, 201 if project_id is None else 200)
        except ProjectError as error:
            self.send_json({"error": str(error)}, error.status)
        except (ValueError, RecursionError):
            self.send_json({"error": "工程内容不符合要求。"}, 400)
        except OSError:
            self.send_json({"error": "无法写入板端工程目录。"}, 503)

    def stream_camera(self):
        camera = self.server.camera
        if camera is None:
            self.send_json({"error": "未配置摄像头。"}, 404)
            return
        self.connection.settimeout(3)
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        sequence = -1
        deadline = time.monotonic() + 5
        try:
            while not camera.stop.is_set() and time.monotonic() < deadline:
                sequence, jpeg = camera.frame(sequence)
                if jpeg:
                    header = f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n"
                    self.wfile.write(header.encode("ascii") + jpeg + b"\r\n")
                    deadline = time.monotonic() + 5
        except (BrokenPipeError, ConnectionResetError, TimeoutError, ConnectionAbortedError):
            pass

    def vision_post(self, payload):
        logic = self.server.logic
        try:
            if self.path == "/api/vision/arm":
                self.send_json({"token": logic.arm(payload.get("drive"))})
                return
            elif self.path == "/api/vision/keepalive":
                logic.keepalive(payload.get("token"), payload.get("drive"))
            elif self.path == "/api/vision/disarm":
                logic.disarm("视觉动作已解除授权。")
            elif self.path == "/api/vision/follow":
                token = logic.start_manual_follow(payload.get("token"), payload.get("drive"))
                self.send_json({**logic.snapshot(), "token": token})
                return
            elif self.path == "/api/vision/follow-distance":
                logic.record_follow_distance()
            elif self.path == "/api/vision/follow-settings":
                logic.save_follow_settings(payload.get("settings"))
            elif self.path == "/api/vision/stop":
                with logic.lock:
                    logic.stop_motion()
            elif self.path in ("/api/vision/mode", "/api/vision/backend"):
                camera = self.server.camera
                if camera is None:
                    raise LogicError("摄像头未配置。")
                field = self.path.rsplit("/", 1)[-1]
                camera.configure(**{field: payload.get(field) or ""})
            else:
                self.send_json({"error": "未知操作。"}, 404)
                return
        except (LogicError, RequestError, CameraConfigurationError) as error:
            self.send_json({"error": str(error)}, 400)
            return
        except OSError:
            self.send_json({"error": "无法写入跟随设置。"}, 503)
            return
        self.send_json(logic.snapshot())

    def do_POST(self):
        if not self.authorized():
            self.send_json({"error": "只接受本 WebUI 页面发出的控制请求。"}, 403)
            return
        project_request = self.path == PROJECT_API or self.path.startswith(PROJECT_API + "/")
        try:
            length = int(self.headers.get("Content-Length", 0))
            limit = REQUEST_LIMIT if project_request else (24576 if self.path.startswith("/api/program/") else 4096)
            if project_request and length > limit:
                self.send_json({"error": "工程或代码太大，无法保存。"}, 413)
                return
            if not 0 < length <= limit or self.headers.get_content_type() != "application/json":
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError
            if self.path.startswith("/api/program/"):
                json.dumps(payload, allow_nan=False)
        except (ValueError, RecursionError):
            self.send_json({"error": "控制请求格式无效。"}, 400)
            return

        if project_request:
            self.project_post(payload)
            return

        program = self.server.program
        if self.path.startswith("/api/program/"):
            try:
                self.send_json(program.post(self.path.rsplit("/", 1)[1], payload))
            except program.api_errors as error:
                self.log_error("%s: %s", self.path, error)
                self.send_json({"error": str(error)}, 409)
            return

        emergency = self.path == "/api/disconnect" or (
            self.path == "/api/power" and payload.get("enabled") is False
        )
        if emergency:
            program.interrupt()
        with program.lock:
            if emergency:
                program.release()
                self.server.logic.disarm("串口断开或 PWM 已关闭。")
            if program.token:
                response = {"error": "Blockly 正在控制机器人，请先停止程序或切回手动。"}, 409
            elif self.path.startswith("/api/vision/"):
                self.vision_post(payload)
                return
            else:
                response = self.manual_post(payload, emergency)
        self.send_json(*response)

    def manual_post(self, payload, can_stop):
        board = self.server.calibrator
        with board.lock:
            response = None
            try:
                if board.body_run is not None and not can_stop:
                    raise RequestError("全身测试正在运行。")
                if board.drive_run is not None and not can_stop and self.path != "/api/drive":
                    raise RequestError("虚拟摇杆正在使用，请先松手。")
                if self.path == "/api/connect":
                    board.connect(payload.get("port"))
                elif self.path == "/api/disconnect":
                    board.disconnect()
                elif self.path == "/api/power":
                    board.power(payload.get("enabled"))
                elif self.path == "/api/self-test":
                    board.set_self_test(payload.get("enabled"))
                elif self.path == "/api/move":
                    board.move(payload)
                elif self.path == "/api/move-leg":
                    board.move_leg(payload.get("leg"), payload.get("angle"))
                elif self.path == "/api/move-ring":
                    board.move_ring(payload.get("ring"), payload.get("angle"))
                elif self.path == "/api/body-test":
                    board.start_body_test(payload.get("test"))
                elif self.path == "/api/forward-test":
                    board.start_body_test("forward")
                elif self.path == "/api/drive-start":
                    response = {"token": board.start_drive(**board.drive_options(payload))}
                elif self.path == "/api/chica-action":
                    board.start_chica_action(payload)
                elif self.path == "/api/drive":
                    board.update_drive(payload)
                    response = {"ok": True}
                elif self.path == "/api/record":
                    board.record(payload.get("joint"), payload.get("point"))
                elif self.path == "/api/midpoint":
                    board.set_midpoint(payload.get("joint"), payload.get("pulse"))
                elif self.path == "/api/clear":
                    board.clear(payload.get("joint"))
                else:
                    raise RequestError("未知操作。")
            except RequestError as error:
                if self.path in ("/api/drive", "/api/drive-start"):
                    self.log_error("%s: %s", self.path, error)
                return {"error": str(error), "state": board.state()}, 400
            except (OSError, RuntimeError) as error:
                board.handle_serial_error(error)
                return {"error": board.notice, "state": board.state()}, 503
            return (board.state() if response is None else response), 200

    def log_message(self, format, *args):
        if len(args) < 2 or str(args[1]) not in ("200", "404"):
            super().log_message(format, *args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765, help="本机网页端口，默认 8765")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，局域网使用 0.0.0.0")
    parser.add_argument("--allow-host", action="append", default=[], help="允许额外的局域网主机名，可重复")
    parser.add_argument("--draft", type=Path, default=DRAFT, help="舵机校准草稿路径")
    parser.add_argument("--projects", type=Path, default=ROOT / "build" / "blockly-projects", help="板端 Blockly 工程目录")
    parser.add_argument("--follow-settings", type=Path, default=ROOT / "build" / "vision-rules-follow.json", help="手动视觉跟随设置")
    parser.add_argument("--camera", help="Windows DirectShow 索引或 Ubuntu V4L2 路径/索引")
    parser.add_argument("--camera-width", type=int, default=640)
    parser.add_argument("--camera-height", type=int, default=480)
    parser.add_argument("--camera-fps", type=int, default=30)
    parser.add_argument("--models", type=Path, default=ROOT / "models" / "vision")
    args = parser.parse_args()
    if min(args.camera_width, args.camera_height, args.camera_fps) <= 0:
        parser.error("摄像头宽、高、帧率须为正数")
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        server.allowed_hosts = args.allow_host
        server.projects = ProjectLibrary(args.projects, ROOT / "rk3568" / "examples")
        server.calibrator = Calibrator(config, args.draft)
        server.logic = ServoLogic(server.calibrator, args.follow_settings, RequestError)
        server.camera = None
        if args.camera is not None:
            server.camera = Camera(args.camera, args.camera_width, args.camera_height, args.camera_fps,
                                   args.models, server.logic.observe)
            server.camera.start()
        server.program = ProgramControl(server.calibrator, server.logic, server.camera, RequestError,
                                        CameraConfigurationError)
        print(f"Servo 2040 WebUI 监听 {args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.program.close()
            if server.camera:
                server.camera.close()
            server.logic.close()
            with server.calibrator.lock:
                server.calibrator.disconnect()


if __name__ == "__main__":
    main()
