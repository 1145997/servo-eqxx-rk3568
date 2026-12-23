"""Module caméra pour hexapod — backend Jetson (nvarguscamerasrc / Argus).

_Dernière mise à jour : 2026-08-23_

Pilote les 2 caméras CSI Arducam B034201 (IMX219) de la Jetson Orin Nano via
GStreamer/Argus. Remplace l'ancien backend `rpicam-vid`, qui était RPi5-only.

Pipeline construit par caméra (`_run_argus`) :

    nvarguscamerasrc sensor-id=N
      ! video/x-raw(memory:NVMM),width=W,height=H,framerate=F/1
      ! tee ─┬─ queue ! nvvidconv ! BGRx ! videoconvert ! RGB
             │        ! appsink max-buffers=2 drop=true    # GUI/vision (QImage)
             └─ queue ! nvvidconv ! I420 ! videorate 20/1
                      ! x264enc zerolatency ! h264parse
                      ! appsink                            # flux réseau (NAL)

La branche H.264 (PLAN_H264.md étape 1) n'est construite que si un sink a été
posé via `set_h264_sink()` avant `start()` — sans elle le pipeline reste
linéaire, sans tee. Le codec H.264 est À ÉTAT (chaque image dépend des
précédentes) : impossible d'encoder par client comme le MJPEG. UN SEUL x264enc
tourne ici, et les clients s'abonnent au même train de NAL Annex-B via
`CameraController.add_h264_listener()`.

Architecture : **un CameraThread par capteur**, les deux tournant en parallèle
(validé sur robot : capture simultanée des 2 caméras sans perte ni warning).
`CameraController` pilote l'ensemble et reste l'API haut niveau de la GUI.

Chaque thread émet ses propres signaux — pas de `cam_id` dans `frame_ready` :
le consommateur connecte le thread qu'il veut à son canvas, ce qui évite un
niveau de routage inutile. Pour le module vision, `get_current_frame(sensor_id)`
donne un accès thread-safe à la dernière frame de la caméra voulue.

Modes capteur IMX219 exposés par Argus (relevés sur ces caméras) :
    3280x2464@21   3280x1848@28   1920x1080@30   1640x1232@30   1280x720@60

Prérequis (déjà satisfaits sur cette Jetson, cf. TODO.md section Caméra) :
overlay device-tree "Camera IMX219 Dual" appliqué + `nvargus-daemon` actif.
"""

import threading
import time
import traceback
from enum import Enum, auto
from typing import Callable, Optional, Sequence

from PySide6.QtCore import QThread, Signal, QMutex, QMutexLocker
from PySide6.QtGui import QImage

try:
    import cv2
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False

try:
    import gi
    gi.require_version("Gst", "1.0")
    gi.require_version("GstApp", "1.0")
    from gi.repository import Gst, GstApp, GLib
    Gst.init(None)
    HAS_GST = True
except (ImportError, ValueError):
    HAS_GST = False


class CameraMode(Enum):
    CSI = auto()       # nvarguscamerasrc (caméras CSI IMX219 — nominal sur Jetson)
    OPENCV = auto()    # cv2.VideoCapture (webcam USB / poste de dev sans CSI)
    AUTO = auto()      # CSI si Argus dispo, sinon OpenCV


# Défauts : 640x360@30. Mesuré sur cette Jetson (2 flux, chemin d'affichage
# complet QImage → QPixmap → rescale) :
#     1280x720 = 101% d'un cœur   |   640x360 = 65%
# À 1280x720 le thread principal Qt était saturé à lui seul → micro-freezes
# périodiques de l'interface (constaté). 640x360 suffit largement pour les
# vignettes de la GUI, et correspond à l'entrée 640 de YOLO (aucun gâchis).
# Leviers si besoin de plus : baisser DEFAULT_FPS (coût ~proportionnel), ou
# passer le rescale du canvas en FastTransformation (-11 points).
DEFAULT_WIDTH = 640
DEFAULT_HEIGHT = 360
DEFAULT_FPS = 30

# Sans image pendant ce délai, le pipeline Argus est considéré mort et relancé.
# 5 s : bien au-delà d'un hoquet à 30 i/s ou d'une première image lente au
# démarrage, assez court pour que le gel reste une gêne passagère.
STALL_TIMEOUT_S = 5.0

