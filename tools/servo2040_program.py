"""Typed robot operations and the exclusive Blockly control lease."""

from collections import deque
from dataclasses import dataclass
from math import hypot
from pathlib import Path
import re
from threading import Event, RLock, Thread
import time
from uuid import uuid4

from servo2040_logic import LogicError

LEASE = 3.0
JOYSTICK_INPUT_TIMEOUT = 0.9
ZERO = {"x": 0, "y": 0, "turn": 0}
CHANNEL = re.compile(r"[\w./-]{1,64}")


@dataclass
class IdleBehavior:
    action: str
    follow_targets: bool
    mode: str | None = None
    visible_since: float | None = None


class ProgramControl:
    def __init__(self, board, vision, camera, request_error, camera_error):
        self.board, self.vision, self.camera = board, vision, camera
        self.request_error = request_error
        self.api_errors = (request_error, LogicError, camera_error)
        self.behavior_errors = self.api_errors + (OSError, RuntimeError)
        self.lock = RLock()
        self.lease_lock = RLock()
        self.token = None
        self.expiry = 0.0
        self.expired_token = None
        self.interruption = None
        self.drive = None
        self.action_drive = None
        self.behavior = None
        self.behavior_error = None
        self.follow_token = None
        self.joystick = ZERO.copy()
        self.joystick_at = 0.0
        self.last_sample = -1
        self.follow_keepalive_at = 0.0
        self.sequence = 0
        self.events = deque(maxlen=128)
        self.vision_cursor = 0
        self.last_status = {}
        self.started = time.monotonic()
        self.closed = Event()
        self.worker = Thread(target=self.watch, name="program-lease", daemon=True)
        self.sensors = {
            "host.uptime": lambda: time.monotonic() - self.started,
            "board.connected": lambda: bool(board.port),
            "board.pwm": lambda: board.enabled,
        }
        thermal = Path("/sys/class/thermal/thermal_zone0/temp")
        if thermal.is_file():
            self.sensors["host.temperature"] = lambda: int(thermal.read_text()) / 1000
        # Add device adapters here with a stable name and a bounded, non-blocking read.
        self.operations = {
            "motion.drive": (5, self.start_drive),
            "motion.stop": (0, self.stop_motion),
            "motion.running": (0, self.moving),
            "motion.settings": (0, lambda: self.drive_settings),
            "behavior.start": (2, self.start_behavior),
            "behavior.status": (0, self.behavior_status),
            "servo.angle": (2, self.angle),
            "servo.pulse": (2, self.set_pulse),
            "servo.read": (1, self.read_pulse),
            "servo.ready": (0, self.servo_ready),
            "action.play": (1, self.play),
            "action.chica": (2, self.chica),
            "action.running": (0, self.action_running),
            "action.list": (0, lambda: list(self.board.body_library[3])),
            "vision.configure": (2, self.configure_vision),
            "vision.target": (0, self.target),
            "vision.visible": (0, lambda: self.target() is not None),
            "vision.gesture": (0, self.gesture),
            "tracking.start": (0, self.start_follow),
            "tracking.stop": (0, self.stop_follow),
            "tracking.distance": (0, self.vision.record_follow_distance),
            "tracking.running": (0, lambda: self.vision.snapshot()["following"]),
            "tracking.status": (0, self.vision.snapshot),
            "joystick.active": (0, lambda: any(self.joystick_input().values())),
            "joystick.axes": (0, self.joystick_input),
            "sensor.read": (1, self.sensor),
            "sensor.available": (1, self.sensor_available),
            "sensor.list": (0, lambda: list(self.sensors)),
            "message.send": (2, self.message),
        }
        self.worker.start()

    def status(self):
        with self.lease_lock:
            return {"owner": "program" if self.token else "manual"}

    def acquire(self, settings):
        with self.lock:
            if self.token:
                raise self.request_error("另一个页面正在运行程序，请先切回手动。")
            with self.vision.lock, self.board.lock:
                if self.board.drive_run or self.board.body_run or self.board.self_test:
                    raise self.request_error("请结束当前摇杆动作、全身测试或自检。")
                self.drive_settings = self.board.drive_options(settings)
                self.vision.disarm()
                self.vision_cursor = self.vision.event_id
            self.last_status.clear()
            self.behavior_error = None
            with self.lease_lock:
                self.token = uuid4().hex
                self.interruption = (self.token, Event())
                self.expiry = time.monotonic() + LEASE
                self.last_sample = -1
                self.events.clear()
                return {"token": self.token, "cursor": self.sequence}

    def require_token(self, token):
        with self.lease_lock:
            if token and (token == self.expired_token or (token == self.token and time.monotonic() >= self.expiry)):
                raise self.request_error("程序心跳已超时，请重新运行。")
            if not self.token or token != self.token:
                raise self.request_error("程序控制权已结束。")

    def interrupt(self, token=None):
        # Set the flag before taking the request lock, so a PWM ramp can yield.
        session = self.interruption
        if session and (token is None or token == session[0]):
            session[1].set()

    def ramp_cancelled(self):
        with self.lease_lock:
            return self.interruption is None or self.interruption[1].is_set() or time.monotonic() >= self.expiry

    def release(self):
        with self.lock:
            with self.lease_lock:
                if not self.token:
                    return
                self.token = None
                self.interruption = None
                self.joystick = ZERO.copy()
                self.joystick_at = 0.0
            self.stop_motion()

    def publish(self, name, data):
        with self.lease_lock:
            self.sequence += 1
            self.events.append({"id": self.sequence, "name": name, "data": data})

    def joystick_input(self):
        with self.lease_lock:
            if time.monotonic() - self.joystick_at >= JOYSTICK_INPUT_TIMEOUT:
                return ZERO.copy()
            return self.joystick

    def state(self, payload):
        cursor = payload.get("cursor")
        axes = payload.get("joystick", ZERO)
        sample = payload.get("sample")
        if type(cursor) is not int or cursor < 0 or not isinstance(axes, dict):
            raise self.request_error("程序状态请求格式无效。")
        if sample is not None and (type(sample) is not int or sample < 0):
            raise self.request_error("摇杆采样序号无效。")
        values = {name: self.number(axes.get(name), -1, 1) for name in ZERO}
        # Renewal must not wait for serial I/O or a camera frame holding the motion lock.
        with self.lease_lock:
            self.require_token(payload.get("token"))
            if sample is None or sample > self.last_sample:
                if sample is not None:
                    self.last_sample = sample
                if values != self.joystick:
                    self.joystick = values
                    self.publish("joystick.changed", values)
                now = time.monotonic()
                self.joystick_at = now
                self.expiry = now + LEASE
            return {"cursor": self.sequence, "events": [event for event in self.events if event["id"] > cursor]}

    def post(self, action, payload):
        if action == "state":
            return self.state(payload)
        if action == "manual":
            self.interrupt()
        elif action == "release" and isinstance(payload.get("token"), str):
            self.interrupt(payload["token"])
        with self.lock:
            if action == "manual":
                self.release()
                return self.status()
            if action == "acquire":
                return self.acquire(payload.get("settings", {}))
            self.require_token(payload.get("token"))
            if action == "release":
                self.release()
                return self.status()
            if action != "call":
                raise self.request_error("未知程序控制请求。")
            name, args = payload.get("name"), payload.get("args")
            operation = self.operations.get(name) if isinstance(name, str) else None
            if not operation or not isinstance(args, list) or len(args) != operation[0]:
                raise self.request_error("机器人 API 名称或参数有误。")
            try:
                return {"value": operation[1](*args)}
            except (OSError, RuntimeError) as error:
                with self.board.lock:
                    if isinstance(error, RuntimeError) or name.startswith(("motion.", "action.", "servo.")):
                        self.board.handle_serial_error(error)
                raise self.request_error(str(error)) from error

    def number(self, value, low, high):
        if type(value) not in (int, float) or not low <= value <= high:
            raise self.request_error(f"数值必须在 {low:g} 至 {high:g} 之间。")
        return value

    def servo_ready(self):
        with self.board.lock:
            return bool(self.board.port and self.board.enabled and not self.board.self_test)

    def require_idle(self):
        if not self.servo_ready():
            raise self.request_error("请先连接 Servo 2040 并启用 PWM。")
        if self.behavior or self.board.drive_run or self.board.body_run or self.follow_token:
            raise self.request_error("另一项动作正在控制舵机。")

    def moving(self):
        with self.board.lock:
            return bool(self.board.drive_run or self.board.body_run)

    def action_running(self):
        with self.board.lock:
            return bool(self.board.body_run or (self.board.drive_run and self.board.drive_run is self.action_drive))

    def start_drive(self, x, y, turn, seconds, options):
        x, y, turn = (self.number(value, -1, 1) for value in (x, y, turn))
        duration = self.number(seconds, 0.1, 10)
        if turn and (x or y):
            raise self.request_error("请选择平移或原地转向。")
        with self.board.lock:
            self.require_idle()
            resolved = self.drive_settings if options is None else self.board.drive_options(options)
            token = self.board.start_drive(**resolved)
            command = {"token": token, "x": x, "y": y, "turn": turn}
            until = time.monotonic() + duration
            self.board.update_drive(command, valid_until=until)
            self.drive = (command, until)

    def stop_motion(self):
        self.behavior = None
        self.behavior_error = None
        self.stop_output()

    def stop_output(self):
        self.stop_follow()
        with self.board.lock:
            self.drive = None
            self.board.cancel_body_test("程序已停止动作。")
            drive = self.board.drive_run
            if drive and drive is self.action_drive:
                self.board.cancel_drive("程序已停止动作。")
            elif drive:
                self.board.update_drive({"token": drive.token, "stop": True})

    def angle(self, joint, angle):
        if not isinstance(joint, str):
            raise self.request_error("请选择关节编号。")
        angle = self.number(angle, -45, 45)
        with self.board.lock:
            self.require_idle()
            self.board.index(joint)
            self.board.move_group((joint,), angle, joint, cancelled=self.ramp_cancelled)
            self.publish("servo.changed", {"joint": joint, "pulse": self.board.pulses[self.board.index(joint)]})

    def set_pulse(self, joint, pulse):
        with self.board.lock:
            self.require_idle()
            self.board.move({"joint": joint, "pulse": pulse}, cancelled=self.ramp_cancelled)
            self.publish("servo.changed", {"joint": joint, "pulse": pulse})

    def read_pulse(self, joint):
        with self.board.lock:
            return self.board.read_joint(self.board.index(joint))

    def play(self, action):
        with self.board.lock:
            self.require_idle()
            self.board.start_body_test(action)

    def chica(self, action, pose):
        with self.board.lock:
            self.require_idle()
            self.board.start_chica_action({**self.drive_settings, "action": action, "pose": pose or {}})
            self.action_drive = self.board.drive_run

    def configure_vision(self, mode, backend):
        if not self.camera:
            raise self.request_error("摄像头未配置。")
        self.camera.configure(mode=mode, backend=backend)

    def target(self):
        return self.camera.snapshot()["target"] if self.camera else None

    def gesture(self):
        with self.vision.lock:
            return self.vision.stable_gesture

    def start_follow(self, *, managed=False):
        if self.behavior and not managed:
            raise self.request_error("待机管理正在控制视觉跟随。")
        self.follow_token = self.vision.start_manual_follow(self.follow_token, self.drive_settings)

    def stop_follow(self):
        if self.follow_token:
            self.vision.disarm()
            self.follow_token = None

    def start_behavior(self, action, follow_targets):
        if not isinstance(action, str) or type(follow_targets) is not bool:
            raise self.request_error("请指定待机动作和是否自动跟随。")
        with self.board.lock:
            self.require_idle()
            idle = self.board.body_library[3].get(action)
            if not idle or idle[0]["locomotion"] or len(idle[1]) < 2:
                raise self.request_error("请选择可循环的原地动作组。")
            self.board.calibration_endpoints(self.board.joints)
            self.behavior = IdleBehavior(action, follow_targets)
            self.behavior_error = None

    def behavior_status(self):
        active = self.behavior
        return {"running": active is not None, "mode": active.mode if active else None,
                "error": self.behavior_error}

    def advance_behavior(self, now):
        behavior = self.behavior
        with self.vision.lock, self.board.lock:
            if not self.servo_ready():
                raise self.request_error("Servo 2040 已断开或 PWM 已关闭。")

            visible = behavior.follow_targets and self.vision.target and not self.vision.camera_issue()
            if not visible:
                behavior.visible_since = None
            elif behavior.visible_since is None:
                behavior.visible_since = now

            axes = self.joystick_input()
            x, y, turn = (axes[key] for key in ZERO)
            if abs(turn) > 0.12:
                x = y = 0
            else:
                turn = 0
            if turn or hypot(x, y) > 0.12:
                desired = "joystick"
            elif behavior.visible_since is not None and (
                behavior.mode == "tracking" or now - behavior.visible_since >= 0.12
            ):
                desired = "tracking"
            else:
                desired = "idle"

            if behavior.mode is not None and desired != behavior.mode:
                self.stop_output()
                behavior.mode = None
            if behavior.mode is None and self.moving():
                return

            if desired == "joystick":
                run = self.board.drive_run
                if not run:
                    self.board.start_drive(**self.drive_settings)
                    run = self.board.drive_run
                self.board.update_drive({"token": run.token, "x": x, "y": y, "turn": turn}, require_active=False)
            elif desired == "tracking" and not self.vision.follow:
                if self.moving():
                    return
                self.start_follow(managed=True)
            elif desired == "idle" and not self.board.body_run:
                self.board.start_body_test(behavior.action, repeat=True)
            behavior.mode = desired

    def sensor_available(self, name):
        return isinstance(name, str) and name in self.sensors

    def sensor(self, name):
        if not self.sensor_available(name):
            raise self.request_error("该传感器未接入。")
        return self.sensors[name]()

    def message(self, channel, data):
        if not isinstance(channel, str) or not CHANNEL.fullmatch(channel):
            raise self.request_error("消息频道须由 1–64 个字母、数字、点、斜杠、连字符或下划线组成。")
        self.publish("message", {"channel": channel, "value": data})

    def watch(self):
        next_sample = 0.0
        while not self.closed.wait(0.08):
            with self.lock:
                if not self.token:
                    continue
                now = time.monotonic()
                with self.lease_lock:
                    expired = now >= self.expiry
                    if expired:
                        self.expired_token = self.token
                        self.expiry = 0.0
                    elif any(self.joystick.values()) and now - self.joystick_at >= JOYSTICK_INPUT_TIMEOUT:
                        self.joystick = ZERO.copy()
                        self.publish("joystick.changed", self.joystick)
                if expired:
                    self.release()
                    print("Blockly 程序心跳超时，已停止动作并归还控制权。", flush=True)
                    continue
                if self.follow_token and now >= self.follow_keepalive_at:
                    try:
                        self.vision.keepalive(self.follow_token)
                    except LogicError:
                        self.follow_token = None
                    self.follow_keepalive_at = now + 0.4
                if self.behavior:
                    try:
                        self.advance_behavior(now)
                    except self.behavior_errors as error:
                        if isinstance(error, (OSError, RuntimeError)):
                            with self.board.lock:
                                self.board.handle_serial_error(error)
                        self.stop_motion()
                        self.behavior_error = str(error)
                if self.drive:
                    command, until = self.drive
                    with self.board.lock:
                        try:
                            if now >= until:
                                self.board.update_drive({"token": command["token"], "stop": True})
                                self.drive = None
                            else:
                                self.board.update_drive(command, valid_until=until)
                        except self.request_error:
                            self.drive = None
                with self.vision.lock:
                    for sequence, name, data in self.vision.events:
                        if sequence > self.vision_cursor:
                            self.publish(name, data)
                    self.vision_cursor = self.vision.event_id
                status = {"motion": self.moving(), "action": self.action_running(),
                          "tracking": self.vision.snapshot()["following"]}
                for key, value in status.items():
                    if self.last_status.get(key, False) != value:
                        self.publish(f"{key}.{'started' if value else 'finished'}", value)
                    self.last_status[key] = value
                if now >= next_sample:
                    next_sample = now + 0.5
                    for name in self.sensors:
                        if name == "host.uptime":
                            continue
                        try:
                            value = self.sensor(name)
                        except (OSError, ValueError):
                            continue
                        old = self.last_status.get(name, value)
                        if old != value:
                            self.publish("sensor.changed", {"sensor": name, "value": value})
                        self.last_status[name] = value

    def close(self):
        self.closed.set()
        self.worker.join(timeout=1)
        self.release()
