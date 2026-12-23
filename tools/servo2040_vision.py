"""USB capture and timestamped observations for the browser and robot logic."""

import math
import os
import sys
from importlib.util import find_spec
from threading import Condition, Event, Thread
import time


GESTURES = (
    "Open_Palm", "Closed_Fist", "Victory", "Thumb_Up", "Thumb_Down", "Pointing_Up", "ILoveYou",
)
FRAME_TIMEOUT = 0.65
TARGET_LOST_FRAMES = 4
TARGET_LOST_SECONDS = 1.0
CAMERA_MODES = ("hand", "person", "object", "motion")
RKNN_MODES = ("hand", "motion")


class CameraConfigurationError(ValueError):
    pass


class Camera:
    def __init__(self, device, width, height, fps, models_dir, observe):
        self.device = int(device) if device.isdecimal() else device
        self.width, self.height, self.fps = width, height, fps
        self.models_dir, self.observe = models_dir, observe
        self.mode, self.backend, self.generation = "hand", "mediapipe", 0
        self.models = self.model_backend = None
        rknn_ready = sys.platform.startswith("linux") and find_spec("rknnlite") and all(
            (models_dir / "rknn" / name).is_file() for name in ("palm-rk3568.rknn", "hand-rk3568.rknn"))
        self.backends = {
            "mediapipe": {"modes": CAMERA_MODES, "unavailable": None},
            "rknn": {"modes": RKNN_MODES, "unavailable": None if rknn_ready else "缺少 RKNN Lite2 或 RK3568 手部模型。"},
        }
        self.condition = Condition()
        self.stop = Event()
        self.frame_id = 0
        self.jpeg = None
        self.published = 0.0
        self.info = {"status": "等待摄像头", "target": None, "gesture": None, "capture": None,
                     "active_backend": None, "model_errors": {}}

    def snapshot(self):
        with self.condition:
            info = {**self.info, "mode": self.mode, "backend": self.backend, "backends": self.backends}
            if info["capture"] and time.monotonic() - self.published > 2.0:
                info.update(status="摄像头画面中断", capture=None, target=None, gesture=None, hand_count=0,
                            active_backend=None)
            return info

    def frame(self, after):
        with self.condition:
            self.condition.wait_for(lambda: self.frame_id != after or self.stop.is_set(), timeout=0.5)
            return self.frame_id, self.jpeg if self.frame_id != after else None

    def configure(self, *, mode=None, backend=None):
        with self.condition:
            backend = self.backend if backend is None else backend
            if not isinstance(backend, str) or backend not in self.backends:
                raise CameraConfigurationError("请选择有效的识别后端。")
            entry = self.backends[backend]
            if entry["unavailable"]:
                raise CameraConfigurationError(entry["unavailable"])
            if mode is None:
                mode = self.mode if self.mode in entry["modes"] else "hand"
            if mode not in entry["modes"]:
                raise CameraConfigurationError("当前识别后端不支持这个检测模式。")
            if (mode, backend) == (self.mode, self.backend):
                return
            self.mode, self.backend = mode, backend
            self.generation += 1
            self.jpeg = None
            self.frame_id += 1
            self.info.update(status="正在切换识别", target=None, gesture=None, hand_count=0,
                             capture=None, active_backend=None, model_errors={})
            self.observe(None, None, mode, online=False, offline_reason="已切换摄像头识别，请重新授权视觉动作。")
            self.condition.notify_all()

    def start(self):
        self.thread = Thread(target=self.run, name="vision-capture", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        with self.condition:
            self.condition.notify_all()
        self.thread.join(timeout=2)

    def activate_models(self, cv2, backend):
        if self.model_backend != backend:
            if self.models is not None:
                self.models.close()
            if backend == "rknn":
                from servo_rknn import RknnModels

                self.models = RknnModels(self.models_dir / "rknn")
            else:
                self.models = Models(cv2, self.models_dir)
            self.model_backend = backend
        return self.models

    def run(self):
        try:
            import cv2
        except ImportError as error:
            self.info = {**self.info, "status": f"未安装 OpenCV（{error}）"}
            return
        try:
            while not self.stop.is_set():
                self.activate_models(cv2, self.backend)
                backend = cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_V4L2
                cap = cv2.VideoCapture(self.device, backend)
                try:
                    if cap.isOpened():
                        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
                        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
                        cap.set(cv2.CAP_PROP_FPS, self.fps)
                        if sys.platform.startswith("linux"):
                            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                        self.read_capture(cv2, cap)
                except cv2.error as error:
                    print(f"Camera error: {error}", file=sys.stderr, flush=True)
                finally:
                    cap.release()
                with self.condition:
                    self.jpeg = None
                    self.frame_id += 1
                    self.info = {"status": "摄像头不可读，正在重试", "target": None, "gesture": None,
                                 "capture": None, "active_backend": None, "model_errors": dict(self.models.errors)}
                    if not self.stop.is_set():
                        self.observe(None, None, self.mode, online=False)
                    self.condition.notify_all()
                if not self.stop.is_set():
                    self.stop.wait(1.2)
        finally:
            if self.models is not None:
                self.models.close()

    def read_capture(self, cv2, cap):
        last_process = last_gesture_time = 0.0
        gesture = None
        hand_count = 0
        frame_rate = 0.0
        current_generation = -1
        while not self.stop.is_set():
            ok, image = cap.read()
            if not ok:
                return
            now = time.monotonic()
            interval = now - last_process
            if interval < 0.075:
                continue
            with self.condition:
                mode, backend, generation = self.mode, self.backend, self.generation
            models = self.activate_models(cv2, backend)
            if generation != current_generation:
                current_generation = generation
                tracker = TargetTracker()
                gesture = None
                hand_count = 0
                last_process = last_gesture_time = 0.0
                motion = MotionDetector(cv2)
            height, width = image.shape[:2]
            frame_rate = (0.9 * frame_rate + 0.1 / interval) if last_process else 0.0
            last_process = now
            detect_hand = mode == "hand" or (backend == "mediapipe" and now - last_gesture_time >= 0.15)
            detect_objects = mode in ("person", "object")
            sample = models.image(image) if detect_objects or (detect_hand and models.hand) else None
            hands = []
            if detect_hand:
                if backend == "rknn":
                    hands, gesture, hand_count = models.detect_hand(sample, width, height, int(now * 1000), hint=tracker.last)
                else:
                    hands, gesture, hand_count = models.detect_hand(sample, width, height, int(now * 1000))
                last_gesture_time = now
            if mode == "hand":
                candidates = hands
            elif detect_objects:
                candidates = models.detect_objects(sample, width, height, mode)
            else:
                candidates = motion.detect(image)
            target = tracker.select(candidates)
            if target:
                x, y, bw, bh = target["box"]
                cv2.rectangle(image, (x, y), (x + bw, y + bh), (70, 218, 150), 2)
            if gesture:
                cv2.putText(image, gesture["name"], (12, 28), cv2.FONT_HERSHEY_SIMPLEX,
                            0.7, (70, 218, 150), 2, cv2.LINE_AA)
            ok, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 76])
            with self.condition:
                if generation != self.generation or self.stop.is_set():
                    continue
                # The servo loop consumes only fresh frames from the selected backend.
                if time.monotonic() - now <= FRAME_TIMEOUT:
                    if mode in models.errors:
                        self.observe(None, None, mode, online=False, offline_reason="识别模型不可用，视觉动作已停止。")
                    else:
                        self.observe(target, gesture, mode)
                if ok:
                    self.jpeg = jpeg.tobytes()
                    self.frame_id += 1
                    self.published = time.monotonic()
                    self.info = {
                        "status": "正在采集", "target": target, "gesture": gesture,
                        "hand_count": hand_count, "active_backend": backend if mode not in models.errors else None,
                        "capture": {"width": width, "height": height, "fps": round(cap.get(cv2.CAP_PROP_FPS), 1),
                                    "processed_fps": round(frame_rate, 1), "backend": cap.getBackendName()},
                        "model_errors": dict(models.errors),
                    }
                    self.condition.notify_all()