# Balance des blancs Argus (propriété `wbmode` de nvarguscamerasrc) :
#   0=off 1=auto 2=incandescent 3=fluorescent 4=warm-fluo 5=daylight
#   6=cloudy 7=twilight 8=shade 9=manual
# L'AUTO (1) donne une forte dominante MAGENTA avec ces modules IMX219 tiers
# (ISP NVIDIA non calibré pour eux) : mesuré R=127 G=90 B=128, plafond blanc
# rendu violet. Comparaison des modes sur scène neutre (écart max/min des
# moyennes RVB, 1.00 = neutre) : mode 3 = 1.20, auto = 1.43, les autres ≥ 1.69.
# → 3 par défaut, et c'est vérifié visuellement (blanc redevenu blanc).
# Reste dépendant de l'éclairage : à ajuster si la scène change franchement.
# Fix propre à terme : fichier de tuning ISP Arducam dans
# /var/nvidia/nvcam/settings/camera_overrides.isp
DEFAULT_WB_MODE = 3

# ── Encodeur H.264 partagé (PLAN_H264.md étape 1) ──
# Pas de NVENC sur l'Orin Nano (vérifié : seul nvjpegenc existe) → x264
# logiciel. Le débit d'images est abaissé à 20 i/s par videorate (décision :
# on ne descend PAS sous 20), indépendamment des 30 i/s de la capture GUI.
#
# Réglage qualité (2026-08-24) : la première mise au point (1000 kbit/s +
# ultrafast) donnait une image jugée pixelisée face au MJPEG q75 — normal :
# 6 Ko/image contre 38, préréglage sans dé-blocage, scène nocturne bruitée
# incompressible. Remède : veryfast (dé-blocage + CABAC de retour → profil
# HIGH, décodé par toute la chaîne — MediaCodec, WebCodecs, decodebin,
# vérifié) et 2000 kbit/s. On reste 3× sous le MJPEG (6,1 Mbit/s) et à ~25 %
# du lien AP terrain. Coût CPU mesuré sur la Jetson : cf. PLAN_H264.md.
H264_FPS = 20
H264_BITRATE_KBPS = 2000
H264_KEY_INT_MAX = 40        # une image clé (IDR) toutes les 2 s à 20 i/s
H264_PRESET = "veryfast"


def has_argus() -> bool:
    """True si l'élément GStreamer nvarguscamerasrc est disponible."""
    return HAS_GST and Gst.ElementFactory.find("nvarguscamerasrc") is not None


def _contient_idr(au: bytes) -> bool:
    """Un NAL IDR (type 5) quelque part dans l'access unit Annex-B ?
    (L'émulation prevention de H.264 garantit qu'aucun faux start code
    n'apparaît dans le corps des NAL.)"""
    i = 0
    while True:
        j = au.find(b"\x00\x00\x01", i)
        if j < 0 or j + 3 >= len(au):
            return False
        if (au[j + 3] & 0x1F) == 5:
            return True
        i = j + 3


def has_h264_encoder() -> bool:
    """True si la branche H.264 est constructible. x264enc (gst-plugins-ugly)
    et h264parse (-bad) peuvent manquer sur un poste de dev : la caméra doit
    continuer à fonctionner sans eux, juste sans flux H.264."""
    return HAS_GST and all(
        Gst.ElementFactory.find(e) is not None
        for e in ("x264enc", "h264parse"))


def detect_csi_sensors() -> list[int]:
    """Liste des sensor-id Argus utilisables, déduite des devices V4L2 CSI.

    On compte les /dev/videoN dont le nom capteur contient "imx" (les IMX219
    apparaissent comme `vi-output, imx219 10-0010`) et on renvoie 0..N-1 :
    Argus numérote ses capteurs indépendamment de l'index /dev/videoN, mais
    dans l'ordre des ports CSI — vérifié sur cette carte (2 capteurs → 0 et 1).
    """
    from pathlib import Path

    count = 0
    for name_file in sorted(Path("/sys/class/video4linux").glob("video*/name")):
        try:
            if "imx" in name_file.read_text().lower():
                count += 1
        except OSError:
            continue
    return list(range(count))


def detect_best_mode() -> CameraMode:
    """Détecte le meilleur mode disponible."""
    if has_argus() and detect_csi_sensors():
        return CameraMode.CSI
    if HAS_CV2:
        return CameraMode.OPENCV
    return CameraMode.CSI  # On essaie quand même (l'erreur remontera au widget)


