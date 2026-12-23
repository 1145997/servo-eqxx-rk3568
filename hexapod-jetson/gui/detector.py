"""Détection d'objets YOLOv8n sur GPU via TensorRT (Jetson Orin Nano).

_Dernière mise à jour : 2026-08-16_

Inférence sur les flux caméra CSI. À l'exécution ce module n'a besoin QUE de
TensorRT + cuda-bindings + numpy + cv2 : ni torch ni ultralytics (qui ne
servent qu'à générer le moteur, une fois, via `tools/export_yolo.sh`).

Moteur attendu : `models/yolov8n_fp16.engine`
    entrée  `images`  (1, 3, 640, 640) float32  — RGB normalisé [0,1], NCHW
    sortie  `output0` (1, 84, 8400)   float32  — 4 coords (cx,cy,w,h) + 80 scores

⚠️ Un .engine TensorRT n'est PAS portable (compilé pour un GPU et une version
de TensorRT donnés) : il n'est pas versionné et se régénère par le script.

L'inférence tourne dans SON PROPRE THREAD (`DetectorThread`), à cadence réduite
et indépendante de la capture : le thread Qt principal est déjà le goulot
d'étranglement de la GUI (cf. gui/camera.py), il ne doit surtout pas porter le
pré/post-traitement.
"""

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage

try:
    import cv2
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False

try:
    import tensorrt as trt
    from cuda.bindings import runtime as cudart
    HAS_TRT = True
except ImportError:
    HAS_TRT = False


# Modèle par défaut : yolo11s. Comparaison mesurée sur cette Jetson (latence /
# scores sur l'image de référence, la dernière valeur étant la détection la plus
# difficile — celle qui décide si on garde ou perd une cible) :
#     yolov8n 17,5 ms  bus 0,84 · personnes 0,89/0,88/0,88/0,44
#     yolo11n 17,6 ms  bus 0,94 · personnes 0,90/0,85/0,83/0,40
#     yolov8s 22,8 ms  bus 0,91 · personnes 0,92/0,88/0,85/0,61
#     yolo11s 22,5 ms  bus 0,94 · personnes 0,90/0,90/0,88/0,72   <- retenu
# Le passage n→s ne coûte que ~5 ms (et non 2-3x) : une bonne part du temps est
# fixe (letterbox CPU, transferts, NMS) et le GPU n'est pas saturé à ces tailles.
# 22,5 ms sur un budget de 100 ms (10 Hz) laisse une marge confortable.
DEFAULT_ENGINE = Path(__file__).resolve().parent.parent / "models" / "yolo11s_fp16.engine"
INPUT_SIZE = 640          # imposé par le moteur (shape figée à l'export)
DEFAULT_CONF = 0.35       # seuil de confiance
DEFAULT_IOU = 0.45        # seuil NMS
DEFAULT_TARGET_FPS = 10   # cadence d'inférence (inutile de suivre les 30fps caméra)

# Classes COCO (ordre standard du modèle pré-entraîné)
COCO_NAMES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck",
    "boat", "traffic light", "fire hydrant", "stop sign", "parking meter", "bench",
    "bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra",
    "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
    "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove",
    "skateboard", "surfboard", "tennis racket", "bottle", "wine glass", "cup",
    "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange",
    "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch",
    "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse",
    "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier",
    "toothbrush",
]


@dataclass
class Detection:
    """Une boîte détectée, en coordonnées de l'IMAGE SOURCE (pas du 640x640)."""
    x1: float
    y1: float
    x2: float
    y2: float
    cls_id: int
    label: str
    score: float


def qimage_to_rgb(img: QImage) -> Optional[np.ndarray]:
    """QImage RGB888 → tableau numpy (H, W, 3) uint8, en gérant le padding de ligne."""
    if img is None or img.isNull():
        return None
    if img.format() != QImage.Format.Format_RGB888:
        img = img.convertToFormat(QImage.Format.Format_RGB888)
    h, w, stride = img.height(), img.width(), img.bytesPerLine()
    buf = np.frombuffer(img.constBits(), dtype=np.uint8, count=stride * h)
    # bytesPerLine peut dépasser width*3 (alignement) → on découpe la zone utile
    return buf.reshape(h, stride)[:, : w * 3].reshape(h, w, 3).copy()