class MotionDetector:
    def __init__(self, cv2):
        self.cv2 = cv2
        self.model = cv2.createBackgroundSubtractorMOG2(history=80, varThreshold=35, detectShadows=False)
        self.warmup = 12
        self.kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))

    def detect(self, image):
        cv2 = self.cv2
        h, w = image.shape[:2]
        sw, sh = 320, max(1, round(h * 320 / w))
        mask = self.model.apply(cv2.resize(image, (sw, sh)), learningRate=0.04)
        if self.warmup:
            self.warmup -= 1
            return []
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self.kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, self.kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        contour = max(contours, key=cv2.contourArea, default=None)
        if contour is None or not 0.009 <= cv2.contourArea(contour) / (sw * sh) <= 0.55:
            return []
        x, y, bw, bh = cv2.boundingRect(contour)
        box = [round(x * w / sw), round(y * h / sh), round(bw * w / sw), round(bh * h / sh)]
        return [box_target("motion", box, w, h)]


def box_target(kind, box, width, height, score=None, category=None):
    x, y, bw, bh = box
    size = bh / height if kind == "person" else math.sqrt(bw * bh / (width * height))
    return {"kind": kind, "category": category, "box": box, "score": score, "x": (x + bw / 2) / width,
            "y": (y + bh / 2) / height, "size": size,
            "clipped": (x < 0.02 * width or x + bw > 0.98 * width or y < 0.02 * height or y + bh > 0.98 * height)}


