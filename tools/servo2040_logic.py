"""Low-code rules and leased access to the existing servo controller."""

from collections import deque
from dataclasses import asdict, dataclass
import json
import math
from threading import Event, RLock, Thread
import time
from uuid import uuid4

from servo2040_vision import CAMERA_MODES, FRAME_TIMEOUT, GESTURES, TARGET_LOST_FRAMES, TARGET_LOST_SECONDS


EVENTS = ("target_enter", "target_lost", *GESTURES)
CONDITIONS = ("any", "target", "no_target", "left", "center", "right")
ACTIONS = ("log", "follow", "stop", "pose")
LEASE_SECONDS = 2.5
MAX_HAND_SIZE = 0.29
DEFAULT_HAND_SIZE_PERCENT = 20
TARGET_LABELS = {"hand": "手掌", "person": "人物", "object": "物体", "motion": "移动目标"}
MIN_TARGET_SIZE = {"hand": 0.020, "person": 0.13, "object": 0.045, "motion": 0.045}
FOLLOW_STRATEGIES = ("align", "turn", "translate")


class LogicError(Exception):
    pass


@dataclass(frozen=True)
class FollowCommand:
    motion: str = "hold"
    x: float = 0.0
    y: float = 0.0
    turn: float = 0.0
    status: str = ""


def follow_settings(settings, default_hand_size=DEFAULT_HAND_SIZE_PERCENT):
    if not isinstance(settings, dict) or settings.get("strategy") not in FOLLOW_STRATEGIES:
        raise LogicError("请选择有效的行进策略。")
    hand_size = settings.get("hand_size_percent", default_hand_size)
    if type(hand_size) is not int or not 8 <= hand_size <= 26:
        raise LogicError("手掌停步大小须为 8–26% 的整数。")
    return settings["strategy"], hand_size


def follow_step(target, reference_size, previous, strategy):
    """Convert the locked target's image position and apparent size to a gait command."""
    offset = 0.5 - target["x"]
    ratio = target["size"] / reference_size
    label = TARGET_LABELS[target["kind"]]
    hand = target["kind"] == "hand"
    if ratio >= 1.08 or (hand and target["size"] > MAX_HAND_SIZE):
        return FollowCommand(status=f"{label}较近，已暂停。")
    approach_limit = (1.0 if previous.y else 0.90) if hand else (0.92 if previous.y else 0.82)
    forward = 1.0 if ratio < approach_limit else 0.0
    if strategy == "translate":
        side = 0.0
        side_threshold = 0.08 if previous.x else (0.13 if hand else 0.10)
        if abs(offset) > side_threshold:
            side = math.copysign(1.0, -offset)
        if side or forward:
            gain = 1.0 / math.hypot(side, forward)
            return FollowCommand("translate", x=side * gain, y=forward * gain, status=f"正在向{label}平移。")
        return FollowCommand(status=f"正在保持距离，等待{label}移动。")
    thresholds = {"turn": 0.08, "forward": 0.15 if hand else 0.13}
    turn_threshold = thresholds.get(previous.motion, 0.13 if hand else 0.10)
    if abs(offset) > turn_threshold:
        turn = math.copysign(1.0, offset)
        return FollowCommand("turn", turn=turn, status=f"正在转向对齐{label}。")
    if strategy == "turn":
        return FollowCommand(status=f"已朝向{label}，等待侧向移动。")
    if forward:
        return FollowCommand("forward", y=forward, status="正在向目标前进。")
    return FollowCommand(status=f"正在保持距离，等待{label}移远或移向侧边。")


