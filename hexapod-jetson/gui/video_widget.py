"""Widget vidéo — flux des caméras CSI (Jetson/Argus) avec overlay FPS.

_Dernière mise à jour : 2026-08-18_

Affiche le flux d'**une seule** caméra CSI (Arducam B034201 / IMX219), le
capteur 0 — celui sur lequel tourne la détection. Le backend est
`gui/camera.py` (nvarguscamerasrc) ; l'ancien backend rpicam-vid RPi5-only a
été remplacé, donc la caméra est réactivée (`CAMERA_ENABLED = True`).
"""

from PySide6.QtWidgets import QWidget, QGroupBox, QVBoxLayout, QHBoxLayout, QPushButton
from PySide6.QtCore import Qt, QRectF, Slot, Signal
from PySide6.QtGui import QPainter, QColor, QFont, QPixmap, QImage

from .theme import (
    COL_SURFACE, COL_OVERLAY, COL_SUBTEXT, COL_BLUE, COL_GREEN, COL_RED,
    COL_FRAME_BG,
)
from .camera import CameraController, CameraMode
from .detector import DetectorThread, Detection


CAMERA_ENABLED = True  # Backend Jetson (nvarguscamerasrc) opérationnel


class VideoWidget(QGroupBox):
    """Zone vidéo avec contrôle caméra intégré."""

    fpv_requested = Signal()  # Demande de passage en mode FPV
    # (détections, largeur, hauteur) — relayé depuis le thread d'inférence pour
    # les consommateurs hors widget (suivi de cible).
    detections_ready = Signal(list, int, int)
    # Homme-mort du suivi : True tant que le bouton est MAINTENU enfoncé.
    follow_hold = Signal(bool)

    def __init__(self, parent=None):
        super().__init__("Caméra", parent)
        self.setProperty("raised", True)

        layout = QVBoxLayout(self)
        layout.setSpacing(4)

        # Une seule caméra : le capteur 0, celui sur lequel tourne la détection.
        # (Décision 2026-08-18 : stéréo abandonné. Le second flux Argus coûtait
        # un pipeline complet + son rendu Qt dans le thread principal, déjà le
        # goulot d'étranglement de la GUI, pour une image qu'on n'exploitait pas.)
        self._sensor_ids = [0]
        self._canvas = _VideoCanvas()
        layout.addWidget(self._canvas, stretch=1)

        # Barre de contrôle
        bar = QHBoxLayout()
        bar.setSpacing(10)

        self._btn_toggle = QPushButton("Démarrer")
        self._btn_toggle.setCheckable(True)
        self._btn_toggle.clicked.connect(self._on_toggle)
        bar.addWidget(self._btn_toggle)

        self._btn_mode = QPushButton("Auto")
        self._btn_mode.setToolTip("Cliquer pour changer : Auto → CSI (Argus) → OpenCV")
        self._btn_mode.clicked.connect(self._cycle_mode)
        bar.addWidget(self._btn_mode)

        # Détection YOLO — sur la caméra 0 uniquement (l'inférence a son propre
        # thread, cf. detector.py : surtout pas dans le thread Qt principal).
        self._btn_detect = QPushButton("Détection")
        self._btn_detect.setCheckable(True)
        self._btn_detect.setToolTip("Détection d'objets YOLOv8n (TensorRT) sur la caméra 0")
        self._btn_detect.setEnabled(False)   # nécessite la caméra active
        self._btn_detect.clicked.connect(self._on_toggle_detect)
        bar.addWidget(self._btn_detect)

        # Homme-mort du suivi : le robot ne bouge QUE tant que ce bouton est
        # maintenu. Volontairement NON checkable — un interrupteur laisserait le
        # robot suivre sans surveillance, ce qui n'est pas acceptable pour un
        # déplacement autonome. Le relâchement (y compris si la souris quitte le
        # bouton) coupe immédiatement.
        self._btn_follow = QPushButton("SUIVI (maintenir)")
        self._btn_follow.setToolTip(
            "Maintenir pour que le robot suive la cible. Relâcher = arrêt immédiat.")
        self._btn_follow.setEnabled(False)      # nécessite la détection active
        self._btn_follow.pressed.connect(lambda: self.follow_hold.emit(True))
        self._btn_follow.released.connect(lambda: self.follow_hold.emit(False))
        bar.addWidget(self._btn_follow)

        bar.addStretch()

        # Bouton FPV (desactive tant que la camera n'est pas active)
        self._btn_fpv = QPushButton("FPV Mode")
        self._btn_fpv.setToolTip("Passer en vue immersive (camera plein cadre + controles en overlay)")
        self._btn_fpv.setEnabled(False)
        self._btn_fpv.clicked.connect(self.fpv_requested.emit)
        bar.addWidget(self._btn_fpv)

        layout.addLayout(bar)

        self._camera = CameraController() if CAMERA_ENABLED else None
        self._detector: DetectorThread | None = None
        self._selected_mode = CameraMode.AUTO
        self._mode_cycle = [CameraMode.AUTO, CameraMode.CSI, CameraMode.OPENCV]
        self._mode_idx = 0

        if not CAMERA_ENABLED:
            self._canvas.set_status("Caméra désactivée")
            self._btn_toggle.setEnabled(False)
            self._btn_mode.setEnabled(False)

    # ── API publique ──

    def set_frame(self, image: QImage):
        """Afficher une frame (utilisable aussi sans caméra interne)."""
        self._canvas.set_frame(image)

    def clear_frame(self):
        self._canvas.clear_frame()

    def start_camera(self, mode: CameraMode = CameraMode.AUTO):
        """Démarre la caméra. No-op tant que CAMERA_ENABLED=False."""
        if not CAMERA_ENABLED or self._camera is None:
            return
        self._selected_mode = mode
        threads = self._camera.start(self._sensor_ids, mode)
        for thread in threads:
            thread.frame_ready.connect(self._canvas.set_frame)
            thread.fps_updated.connect(self._canvas.set_fps)
            thread.started_capture.connect(self._canvas.set_status)
            thread.error_occurred.connect(self._on_camera_error)
        if threads:
            threads[0].stopped_capture.connect(self._on_camera_stopped)
        self._btn_toggle.setChecked(True)
        self._btn_toggle.setText("Arrêter")
        self._btn_fpv.setEnabled(True)
        self._btn_detect.setEnabled(True)

    # ── Détection YOLO ──

    @Slot(bool)
    def _on_toggle_detect(self, checked: bool):
        if checked:
            self.start_detection()
        else:
            self.stop_detection()

    def start_detection(self):
        """Lance l'inférence sur la caméra 0 (thread dédié)."""
        if self._camera is None or self._detector is not None:
            return
        self._detector = DetectorThread(
            frame_source=lambda: self._camera.get_current_frame(0))
        self._detector.detections_ready.connect(self._on_detections)
        self._detector.error_occurred.connect(self._on_detect_error)
        self._detector.start()
        self._btn_detect.setChecked(True)
        self._btn_follow.setEnabled(True)

    def stop_detection(self):
        if self._detector is None:
            return
        self._detector.stop_detection()
        self._detector.wait(3000)
        self._detector = None
        self._canvas.set_detections([])
        self._btn_detect.setChecked(False)
        # Plus de détections -> plus de suivi possible : on désarme et on
        # notifie (sinon un homme-mort resterait "armé" sans source).
        self._btn_follow.setEnabled(False)
        self.follow_hold.emit(False)

    @Slot(list, int, int)
    def _on_detections(self, dets: list, w: int, h: int):
        # Affichage + réémission pour les consommateurs externes (le follower,
        # branché dans main_window, qui a besoin de la taille de l'image).
        self._canvas.set_detections(dets)
        self.detections_ready.emit(dets, w, h)

    @Slot(str)
    def _on_detect_error(self, msg: str):
        # Erreur d'inférence (moteur absent, etc.) : on coupe proprement et on
        # affiche la cause plutôt que de laisser un bouton coché sans effet.
        self._canvas.set_status(f"Détection : {msg}")
        self.stop_detection()

    def stop_camera(self):
        """Arrête les caméras. No-op tant que CAMERA_ENABLED=False."""
        if not CAMERA_ENABLED or self._camera is None:
            return
        self.stop_detection()        # la détection lit les frames : l'arrêter d'abord
        self._btn_detect.setEnabled(False)
        self._camera.stop()
        self._canvas.clear_frame()
        self._canvas.set_fps(0)
        self._canvas.set_status("")
        self._btn_toggle.setChecked(False)
        self._btn_toggle.setText("Démarrer")
        self._btn_fpv.setEnabled(False)

    def set_follow_indicator(self, armed: bool):
        """Reflète visuellement l'état de l'homme-mort, quelle qu'en soit la source.

        Le bouton est non-checkable (un homme-mort ne se verrouille pas), donc
        maintenir L2 sur la manette ne changeait pas son apparence : l'utilisateur
        n'avait aucun retour. setDown() affiche l'état "enfoncé" sans toucher à la
        sémantique du bouton — et n'émet aucun signal, donc pas de boucle avec
        pressed/released.
        """
        self._btn_follow.setDown(armed)

    def shutdown(self):
        """Arrêt définitif (fermeture de l'app) : attend les démontages Argus.

        Nécessaire car détruire un QThread encore vivant fait planter le
        process, et `set_state(NULL)` d'Argus peut traîner (cf. camera.py).
        """
        if self._camera is None:
            return
        self.stop_camera()
        self._camera.wait_all()

    def get_current_frame(self, sensor_id: int = 0) -> QImage | None:
        """Pour le module vision : dernière frame de la caméra demandée."""
        if not CAMERA_ENABLED or self._camera is None:
            return None
        return self._camera.get_current_frame(sensor_id)

    def add_h264_listener(self, cb):
        """Relais vers le flux H.264 partagé (cf. camera.py, PLAN_H264)."""
        if self._camera is not None:
            self._camera.add_h264_listener(cb)

    def remove_h264_listener(self, cb):
        if self._camera is not None:
            self._camera.remove_h264_listener(cb)

    @property
    def is_active(self) -> bool:
        return CAMERA_ENABLED and self._camera is not None and self._camera.is_active

    # ── Slots privés ──

    @Slot(bool)
    def _on_toggle(self, checked: bool):
        if checked:
            self.start_camera(self._selected_mode)
        else:
            self.stop_camera()

    @Slot()
    def _cycle_mode(self):
        self._mode_idx = (self._mode_idx + 1) % len(self._mode_cycle)
        mode = self._mode_cycle[self._mode_idx]
        self._selected_mode = mode
        names = {
            CameraMode.AUTO: "Auto",
            CameraMode.CSI: "CSI",
            CameraMode.OPENCV: "OpenCV",
        }
        self._btn_mode.setText(names[mode])

        # Si la caméra tourne, redémarrer avec le nouveau mode
        if self.is_active:
            self.stop_camera()
            self.start_camera(mode)

    @Slot(str)
    def _on_camera_error(self, error: str):
        self._canvas.set_status(f"Erreur : {error}")

    @Slot(str)
    def _on_camera_started(self, desc: str):
        self._canvas.set_status(desc)

    @Slot()
    def _on_camera_stopped(self):
        self._canvas.clear_frame()
        self._canvas.set_fps(0)
        self._canvas.set_status("")
        self._btn_toggle.setChecked(False)
        self._btn_toggle.setText("Démarrer")
        self._btn_fpv.setEnabled(False)