def _check(err) -> None:
    """Lève si un appel CUDA a échoué (les bindings renvoient (err, valeurs...))."""
    if isinstance(err, tuple):
        err = err[0]
    if err != cudart.cudaError_t.cudaSuccess:
        raise RuntimeError(f"Erreur CUDA : {err}")


class YoloTRT:
    """Moteur YOLOv8 TensorRT — chargement, inférence, pré/post-traitement."""

    def __init__(self, engine_path: Path = DEFAULT_ENGINE,
                 conf: float = DEFAULT_CONF, iou: float = DEFAULT_IOU):
        if not HAS_TRT:
            raise RuntimeError("tensorrt / cuda-bindings indisponibles")
        if not HAS_CV2:
            raise RuntimeError("OpenCV (cv2) indisponible")
        engine_path = Path(engine_path)
        if not engine_path.exists():
            raise FileNotFoundError(
                f"Moteur absent : {engine_path}\n"
                f"Le générer avec ./tools/export_yolo.sh (il n'est pas versionné : "
                f"un .engine est propre à la machine)."
            )

        self.conf = conf
        self.iou = iou

        self._logger = trt.Logger(trt.Logger.ERROR)
        with open(engine_path, "rb") as f:
            self._engine = trt.Runtime(self._logger).deserialize_cuda_engine(f.read())
        if self._engine is None:
            raise RuntimeError(f"Moteur illisible : {engine_path}")
        self._context = self._engine.create_execution_context()

        # Noms et tailles des tenseurs (lus du moteur, pas supposés)
        self._in_name = self._engine.get_tensor_name(0)
        self._out_name = self._engine.get_tensor_name(1)
        self._in_shape = tuple(self._engine.get_tensor_shape(self._in_name))
        self._out_shape = tuple(self._engine.get_tensor_shape(self._out_name))

        in_bytes = int(np.prod(self._in_shape)) * 4     # float32
        out_bytes = int(np.prod(self._out_shape)) * 4

        # Buffers GPU alloués UNE fois (pas à chaque frame)
        err, self._d_in = cudart.cudaMalloc(in_bytes)
        _check(err)
        err, self._d_out = cudart.cudaMalloc(out_bytes)
        _check(err)
        err, self._stream = cudart.cudaStreamCreate()
        _check(err)

        self._host_out = np.empty(self._out_shape, dtype=np.float32)
        self._in_bytes, self._out_bytes = in_bytes, out_bytes
        self._closed = False

    # ── Pré-traitement ──

    def _letterbox(self, rgb: np.ndarray):
        """Redimensionne en gardant le ratio + remplit à 640x640 (gris 114).

        Retourne (tenseur NCHW, échelle, décalage x, décalage y) — les 3 derniers
        servent à ramener les boîtes dans les coordonnées de l'image source.
        """
        h, w = rgb.shape[:2]
        scale = min(INPUT_SIZE / w, INPUT_SIZE / h)
        nw, nh = int(round(w * scale)), int(round(h * scale))
        resized = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_LINEAR)

        canvas = np.full((INPUT_SIZE, INPUT_SIZE, 3), 114, dtype=np.uint8)
        dx, dy = (INPUT_SIZE - nw) // 2, (INPUT_SIZE - nh) // 2
        canvas[dy:dy + nh, dx:dx + nw] = resized

        blob = canvas.astype(np.float32) / 255.0          # [0,1]
        blob = np.transpose(blob, (2, 0, 1))[None]        # HWC → NCHW
        return np.ascontiguousarray(blob), scale, dx, dy

    # ── Inférence ──

    def infer(self, rgb: np.ndarray) -> list[Detection]:
        """Détecte sur une image RGB (H, W, 3) uint8."""
        if self._closed or rgb is None or rgb.size == 0:
            return []

        blob, scale, dx, dy = self._letterbox(rgb)

        _check(cudart.cudaMemcpyAsync(
            self._d_in, blob.ctypes.data, self._in_bytes,
            cudart.cudaMemcpyKind.cudaMemcpyHostToDevice, self._stream))

        self._context.set_tensor_address(self._in_name, int(self._d_in))
        self._context.set_tensor_address(self._out_name, int(self._d_out))
        if not self._context.execute_async_v3(int(self._stream)):
            raise RuntimeError("execute_async_v3 a échoué")

        _check(cudart.cudaMemcpyAsync(
            self._host_out.ctypes.data, self._d_out, self._out_bytes,
            cudart.cudaMemcpyKind.cudaMemcpyDeviceToHost, self._stream))
        _check(cudart.cudaStreamSynchronize(self._stream))

        return self._postprocess(self._host_out, rgb.shape[:2], scale, dx, dy)

    # ── Post-traitement ──

    def _postprocess(self, out: np.ndarray, src_hw, scale, dx, dy) -> list[Detection]:
        # (1, 84, 8400) → (8400, 84) : une ligne par ancre
        pred = out[0].T
        boxes_xywh = pred[:, :4]
        scores_all = pred[:, 4:]

        cls_ids = scores_all.argmax(axis=1)
        confs = scores_all[np.arange(scores_all.shape[0]), cls_ids]
        keep = confs >= self.conf
        if not np.any(keep):
            return []

        boxes_xywh, confs, cls_ids = boxes_xywh[keep], confs[keep], cls_ids[keep]

        # cx,cy,w,h → x,y,w,h (coin haut-gauche) pour cv2.dnn.NMSBoxes
        xy = boxes_xywh[:, :2] - boxes_xywh[:, 2:4] / 2.0
        rects = np.concatenate([xy, boxes_xywh[:, 2:4]], axis=1)

        idxs = cv2.dnn.NMSBoxes(rects.tolist(), confs.astype(float).tolist(),
                                self.conf, self.iou)
        if len(idxs) == 0:
            return []
        idxs = np.array(idxs).flatten()

        h_src, w_src = src_hw
        dets: list[Detection] = []
        for i in idxs:
            x, y, bw, bh = rects[i]
            # annule le letterbox : retire le décalage puis l'échelle
            x1 = (x - dx) / scale
            y1 = (y - dy) / scale
            x2 = (x + bw - dx) / scale
            y2 = (y + bh - dy) / scale
            cid = int(cls_ids[i])
            dets.append(Detection(
                x1=float(np.clip(x1, 0, w_src)), y1=float(np.clip(y1, 0, h_src)),
                x2=float(np.clip(x2, 0, w_src)), y2=float(np.clip(y2, 0, h_src)),
                cls_id=cid,
                label=COCO_NAMES[cid] if cid < len(COCO_NAMES) else str(cid),
                score=float(confs[i]),
            ))
        return dets

    def close(self):
        if self._closed:
            return
        self._closed = True
        for ptr in (self._d_in, self._d_out):
            if ptr:
                cudart.cudaFree(ptr)
        if self._stream:
            cudart.cudaStreamDestroy(self._stream)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


