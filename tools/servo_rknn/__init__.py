"""RK3568 NPU hand detector using the OpenCV Zoo pre/postprocessing helpers."""

from contextlib import ExitStack
from math import hypot
from types import SimpleNamespace

import cv2
import numpy as np

from servo2040_vision import hand_target
from .mp_handpose import MPHandPose
from .mp_palmdet import MPPalmDet


class NpuNet:
    def __init__(self, driver_type, path, outputs):
        self.driver = driver_type()
        self.outputs = outputs
        try:
            if self.driver.load_rknn(str(path)) != 0 or self.driver.init_runtime() != 0:
                raise RuntimeError(f"无法初始化 {path.name}，请检查 RKNN Runtime 和 NPU 驱动。")
        except BaseException:
            self.close()
            raise

    def setInput(self, blob):
        self.blob = np.ascontiguousarray(blob, dtype=np.float32)

    def getUnconnectedOutLayersNames(self):
        return self.outputs

    def forward(self, outputs):
        result = self.driver.inference(inputs=[self.blob], data_format=["nhwc"])
        if result is None or len(result) != len(outputs):
            raise RuntimeError("RKNN 返回的模型输出无效。")
        return result

    def close(self):
        self.driver.release()


class RknnModels:
    def __init__(self, directory):
        self.hand = None
        self.palm = None
        self.errors = {}
        self.resources = ExitStack()
        try:
            from rknnlite.api import RKNNLite

            with ExitStack() as loading:
                palm_net = NpuNet(RKNNLite, directory / "palm-rk3568.rknn", ("boxes", "scores"))
                loading.callback(palm_net.close)
                pose_net = NpuNet(RKNNLite, directory / "hand-rk3568.rknn", ("image", "presence", "side", "world"))
                loading.callback(pose_net.close)
                self.palm = MPPalmDet(None, scoreThreshold=0.45, net=palm_net)
                self.hand = MPHandPose(None, confThreshold=0.70, net=pose_net)
                self.resources = loading.pop_all()
        except (ImportError, OSError, ValueError, RuntimeError, cv2.error) as error:
            self.errors["hand"] = str(error)

    @staticmethod
    def image(frame):
        return frame

    def detect_hand(self, image, width, height, _timestamp_ms, *, hint=None):
        if not self.hand or image is None:
            return [], None, 0
        try:
            targets = self.detect_region(image, width, height)
            # The palm network receives 192 × 192 pixels. Retry once on a crop for distant hands.
            side = round(0.60 * min(width, height))
            if not targets and side >= 160:
                cx, cy = (hint["x"], hint["y"]) if hint else (0.5, 0.5)
                left = max(0, min(width - side, round(cx * width - side / 2)))
                top = max(0, min(height - side, round(cy * height - side / 2)))
                crop = image[top:top + side, left:left + side]
                targets = self.detect_region(crop, width, height, left, top)
        except (ValueError, RuntimeError, cv2.error) as error:
            self.errors["hand"] = str(error)
            return [], None, 0
        self.errors.pop("hand", None)
        return targets, None, len(targets)

    def detect_region(self, image, width, height, left=0, top=0):
        targets = []
        for palm in self.palm.infer(image)[:4]:
            hand = self.hand.infer(image, palm)
            if hand is None or not np.isfinite(hand).all():
                continue
            points = [SimpleNamespace(x=(float(x) + left) / width, y=(float(y) + top) / height)
                      for x, y, _ in hand[4:67].reshape(21, 3)]
            side = "Right" if hand[130] >= 0.5 else "Left"
            target = hand_target(points, side, float(hand[131]), width, height)
            if target is None:
                continue
            if targets:
                previous = targets[0]
                distance = hypot((previous["x"] - target["x"]) * width / height, previous["y"] - target["y"])
                if distance < 0.35 * min(previous["size"], target["size"]):
                    if target["score"] > previous["score"]:
                        targets[0] = target
                    continue
            targets.append(target)
            if len(targets) == 2:
                break
        return targets

    def close(self):
        self.resources.close()