def hand_target(landmarks, handedness, score, width, height):
    def distance(a, b):
        return math.hypot((landmarks[a].x - landmarks[b].x) * width / height, landmarks[a].y - landmarks[b].y)

    palm = [landmarks[i] for i in (0, 5, 9, 13, 17)]
    # Use palm width and length so opening or curling fingers barely changes range.
    size = (distance(5, 17) + distance(0, 9)) / 2
    if not math.isfinite(size) or size <= 0:
        return None
    left, right = min(point.x for point in landmarks), max(point.x for point in landmarks)
    top, bottom = min(point.y for point in landmarks), max(point.y for point in landmarks)
    x0, x1 = round(max(0, left) * width), round(min(1, right) * width)
    y0, y1 = round(max(0, top) * height), round(min(1, bottom) * height)
    if x1 <= x0 or y1 <= y0:
        return None
    return {"kind": "hand", "handedness": handedness, "score": round(score, 2),
            "x": sum(p.x for p in palm) / len(palm), "y": sum(p.y for p in palm) / len(palm), "size": size,
            "box": [x0, y0, x1 - x0, y1 - y0],
            "clipped": any(not (0.02 <= p.x <= 0.98 and 0.02 <= p.y <= 0.98) for p in palm)}


class TargetTracker:
    def __init__(self):
        self.last = None
        self.filtered = None
        self.missed_frames = 0
        self.sequence = 0

    def select(self, candidates):
        if self.last:
            previous = self.last
            matches = []
            for target in candidates:
                dx, dy = abs(target["x"] - previous["x"]), abs(target["y"] - previous["y"])
                ratio = target["size"] / previous["size"]
                if target["kind"] != previous["kind"] or target.get("category") != previous.get("category"):
                    continue
                switched_hand = target.get("handedness") != previous.get("handedness")
                if switched_hand and not (dx <= 0.08 and dy <= 0.07 and 0.75 <= ratio <= 1.33):
                    continue
                if dx <= 0.17 and dy <= 0.14 and 0.58 <= ratio <= 1.7:
                    cost = dx + dy + 0.25 * abs(1 - ratio) + (0.06 if switched_hand else 0.0)
                    matches.append((cost, target))
            matches.sort(key=lambda match: match[0])
            if not matches or (len(matches) > 1 and matches[1][0] - matches[0][0] < 0.05):
                self.missed_frames += 1
                if self.missed_frames >= TARGET_LOST_FRAMES:
                    self.last = self.filtered = None
                return None
            target = matches[0][1]
        elif candidates:
            target = max(candidates, key=lambda row: row["box"][2] * row["box"][3])
            self.sequence += 1
        else:
            return None
        self.last = target
        observation = {**target, "track": self.sequence}
        if target["kind"] == "hand" and self.filtered is not None:
            for key, weight in (("x", 0.45), ("y", 0.45), ("size", 0.35)):
                observation[key] = self.filtered[key] + weight * (target[key] - self.filtered[key])
        self.filtered = observation
        self.missed_frames = 0
        return observation