class DetectorThread(QThread):
    """Boucle d'inférence sur la dernière frame disponible, hors thread Qt."""

    # (détections, largeur, hauteur) de l'image analysée : les consommateurs qui
    # raisonnent en position relative (le follower) ont besoin de la taille.
    detections_ready = Signal(list, int, int)
    error_occurred = Signal(str)
    fps_updated = Signal(int)

    def __init__(self, frame_source: Callable[[], Optional[QImage]],
                 engine_path: Path = DEFAULT_ENGINE,
                 target_fps: int = DEFAULT_TARGET_FPS, parent=None):
        super().__init__(parent)
        self._frame_source = frame_source
        self._engine_path = engine_path
        self._period = 1.0 / max(1, target_fps)
        self._running = False

    def start(self, *args, **kwargs):
        # Armé côté appelant (même raison que CameraThread : un stop() arrivant
        # avant le démarrage effectif serait écrasé).
        self._running = True
        super().start(*args, **kwargs)

    def stop_detection(self):
        self._running = False

    def run(self):
        try:
            model = YoloTRT(self._engine_path)
        except Exception as e:
            self.error_occurred.emit(str(e))
            return

        count, t_fps = 0, time.monotonic()
        try:
            while self._running:
                t0 = time.monotonic()
                rgb = qimage_to_rgb(self._frame_source())
                if rgb is not None:
                    try:
                        h, w = rgb.shape[:2]
                        self.detections_ready.emit(model.infer(rgb), w, h)
                    except Exception as e:
                        self.error_occurred.emit(f"Inférence : {e}")
                        break
                    count += 1
                    now = time.monotonic()
                    if now - t_fps >= 1.0:
                        self.fps_updated.emit(count)
                        count, t_fps = 0, now
                # cadence : on ne suit pas les 30fps de la caméra
                sleep = self._period - (time.monotonic() - t0)
                if sleep > 0:
                    time.sleep(sleep)
        finally:
            model.close()