class _VideoCanvas(QWidget):
    """Canvas de rendu vidéo avec overlay FPS et status."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(320, 180)
        self._pixmap: QPixmap | None = None
        self._fps = 0
        self._status = ""
        self._detections: list = []

    def set_frame(self, image: QImage):
        self._pixmap = QPixmap.fromImage(image)
        self.update()

    def set_detections(self, detections: list):
        """Boîtes à incruster (coordonnées de l'image SOURCE, pas du widget)."""
        self._detections = detections
        self.update()

    def clear_frame(self):
        self._pixmap = None
        self.update()

    def set_fps(self, fps: int):
        self._fps = fps
        self.update()

    def set_status(self, status: str):
        self._status = status
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(COL_FRAME_BG))  # meme fond que sous-cadres

        if self._pixmap:
            self._draw_video(p)
        else:
            self._draw_placeholder(p)

        p.end()

    def _draw_video(self, p: QPainter):
        # Frame redimensionnee en gardant le ratio (pas de crop)
        scaled = self._pixmap.scaled(
            self.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        x = (self.width() - scaled.width()) // 2
        y = (self.height() - scaled.height()) // 2
        p.drawPixmap(x, y, scaled)

        if self._detections:
            self._draw_detections(p, x, y, scaled)

        # Overlay FPS (coin haut-gauche)
        if self._fps > 0:
            fps_text = f"{self._fps} FPS"
            p.setFont(QFont("monospace", 11, QFont.Weight.Bold))

            # Fond semi-transparent
            metrics = p.fontMetrics()
            text_w = metrics.horizontalAdvance(fps_text) + 12
            text_h = metrics.height() + 6
            p.fillRect(x + 4, y + 4, text_w, text_h, QColor(0, 0, 0, 160))

            # Texte coloré selon les FPS
            if self._fps >= 50:
                col = QColor(COL_GREEN)
            elif self._fps >= 25:
                col = QColor("#f9e2af")
            else:
                col = QColor(COL_RED)
            p.setPen(col)
            p.drawText(x + 10, y + 4 + metrics.ascent() + 2, fps_text)

        # Status (coin bas-gauche)
        if self._status:
            p.setFont(QFont("sans-serif", 8))
            p.fillRect(x + 4, y + scaled.height() - 22, scaled.width() - 8, 18,
                       QColor(0, 0, 0, 120))
            p.setPen(QColor(COL_SUBTEXT))
            p.drawText(
                QRectF(x + 8, y + scaled.height() - 22, scaled.width() - 16, 18),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                self._status,
            )

    def _draw_detections(self, p: QPainter, ox: int, oy: int, scaled: QPixmap):
        """Incruste les boîtes détectées, remises à l'échelle de l'affichage."""
        # Les Detection sont en coordonnées de l'image source ; l'image affichée
        # est redimensionnée (KeepAspectRatio) et centrée → on applique le même
        # facteur et le même décalage.
        sx = scaled.width() / max(1, self._pixmap.width())
        sy = scaled.height() / max(1, self._pixmap.height())

        p.setFont(QFont("sans-serif", 8, QFont.Weight.Bold))
        metrics = p.fontMetrics()
        for d in self._detections:
            bx, by = ox + d.x1 * sx, oy + d.y1 * sy
            bw, bh = (d.x2 - d.x1) * sx, (d.y2 - d.y1) * sy

            p.setPen(QColor(COL_GREEN))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(bx, by, bw, bh))

            text = f"{d.label} {d.score:.0%}"
            tw = metrics.horizontalAdvance(text) + 6
            th = metrics.height()
            # étiquette au-dessus de la boîte, rabattue dedans si on déborde
            ty = by - th if by - th > oy else by
            p.fillRect(QRectF(bx, ty, tw, th), QColor(0, 0, 0, 170))
            p.setPen(QColor(COL_GREEN))
            p.drawText(QRectF(bx + 3, ty, tw, th),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

    def _draw_placeholder(self, p: QPainter):
        p.setPen(QColor(COL_OVERLAY))
        p.drawRect(4, 4, self.width() - 8, self.height() - 8)

        cx, cy = self.width() // 2, self.height() // 2

        # Icône caméra
        p.setPen(QColor(COL_OVERLAY))
        p.setBrush(QColor(COL_OVERLAY).darker(120))
        p.drawRoundedRect(cx - 30, cy - 20, 60, 40, 6, 6)
        p.drawEllipse(cx - 10, cy - 10, 20, 20)
        p.drawRect(cx + 25, cy - 12, 12, 10)

        p.setPen(QColor(COL_SUBTEXT))
        p.setFont(QFont("sans-serif", 10))
        p.drawText(
            QRectF(0, cy + 30, self.width(), 20),
            Qt.AlignmentFlag.AlignCenter,
            "Caméra arrêtée" if not self._status else self._status,
        )
        p.setFont(QFont("sans-serif", 8))
        p.drawText(
            QRectF(0, cy + 48, self.width(), 16),
            Qt.AlignmentFlag.AlignCenter,
            "Cliquer 'Démarrer' — caméras CSI (Argus)",
        )
