"""Compare OpenCV CPU and RKNN inference with identical hand pre/postprocessing."""

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np
from rknnlite.api import RKNNLite


class NpuNet:
    """The subset of cv2.dnn.Net used by the two OpenCV Zoo helpers."""

    def __init__(self, model_path, names):
        self.driver = RKNNLite()
        self.names = names
        self.input = None
        try:
            if self.driver.load_rknn(str(model_path)) != 0 or self.driver.init_runtime() != 0:
                raise RuntimeError(f"Could not initialize {model_path.name}")
        except BaseException:
            self.close()
            raise
        self.latency_ms = 0.0

    def close(self):
        self.driver.release()

    def getUnconnectedOutLayersNames(self):
        return self.names

    def setInput(self, blob):
        self.input = np.ascontiguousarray(blob, dtype=np.float32)

    def forward(self, _names):
        start = time.perf_counter()
        result = self.driver.inference(inputs=[self.input], data_format=["nhwc"])
        self.latency_ms = (time.perf_counter() - start) * 1000
        if result is None or len(result) != len(self.names):
            raise RuntimeError(f"NPU returned an invalid result for {self.names}")
        return result


def detect(image, palm, hand):
    results = [hand.infer(image, entry) for entry in palm.infer(image)]
    hands = [row[4:67].reshape(21, 3) for row in results if row is not None]
    return sorted(hands, key=lambda points: points[:, 0].mean())


def benchmark(image, pipeline, repeats):
    palm, hand = pipeline
    landmarks = detect(image, palm, hand)
    latency, palm_ms, hand_ms = [], [], []
    if len(landmarks) != 1:
        raise RuntimeError(f"Expected one hand in benchmark image, got {len(landmarks)}")
    for _ in range(repeats):
        start = time.perf_counter()
        detect(image, palm, hand)
        latency.append((time.perf_counter() - start) * 1000)
        if isinstance(palm.model, NpuNet):
            palm_ms.append(palm.model.latency_ms)
            hand_ms.append(hand.model.latency_ms)
    return {"median_ms": round(float(np.median(latency)), 2),
            "palm_ms": round(float(np.median(palm_ms)), 2) if palm_ms else None,
            "keypoints_ms": round(float(np.median(hand_ms)), 2) if hand_ms else None}


def irq_count():
    for line in Path("/proc/interrupts").read_text().splitlines():
        if "fde40000.npu" in line:
            return sum(int(value) for value in line.split(":", 1)[1].split() if value.isdecimal())
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model_dir", type=Path, help="models and both OpenCV Zoo helper modules")
    parser.add_argument("images", nargs="+", type=Path, help="single-hand fixture first, then other fixtures")
    parser.add_argument("--repeats", type=int, default=12)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    sys.path.insert(0, str(args.model_dir.resolve()))
    from mp_palmdet import MPPalmDet
    from mp_handpose import MPHandPose

    cv2.setNumThreads(2)
    cpu = MPPalmDet(str(args.model_dir / "palm.onnx")), MPHandPose(str(args.model_dir / "hand.onnx"))
    npu = MPPalmDet(str(args.model_dir / "palm.onnx")), MPHandPose(str(args.model_dir / "hand.onnx"))
    images = [cv2.imread(str(path)) for path in args.images]
    if any(image is None for image in images):
        parser.error("could not decode one of the images")
    with ExitStack() as cleanup:
        for name, stage in zip(("palm", "hand"), npu):
            stage.model = NpuNet(args.model_dir / f"{name}-rk3568.rknn", stage.model.getUnconnectedOutLayersNames())
            cleanup.callback(stage.model.close)
        irq_before = irq_count()
        for index, (path, image) in enumerate(zip(args.images, images)):
            cpu_hands, npu_hands = detect(image, *cpu), detect(image, *npu)
            if index == 0 and len(cpu_hands) != 1:
                raise RuntimeError("The first fixture must have one hand")
            if len(cpu_hands) != len(npu_hands):
                raise RuntimeError(f"{path.name}: CPU and NPU hand counts differ ({len(cpu_hands)} vs {len(npu_hands)})")
            distances = [np.linalg.norm(a[:, :2] - b[:, :2], axis=1) for a, b in zip(cpu_hands, npu_hands)]
            mean = float(np.mean(distances)) if distances else 0.0
            if mean > 0.04 * np.hypot(*image.shape[:2]):
                raise RuntimeError(f"{path.name}: mean keypoint difference was {mean:.2f} pixels")
            print(json.dumps({"fixture": path.name, "hands": len(npu_hands), "mean_keypoint_error_px": round(mean, 2)}), flush=True)
        latency = {"cpu": benchmark(images[0], cpu, args.repeats), "npu": benchmark(images[0], npu, args.repeats)}
        irq_after = irq_count()
        if irq_before is not None and irq_after is not None:
            latency["npu_interrupts"] = irq_after - irq_before
        print(json.dumps(latency), flush=True)


if __name__ == "__main__":
    main()