class CameraThread(QThread):
    """Thread de capture d'UNE caméra, émettant des QImage RGB888."""

    frame_ready = Signal(QImage)    # Nouvelle frame disponible
    fps_updated = Signal(int)       # FPS réel mis à jour (1x/s)
    error_occurred = Signal(str)    # Erreur
    started_capture = Signal(str)   # Capture démarrée (description)
    stopped_capture = Signal()

    def __init__(self, sensor_id: int = 0, parent=None):
        super().__init__(parent)
        self._sensor_id = sensor_id
        self._mode = CameraMode.AUTO
        self._width = DEFAULT_WIDTH
        self._height = DEFAULT_HEIGHT
        self._fps = DEFAULT_FPS
        self._wb_mode = DEFAULT_WB_MODE
        self._running = False

        # Frame courante protégée par mutex (pour accès externe / module vision)
        self._frame_mutex = QMutex()
        self._current_frame: Optional[QImage] = None

        self._actual_fps = 0

        # Consommateur du flux H.264 (posé par le contrôleur avant start()).
        self._h264_sink: Optional[Callable[[bytes, bool], None]] = None

    # ── Configuration ──

    def configure(self, mode: CameraMode = CameraMode.AUTO,
                  width: int = DEFAULT_WIDTH, height: int = DEFAULT_HEIGHT,
                  fps: int = DEFAULT_FPS, wb_mode: int = DEFAULT_WB_MODE):
        self._mode = mode
        self._width = width
        self._height = height
        self._fps = fps
        self._wb_mode = wb_mode

    def set_h264_sink(self, cb: Callable[[bytes, bool], None]):
        """Branche le consommateur du flux H.264 — à poser AVANT start(), la
        branche d'encodage n'étant construite que si un sink est présent.

        cb(data, keyframe) reçoit chaque access unit Annex-B depuis le thread
        streaming GStreamer : recopier/enfiler et rendre la main tout de
        suite. Un cb lent fait jeter des frames BRUTES par la queue leaky
        (anodin) ; le flux encodé, lui, n'est jamais tronqué (codec à état).
        """
        self._h264_sink = cb

    @property
    def sensor_id(self) -> int:
        return self._sensor_id

    @property
    def actual_fps(self) -> int:
        return self._actual_fps

    def get_current_frame(self) -> Optional[QImage]:
        """Récupère la frame courante (thread-safe). Pour le module vision."""
        locker = QMutexLocker(self._frame_mutex)
        if self._current_frame and not self._current_frame.isNull():
            return self._current_frame.copy()
        return None

    # ── Contrôle ──

    def start(self, *args, **kwargs):
        # _running est armé ICI (thread appelant) et non dans run() : sinon un
        # stop_capture() arrivant avant que run() ne démarre serait écrasé par
        # `self._running = True`, et la capture tournerait indéfiniment.
        self._running = True
        super().start(*args, **kwargs)

    def stop_capture(self):
        self._running = False

    # ── Thread principal ──

    def run(self):
        mode = self._mode
        if mode == CameraMode.AUTO:
            mode = detect_best_mode()

        if mode == CameraMode.CSI and HAS_GST:
            self._run_argus()
        elif HAS_CV2:
            self._run_opencv()
        else:
            self.error_occurred.emit("Ni GStreamer/Argus ni OpenCV disponible")

        self.stopped_capture.emit()

    # ── Capture CSI via Argus ──

    def _run_argus(self):
        """Capture d'une caméra CSI via nvarguscamerasrc → appsink RGB,
        plus la branche d'encodage H.264 partagée si un sink est posé."""
        h264 = self._h264_sink is not None and has_h264_encoder()

        gst_desc = (
            f"nvarguscamerasrc sensor-id={self._sensor_id} wbmode={self._wb_mode} ! "
            f"video/x-raw(memory:NVMM),width={self._width},height={self._height},"
            f"framerate={self._fps}/1 ! "
        )
        # Queues LEAKY sur les deux branches du tee : une branche calée ne
        # doit jamais bloquer l'autre (le tee pousse dans les deux), et les
        # buffers NVMM doivent être relâchés vite (pool Argus limité). Jeter
        # une frame BRUTE en amont de l'encodeur est sans conséquence.
        if h264:
            gst_desc += "tee name=t ! queue max-size-buffers=2 leaky=downstream ! "
        gst_desc += (
            f"nvvidconv ! video/x-raw,format=BGRx ! "
            f"videoconvert ! video/x-raw,format=RGB ! "
            f"appsink name=sink emit-signals=true max-buffers=2 drop=true sync=false"
        )
        if h264:
            # SPS/PPS répétés devant chaque IDR (config-interval=-1) : un
            # client tardif attend keyframe=True (≤ 2 s) et décode à partir
            # de là — cf. PLAN_H264.md « client tardif ».
            gst_desc += (
                f" t. ! queue max-size-buffers=2 leaky=downstream ! "
                f"nvvidconv ! video/x-raw,format=I420 ! "
                f"videorate drop-only=true ! video/x-raw,framerate={H264_FPS}/1 ! "
                # scenecut=0 : veryfast RÉACTIVE la détection de changement
                # de scène (ultrafast l'avait éteinte), et sur une scène
                # bruitée/mobile elle déclenche des IDR en rafale — constaté
                # 1 clé toutes les 4 images au lieu de 40, budget ruiné. Le
                # contrat clients (attente de clé ≤ 2 s) repose sur des IDR
                # strictement périodiques : on la coupe.
                f"x264enc tune=zerolatency speed-preset={H264_PRESET} "
                f"bitrate={H264_BITRATE_KBPS} key-int-max={H264_KEY_INT_MAX} "
                f"option-string=scenecut=0 byte-stream=true ! "
                f"h264parse config-interval=-1 ! "
                f"video/x-h264,stream-format=byte-stream,alignment=au ! "
                f"appsink name=h264sink emit-signals=true max-buffers=8 sync=false"
            )

        try:
            pipeline = Gst.parse_launch(gst_desc)
        except GLib.Error as e:
            self.error_occurred.emit(f"Erreur pipeline GStreamer : {e.message}")
            return

        sink = pipeline.get_by_name("sink")
        if sink is None:
            self.error_occurred.emit("appsink introuvable dans le pipeline")
            return

        if h264:
            pipeline.get_by_name("h264sink").connect(
                "new-sample", self._on_h264_sample)

        if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            pipeline.set_state(Gst.State.NULL)
            self.error_occurred.emit(
                f"Caméra {self._sensor_id} : démarrage impossible "
                f"(capteur absent, déjà utilisé, ou nvargus-daemon KO)"
            )
            return

        desc = f"CSI{self._sensor_id} {self._width}x{self._height}@{self._fps}fps"
        if h264:
            desc += " +H264"
        self.started_capture.emit(desc)

        frame_count = 0
        fps_time = time.monotonic()
        dernier_sample = time.monotonic()

        while self._running:
            sample = sink.try_pull_sample(Gst.SECOND // 10)  # timeout 100ms
            if sample is None:
                # nvargus-daemon peut mourir ou être redémarré sous le pipeline
                # (« SCF: Error 0x00000004: CC has already been disposed »).
                # try_pull_sample rend alors None indéfiniment, SANS erreur ni
                # message de bus : la boucle tournait à vide et `_current_frame`
                # restait la dernière image, servie telle quelle aux clients —
                # le flux paraissait figé alors que tout semblait sain (constaté
                # 2026-08-22 : 80 images reçues en 4 s, une seule distincte).
                # Même règle que le lien série : ça se répare tout seul.
                if time.monotonic() - dernier_sample > STALL_TIMEOUT_S:
                    self.error_occurred.emit(
                        f"Caméra {self._sensor_id} figée "
                        f"({STALL_TIMEOUT_S:.0f}s sans image) : relance du pipeline")
                    pipeline.set_state(Gst.State.NULL)
                    time.sleep(1.0)
                    pipeline.set_state(Gst.State.PLAYING)
                    dernier_sample = time.monotonic()
                continue
            dernier_sample = time.monotonic()

            buf = sample.get_buffer()
            struct = sample.get_caps().get_structure(0)
            width = struct.get_value("width")
            height = struct.get_value("height")

            ok, map_info = buf.map(Gst.MapFlags.READ)
            if not ok:
                continue

            # copy() obligatoire : map_info est libéré juste après
            qimg = QImage(
                map_info.data, width, height,
                width * 3,
                QImage.Format.Format_RGB888,
            ).copy()

            buf.unmap(map_info)

            with QMutexLocker(self._frame_mutex):
                self._current_frame = qimg
            self.frame_ready.emit(qimg)

            frame_count += 1
            now = time.monotonic()
            if now - fps_time >= 1.0:
                self._actual_fps = frame_count
                self.fps_updated.emit(frame_count)
                frame_count = 0
                fps_time = now

        pipeline.set_state(Gst.State.NULL)

    def _on_h264_sample(self, sink):
        """Callback appsink de la branche H.264 (thread streaming GStreamer).

        Chaque sample est une access unit Annex-B complète (alignment=au) ;
        keyframe = buffer sans flag DELTA_UNIT (IDR, précédée de SPS/PPS
        grâce à config-interval=-1)."""
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        buf = sample.get_buffer()
        ok, map_info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        data = bytes(map_info.data)
        buf.unmap(map_info)
        # keyframe déduit du CONTENU (un NAL IDR type 5 dans l'AU) et non du
        # flag DELTA_UNIT : avec des IDR rapprochées, le flag ressortait
        # décalé d'une AU après h264parse (une delta marquée clé — constaté
        # au réglage veryfast, tête de connexion sans SPS). L'invariant « la
        # première frame livrée est décodable » ne doit dépendre que du flux.
        keyframe = _contient_idr(data)
        try:
            self._h264_sink(data, keyframe)
        except Exception:
            # Un consommateur cassé ne doit pas tuer la capture : quoi qu'il
            # arrive on rend FlowReturn.OK au pipeline.
            traceback.print_exc()
        return Gst.FlowReturn.OK

    # ── OpenCV fallback (webcam USB / poste sans CSI) ──

    def _run_opencv(self):
        if not HAS_CV2:
            self.error_occurred.emit("OpenCV non disponible")
            return

        cap = cv2.VideoCapture(self._sensor_id)
        if not cap.isOpened():
            self.error_occurred.emit(f"Aucune caméra OpenCV sur l'index {self._sensor_id}")
            return

        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self._width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self._height)
        cap.set(cv2.CAP_PROP_FPS, self._fps)

        actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        self.started_capture.emit(f"OpenCV{self._sensor_id} {actual_w}x{actual_h}")

        frame_count = 0
        fps_time = time.monotonic()

        while self._running:
            ret, frame = cap.read()
            if not ret:
                time.sleep(0.01)
                continue

            frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            h, w, ch = frame_rgb.shape
            qimg = QImage(
                frame_rgb.data, w, h, ch * w,
                QImage.Format.Format_RGB888,
            ).copy()

            with QMutexLocker(self._frame_mutex):
                self._current_frame = qimg
            self.frame_ready.emit(qimg)

            frame_count += 1
            now = time.monotonic()
            if now - fps_time >= 1.0:
                self._actual_fps = frame_count
                self.fps_updated.emit(frame_count)
                frame_count = 0
                fps_time = now

        cap.release()