def validate_rules(rules, poses):
    if not isinstance(rules, list) or len(rules) > 12:
        raise LogicError("最多保存 12 条规则。")
    result = []
    for rule in rules:
        if not isinstance(rule, dict):
            raise LogicError("规则格式无效。")
        event, condition, action, cooldown = (rule.get(k) for k in ("event", "condition", "action", "cooldown"))
        pose = rule.get("pose")
        if (event not in EVENTS or condition not in CONDITIONS or action not in ACTIONS
                or type(cooldown) not in (int, float) or not 0.5 <= cooldown <= 60
                or (action == "pose" and (not isinstance(pose, str) or pose not in poses))):
            raise LogicError("请检查触发、条件、动作和冷却时间（0.5–60 秒）。")
        result.append({"event": event, "condition": condition, "action": action, "cooldown": cooldown,
                       "pose": pose if action == "pose" else None})
    return result


class ServoLogic:
    def __init__(self, board, draft, board_request_error):
        self.board, self.draft, self.board_request_error = board, draft, board_request_error
        self.poses = {key: info["label"] for key, (info, _) in board.body_library[3].items()
                      if key in ("stand", "race", "offroad", "sit")}
        self.lock = RLock()
        self.events = deque(maxlen=20)
        self.rules = []
        if draft.is_file():
            try:
                self.rules = validate_rules(json.loads(draft.read_text(encoding="utf-8")), self.poses)
            except (OSError, ValueError, LogicError):
                self.log("系统", "规则文件无法读取。")
        self.fired = {}
        self.settings_path = draft.with_name(f"{draft.stem}-follow.json")
        self.strategy, self.hand_size_percent = "align", DEFAULT_HAND_SIZE_PERCENT
        if self.settings_path.is_file():
            try:
                self.strategy, self.hand_size_percent = follow_settings(json.loads(self.settings_path.read_text(encoding="utf-8")))
            except (OSError, ValueError, LogicError):
                self.log("系统", "跟随参数无法读取，已使用默认值。")
        self.lease = self.drive_token = self.body_run = None
        self.expires = self.last_frame = 0.0
        self.follow = self.follow_has_target = False
        self.follow_command = FollowCommand()
        self.active_strategy = self.lease_drive = self.follow_drive = self.reference = None
        self.recorded_reference = False
        self.active_hand_size = None
        self.follow_status = "点击开始跟随，等待当前检测模式的目标。"
        self.target = self.mode = None
        self.last_target = 0.0
        self.target_misses = 0
        self.gesture = self.stable_gesture = None
        self.gesture_since = 0.0
        self.closed = Event()
        self.watchdog = Thread(target=self.watch, name="vision-watchdog", daemon=True)
        self.watchdog.start()

    def watch(self):
        while not self.closed.wait(0.12):
            with self.lock:
                now = time.monotonic()
                reason = self.expired_reason(now)
                if reason:
                    self.disarm(reason)

    def expired_reason(self, now):
        if not self.lease:
            return ""
        if now >= self.expires:
            return "控制页面连接超时，视觉动作已停止。"
        if now - self.last_frame > FRAME_TIMEOUT:
            return "摄像头画面更新超时，视觉动作已停止。"
        return ""

    def close(self):
        self.closed.set()
        self.watchdog.join(timeout=1)
        self.disarm()

    def log(self, event, message):
        self.events.appendleft({"time": time.strftime("%H:%M:%S"), "event": event, "message": message})

    def snapshot(self):
        with self.lock:
            start_issue = self.camera_issue()
            return {"rules": self.rules, "events": list(self.events), "armed": self.lease is not None,
                    "following": self.follow, "poses": self.poses, "follow_status": self.follow_status,
                    "follow_has_target": self.follow_has_target,
                    "follow_ready": not start_issue, "follow_can_capture": not self.distance_issue(),
                    "follow_start_issue": start_issue,
                    "follow_settings": {"strategy": self.strategy, "hand_size_percent": self.hand_size_percent},
                    "follow_active_settings": {"strategy": self.active_strategy, "drive": self.follow_drive,
                                               "hand_size_percent": round(self.active_hand_size * 100)}
                    if self.follow else None,
                    "follow_hand_size_percent": round(self.target["size"] * 100, 1)
                    if self.mode == "hand" and self.target and not self.target_misses else None,
                    "follow_hand_reference_percent": round(self.reference[1] * 100, 1)
                    if self.mode == "hand" and self.reference else None,
                    "follow_command": asdict(self.follow_command)}

    def save_follow_settings(self, payload):
        with self.lock:
            strategy, hand_size = follow_settings(payload, self.hand_size_percent)
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.settings_path.with_suffix(".tmp")
            settings = {"strategy": strategy, "hand_size_percent": hand_size}
            temp.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
            temp.replace(self.settings_path)
            self.strategy, self.hand_size_percent = strategy, hand_size

    def save(self, raw):
        rules = validate_rules(raw, self.poses)
        with self.lock:
            self.draft.parent.mkdir(parents=True, exist_ok=True)
            temp = self.draft.with_suffix(".tmp")
            temp.write_text(json.dumps(rules, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temp.replace(self.draft)
            self.rules = rules
            self.fired.clear()

    def arm(self, drive=None):
        with self.lock:
            now = time.monotonic()
            if self.lease:
                raise LogicError("视觉动作已在另一个页面授权。")
            if now - self.last_frame > FRAME_TIMEOUT:
                raise LogicError("请先确认摄像头画面在线。")
            with self.board.lock:
                if not self.board.port or not self.board.enabled or self.board.self_test:
                    raise LogicError("请先连接 Servo 2040 并启用手动 PWM。")
                if self.board.body_run or self.board.drive_run:
                    raise LogicError("请等待遥控或全身测试结束。")
                self.board.calibration_endpoints(self.board.joints)
                self.lease_drive = self.board.drive_options(drive) if drive is not None else None
            self.lease, self.expires = uuid4().hex, now + LEASE_SECONDS
            self.follow_status = "已授权，可以开始跟随。"
            self.log("系统", "已允许视觉规则控制机器人。")
            return self.lease

    def keepalive(self, token, drive=None):
        with self.lock:
            now = time.monotonic()
            if not self.lease or token != self.lease or now >= self.expires:
                raise LogicError("视觉动作授权已结束。")
            if drive is not None:
                options = self.board.drive_options(drive)
                self.lease_drive = options
                if self.follow and options != self.follow_drive:
                    with self.board.lock:
                        self.release_drive()
                    self.follow_drive = options
                    self.follow_status = "正在切换虚拟摇杆步态。"
            self.expires = now + LEASE_SECONDS

    def disarm(self, reason=None):
        with self.lock:
            if reason and self.lease:
                self.log("系统", reason)
            self.lease = None
            self.lease_drive = None
            self.stop_motion(reason)

    def stop_motion(self, reason=None):
        if self.follow or reason:
            self.follow_status = reason or "跟随已停止。"
        self.follow = self.follow_has_target = False
        self.active_strategy = self.active_hand_size = self.follow_drive = None
        with self.board.lock:
            self.release_drive()
            if self.body_run is not None and self.board.body_run is self.body_run:
                self.board.cancel_body_test("视觉规则已停止动作。")
        self.body_run = None

    def release_drive(self):
        if self.drive_token:
            self.board.update_drive({"token": self.drive_token, "stop": True})
            self.drive_token = None
        self.follow_command = FollowCommand()

    def camera_issue(self):
        if self.mode not in CAMERA_MODES or time.monotonic() - self.last_frame > FRAME_TIMEOUT:
            return "请先确认摄像头画面在线。"
        return ""

    def target_issue(self, target):
        label = TARGET_LABELS.get(self.mode, "目标")
        if not target or not target.get("track"):
            return f"未检测到{label}，正在等待。"
        if target["score"] is not None and target["score"] < 0.6:
            return "识别不稳定，请稍停一下。"
        if target["clipped"] and not (self.mode == "hand" and target["size"] > MAX_HAND_SIZE):
            return f"{label}靠近画面边缘，等待完整入画。"
        if target["size"] < MIN_TARGET_SIZE[target["kind"]]:
            return "目标太小，请稍微靠近镜头。"
        return ""

    def distance_issue(self):
        if self.follow:
            return "请先停止跟随，再重设距离。"
        if self.target_misses or time.monotonic() - self.last_target > FRAME_TIMEOUT:
            return "请等目标稳定后记录距离。"
        if self.mode == "hand" and self.target and self.target["size"] > MAX_HAND_SIZE:
            return "手掌离镜头太近，请把手移远一点。"
        return self.target_issue(self.target)

    def record_follow_distance(self):
        with self.lock:
            issue = self.distance_issue()
            if issue:
                raise LogicError(issue)
            self.reference = self.target["track"], self.target["size"]
            self.recorded_reference = True
            self.follow_status = "跟随距离已记录，可以开始跟随。"

    def start_manual_follow(self, token, drive=None):
        with self.lock, self.board.lock:
            newly_armed = self.lease is None
            if newly_armed:
                token = self.arm(drive)
            else:
                self.keepalive(token, drive)
            try:
                self.begin_follow()
            except (LogicError, self.board_request_error):
                if newly_armed:
                    self.disarm()
                raise
            return token

    def begin_follow(self):
        if not self.lease or time.monotonic() >= self.expires:
            raise LogicError("请先授权本页的视觉动作。")
        issue = self.camera_issue()
        if issue:
            raise LogicError(issue)
        with self.board.lock:
            if not self.board.port or not self.board.enabled or self.board.self_test:
                raise LogicError("请先连接 Servo 2040 并启用手动 PWM。")
            if not self.follow and (self.board.drive_run or self.board.body_run):
                raise LogicError("请等待当前动作结束。")
        if not self.follow:
            if not self.recorded_reference:
                self.reference = None
            self.follow_drive = self.lease_drive if self.lease_drive is not None else self.board.drive_options({})
            self.active_strategy = self.strategy
            self.active_hand_size = self.hand_size_percent / 100
            self.follow = True
            self.follow_status = f"正在等待{TARGET_LABELS[self.mode]}。"

    def apply(self, action, pose):
        if action == "log":
            return "已记录。"
        if not self.lease or time.monotonic() >= self.expires:
            return "仅预览，视觉动作未授权。"
        if action == "stop":
            self.stop_motion()
            return "已停止视觉动作。"
        if action == "follow":
            self.begin_follow()
            return "已开启目标跟随。"
        with self.board.lock:
            if self.board.drive_run or self.board.body_run or self.follow:
                raise LogicError("正在遥控、跟随或执行姿态。")
            self.board.start_body_test(pose)
            self.body_run = self.board.body_run
        return f"开始执行 {self.poses[pose]}。"

    def dispatch(self, event, now, simulate=False):
        x = self.target["x"] if self.target else None
        side = "no_target" if x is None else self.side(x)
        active = ("any", side, "target") if x is not None else ("any", side)
        matched = 0
        for index, rule in enumerate(self.rules):
            if rule["event"] != event or rule["condition"] not in active:
                continue
            if not simulate and now - self.fired.get(index, -math.inf) < rule["cooldown"]:
                continue
            matched += 1
            try:
                if simulate:
                    message = f"模拟命中规则 {index + 1} · {rule['action']}"
                else:
                    self.fired[index] = now
                    message = self.apply(rule["action"], rule["pose"])
            except (LogicError, self.board_request_error) as error:
                message = str(error)
            except (OSError, RuntimeError) as error:
                with self.board.lock:
                    self.board.handle_serial_error(error)
                self.disarm()
                message = "串口异常，视觉动作已停止。"
            self.log(event, message)
        if simulate and not matched:
            self.log(event, "模拟事件未命中规则。")

    @staticmethod
    def side(x):
        return "left" if x < 0.38 else "right" if x > 0.62 else "center"

    def simulate(self, event):
        if event not in EVENTS:
            raise LogicError("未知事件。")
        with self.lock:
            self.dispatch(event, time.monotonic(), simulate=True)

    def observe(self, target, gesture, mode, online=True, *, offline_reason=None):
        now = time.monotonic()
        with self.lock:
            reason = offline_reason or ("摄像头已断开，视觉动作已停止。"
                                        if self.lease and not online else self.expired_reason(now))
            if reason:
                self.disarm(reason)
            if self.mode != mode or not online:
                self.mode, self.target, self.last_target = mode, None, 0.0
                self.target_misses = 0
                self.gesture = self.stable_gesture = None
                self.reference = None
                self.recorded_reference = False
                if online:
                    self.follow_status = "点击开始跟随，等待当前检测模式的目标。"
            if not online:
                self.last_frame = 0.0
                return
            self.last_frame = now
            visible = self.target is not None
            issue = self.target_issue(target)
            if not issue:
                self.target_misses = 0
                self.last_target, self.target = now, target
                if self.reference and target.get("track") != self.reference[0]:
                    self.reference = None
                    self.recorded_reference = False
                if not visible:
                    self.dispatch("target_enter", now)
            elif visible:
                self.target_misses += 1
                if self.target_misses >= TARGET_LOST_FRAMES or now - self.last_target >= TARGET_LOST_SECONDS:
                    self.target = self.reference = None
                    self.recorded_reference = False
                    if self.follow:
                        with self.board.lock:
                            self.release_drive()
                    self.dispatch("target_lost", now)
            name = gesture["name"] if gesture else None
            if name != self.gesture:
                self.gesture, self.gesture_since = name, now
            if name != self.stable_gesture and now - self.gesture_since >= 0.25:
                self.stable_gesture = name
                if name:
                    self.dispatch(name, now)
            if self.follow:
                self.update_follow(target, issue, now)

    def update_follow(self, target, issue, now):
        with self.board.lock:
            if not self.board.port or not self.board.enabled or self.board.self_test:
                self.disarm("手动 PWM 或控制板已断开。")
                return
            if issue:
                if self.target is not None and self.follow_has_target:
                    run = self.board.drive_run
                    if run and run.token == self.drive_token and not run.stopping and now < run.deadline:
                        self.send_follow_command(self.follow_command, valid_until=self.last_target + TARGET_LOST_SECONDS)
                    if self.follow:
                        self.follow_status = f"暂未确认目标（{self.target_misses}/{TARGET_LOST_FRAMES} 帧），保持上次指令。"
                else:
                    self.follow_has_target = False
                    self.release_drive()
                    self.follow_status = issue
                return
            self.follow_has_target = True
            if self.board.body_run:
                self.follow_status = "等待当前动作结束。"
                return
            if self.reference is None:
                self.release_drive()
                size = target["size"]
                if self.mode == "hand":
                    size = self.active_hand_size
                elif self.mode == "person":
                    size = 0.50
                self.reference = target["track"], size
            command = follow_step(target, self.reference[1], self.follow_command, self.active_strategy)
            previous = self.follow_command.motion
            if command.motion == "hold" or (previous != "hold" and previous != command.motion):
                self.release_drive()
                self.follow_status = command.status if command.motion == "hold" else "正在落脚，准备切换动作。"
                return
            run = self.board.drive_run
            if run:
                if run.token == self.drive_token and now >= run.deadline:
                    self.release_drive()
                if run.token != self.drive_token or run.stopping:
                    self.follow_status = "等待当前步态结束，再继续跟随。"
                    return
            self.send_follow_command(command)

    def send_follow_command(self, command, *, valid_until=None):
        try:
            if not self.board.drive_run:
                self.drive_token = self.board.start_drive(**self.follow_drive, lease_seconds=FRAME_TIMEOUT)
            payload = {"token": self.drive_token, "x": command.x, "y": command.y, "turn": command.turn}
            if valid_until is None:
                self.board.update_drive(payload)
            else:
                self.board.update_drive(payload, valid_until=valid_until)
            self.follow_command = command
            self.follow_status = command.status
        except self.board_request_error as error:
            self.disarm(str(error))
        except (OSError, RuntimeError) as error:
            self.board.handle_serial_error(error)
            self.disarm("串口异常，视觉跟随已停止。")