class Models:
    def __init__(self, cv2, directory):
        self.cv2, self.directory = cv2, directory
        self.hand = self.mp = self.detector = self.detector_mode = None
        self.errors = {}
        try:
            import mediapipe as mp
        except (ImportError, OSError) as error:
            self.errors = {name: str(error) for name in ("hand", "person", "object")}
            return
        self.mp = mp
        vision = mp.tasks.vision
        try:
            self.hand = vision.GestureRecognizer.create_from_options(vision.GestureRecognizerOptions(
                base_options=mp.tasks.BaseOptions(model_asset_path=str(directory / "gesture_recognizer.task")),
                running_mode=vision.RunningMode.VIDEO, num_hands=2,
                min_hand_detection_confidence=0.55, min_hand_presence_confidence=0.55,
            ))
        except (OSError, ValueError, RuntimeError) as error:
            self.errors["hand"] = str(error)

    def image(self, frame):
        if self.mp is None:
            return None
        rgb = self.cv2.cvtColor(frame, self.cv2.COLOR_BGR2RGB)
        return self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=rgb)

    def detect_objects(self, image, width, height, mode):
        if image is None:
            return []
        if self.detector_mode != mode:
            if self.detector is not None:
                self.detector.close()
                self.detector = None
            self.detector_mode = mode
            vision = self.mp.tasks.vision
            categories = {"category_allowlist": ["person"]} if mode == "person" else {"category_denylist": ["person"]}
            try:
                self.detector = vision.ObjectDetector.create_from_options(vision.ObjectDetectorOptions(
                    base_options=self.mp.tasks.BaseOptions(model_asset_path=str(self.directory / "efficientdet_lite0.tflite")),
                    score_threshold=0.5 if mode == "person" else 0.6, max_results=4, **categories,
                ))
            except (OSError, ValueError, RuntimeError) as error:
                self.errors[mode] = str(error)
        if self.detector is None:
            return []
        try:
            detections = self.detector.detect(image).detections
        except (ValueError, RuntimeError) as error:
            self.errors[mode] = str(error)
            return []
        self.errors.pop(mode, None)
        targets = []
        for detection in detections:
            bounds = detection.bounding_box
            x, y = max(0, bounds.origin_x), max(0, bounds.origin_y)
            bw = min(width, bounds.origin_x + bounds.width) - x
            bh = min(height, bounds.origin_y + bounds.height) - y
            if bw > 0 and bh > 0:
                category = detection.categories[0]
                targets.append(box_target(mode, [x, y, bw, bh], width, height,
                                          round(category.score, 2), category.category_name))
        return targets

    def detect_hand(self, image, width, height, timestamp_ms):
        if not self.hand or image is None:
            return [], None, 0
        try:
            result = self.hand.recognize_for_video(image, timestamp_ms)
        except (ValueError, RuntimeError) as error:
            self.errors["hand"] = str(error)
            return [], None, 0
        self.errors.pop("hand", None)
        count = len(result.hand_landmarks)
        targets, gesture_data = [], None
        for points, categories in zip(result.hand_landmarks, result.handedness):
            if categories:
                category = categories[0]
                target = hand_target(points, category.category_name, category.score, width, height)
                if target:
                    targets.append(target)
        if count == 1 and result.gestures and result.gestures[0]:
            gesture = result.gestures[0][0]
            if gesture.category_name in GESTURES and gesture.score >= 0.65:
                gesture_data = {"name": gesture.category_name, "score": round(gesture.score, 2)}
        return targets, gesture_data, count

    def close(self):
        for model in (self.detector, self.hand):
            if model:
                model.close()