class CameraController:
    """Interface haut niveau — pilote 1..N caméras, utilisable depuis la GUI."""

    def __init__(self):
        self._threads: list[CameraThread] = []
        # Threads dont l'arrêt a dépassé le timeout. On GARDE une référence :
        # détruire un QThread encore en cours fait planter le process
        # ("QThread: Destroyed while thread is still running" → core dump).
        # Ils se termineront seuls ; on les oublie une fois finis.
        self._stopping: list[CameraThread] = []
        self._is_active = False
        # Abonnés au flux H.264 — portés par le CONTRÔLEUR et non le thread :
        # les threads sont recréés à chaque start() (POST /camera), les
        # abonnements doivent survivre au redémarrage de la caméra.
        self._h264_listeners: list[Callable[[bytes, bool], None]] = []
        self._h264_lock = threading.Lock()

    @property
    def is_active(self) -> bool:
        return self._is_active and any(t.isRunning() for t in self._threads)

    @property
    def threads(self) -> list[CameraThread]:
        return list(self._threads)

    def start(self, sensor_ids: Optional[Sequence[int]] = None,
              mode: CameraMode = CameraMode.AUTO,
              width: int = DEFAULT_WIDTH, height: int = DEFAULT_HEIGHT,
              fps: int = DEFAULT_FPS,
              wb_mode: int = DEFAULT_WB_MODE) -> list[CameraThread]:
        """Démarre la capture. Retourne les threads (à connecter aux canvas).

        sensor_ids=None → détection auto (toutes les caméras CSI trouvées).
        """
        self.stop()
        # Un démontage Argus encore en cours garde la caméra ouverte : démarrer
        # par-dessus échouerait ("capteur déjà utilisé"). On draine d'abord.
        self.wait_all(timeout_s=15.0)

        if sensor_ids is None:
            sensor_ids = detect_csi_sensors() or [0]

        for sid in sensor_ids:
            thread = CameraThread(sensor_id=sid)
            thread.configure(mode, width, height, fps, wb_mode)
            # Encodeur H.264 partagé sur la caméra 0 uniquement — celle du
            # flux distant et de la détection (cf. main_window/video_widget).
            if sid == 0:
                thread.set_h264_sink(self._dispatch_h264)
            thread.finished.connect(self._on_finished)
            self._threads.append(thread)

        self._is_active = True
        for thread in self._threads:
            thread.start()
        return list(self._threads)

    def stop(self, timeout_s: float = 1.5):
        # On demande l'arrêt à TOUS avant d'attendre : le démontage des sessions
        # Argus se fait alors en parallèle (mesuré : ~0.35s pour 2 caméras,
        # contre ~5s si on arrête et attend caméra par caméra).
        for thread in self._threads:
            if thread.isRunning():
                thread.stop_capture()

        # Attente via time.sleep() et NON QThread.wait() : wait() garde le GIL,
        # or le thread de capture en a besoin pour sortir de sa boucle Python
        # (`while self._running`) → interblocage jusqu'au timeout, observé de
        # façon intermittente (~1 arrêt sur 3, selon que le worker était dans du
        # code C ou Python au moment de l'appel). time.sleep() relâche le GIL,
        # donc le worker peut toujours progresser.
        deadline = time.monotonic() + timeout_s
        for thread in self._threads:
            while thread.isRunning() and time.monotonic() < deadline:
                time.sleep(0.01)
            if thread.isRunning():
                # Ne JAMAIS lâcher la référence d'un thread encore vivant : sa
                # destruction ferait planter le process ("QThread: Destroyed
                # while thread is still running"). On le met de côté.
                self._stopping.append(thread)

        self._threads = []
        self._stopping = [t for t in self._stopping if t.isRunning()]
        self._is_active = False

    def wait_all(self, timeout_s: float = 20.0) -> bool:
        """Attend la fin des démontages en retard. Renvoie True si tout est fini.

        À appeler avant de quitter l'application : un QThread encore vivant au
        moment où Python détruit ses objets fait planter le process. Le
        démontage Argus (`set_state(NULL)`) peut prendre jusqu'à ~20s.
        """
        deadline = time.monotonic() + timeout_s
        while any(t.isRunning() for t in self._stopping) and time.monotonic() < deadline:
            time.sleep(0.05)
        self._stopping = [t for t in self._stopping if t.isRunning()]
        return not self._stopping

    def get_current_frame(self, sensor_id: int = 0) -> Optional[QImage]:
        """Pour le module vision : dernière frame de la caméra demandée."""
        for thread in self._threads:
            if thread.sensor_id == sensor_id:
                return thread.get_current_frame()
        return None

    # ── Flux H.264 partagé (PLAN_H264.md étape 1) ──

    def add_h264_listener(self, cb: Callable[[bytes, bool], None]):
        """Abonne cb(data, keyframe) au train de NAL de la caméra 0 : une
        access unit Annex-B par appel, keyframe=True pour les IDR (précédées
        de SPS/PPS). Un abonné tardif ignore tout jusqu'à sa première
        keyframe (≤ 2 s) puis décode à partir de là.

        cb est appelé depuis le thread streaming GStreamer : enfiler et
        rendre la main, ne jamais bloquer."""
        with self._h264_lock:
            self._h264_listeners.append(cb)

    def remove_h264_listener(self, cb: Callable[[bytes, bool], None]):
        with self._h264_lock:
            if cb in self._h264_listeners:
                self._h264_listeners.remove(cb)

    def _dispatch_h264(self, data: bytes, keyframe: bool):
        with self._h264_lock:
            listeners = list(self._h264_listeners)
        for cb in listeners:
            cb(data, keyframe)

    def _on_finished(self):
        if not any(t.isRunning() for t in self._threads):
            self._is_active = False
