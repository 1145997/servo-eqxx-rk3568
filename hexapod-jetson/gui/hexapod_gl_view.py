"""Vue hexapod 3D rendue en QPainter pur (pas d'OpenGL).

Le nom `hexapod_gl_view` / `HexapodGLView` est conserve pour ne pas casser les
imports (main_window.py). En interne on projette les points 3D vers 2D a la
main et on dessine via QPainter. Pourquoi : QOpenGLWidget sur llvmpipe (RPi5
sans accel V3D exposee a Qt) bloque le main thread a chaque paintGL et cause
du lag de hover/clic sur VNC.

API publique preservee :
    set_all_touch(states)
    set_all_legs(swing, disabled, touch_states)
    set_servo_pulses(pulses)
    set_telemetry(voltage, current, fps, mode, gait, connected)
"""

import math
import os

from PySide6.QtWidgets import QWidget, QGroupBox, QVBoxLayout, QHBoxLayout, QLabel, QFrame
from PySide6.QtCore import Qt, QPoint, QPointF, QTimer, Slot
from PySide6.QtGui import QPainter, QColor, QFont, QPolygonF, QPen, QBrush

# Calibration et mapping GPIO : source de verite unique (servo_calibration.json
# avec fallback hardcode). Voir gui/servo_calibration.py.
from .servo_calibration import (
    LEG_NAMES, SERVO_GPIO, SERVO_CALIB,
    COXA_ATTACH, FEMUR_ATTACH, TIBIA_ATTACH,
    pwm_to_angle as _pwm_to_angle,
)

# Dimensions robot (mm)
COXA_LEN = 43.0
FEMUR_LEN = 80.0
TIBIA_LEN = 134.0

HIP_POS = [
    (-63.0, +83.5, -10.0),
    (-81.5,   0.0, -10.0),
    (-63.0, -83.5, -10.0),
    (+63.0, +83.5, -10.0),
    (+81.5,   0.0, -10.0),
    (+63.0, -83.5, -10.0),
]

BODY_VERTS_2D = [
    (+63.0, +83.5), (+81.5, 0.0), (+63.0, -83.5),
    (-63.0, -83.5), (-81.5, 0.0), (-63.0, +83.5),
]
BODY_THICKNESS = 12.0


def _rad(d):
    return d * math.pi / 180.0


class _Camera:
    """Camera orbitale ortho (yaw autour de Z, pitch autour de X apres yaw)."""
    def __init__(self):
        self.distance = 900.0
        self.yaw = 35.0
        # pitch>0 : vue de dessus-arriere. Avec la formule up = sin(pitch)*y1
        # + cos(pitch)*z, un pitch positif place +Y (avant du robot) EN HAUT
        # de l'ecran et -Y en bas — convention "carte" front=top. Avec pitch
        # negatif c'etait inverse (L1 avant apparaissait sous L3 arriere).
        self.pitch = 25.0
        self.target = [-30.0, 0.0, -40.0]

    def project(self, p, w, h):
        """Retourne (sx, sy, depth). depth : plus grand = plus loin."""
        x = p[0] - self.target[0]
        y = p[1] - self.target[1]
        z = p[2] - self.target[2]

        yr = _rad(self.yaw)
        cy, sy = math.cos(yr), math.sin(yr)
        x1 = cy * x + sy * y
        y1 = -sy * x + cy * y

        pr = _rad(self.pitch)
        cp, sp = math.cos(pr), math.sin(pr)
        depth = cp * y1 - sp * z
        up = sp * y1 + cp * z

        scale = min(w, h) / (self.distance * 0.8)
        sx = w / 2 + x1 * scale
        sy_screen = h / 2 - up * scale
        return (sx, sy_screen, depth)


class HexapodGLView(QWidget):
    """Vue hexapod en QPainter (nom conserve pour compat imports)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(200, 200)
        self.setAutoFillBackground(True)

        self._camera = _Camera()
        self._last_mouse = QPoint()
        self._dragging = False
        self._right_dragging = False

        self._touch = [False] * 6
        self._swing = [False] * 6
        self._joint_angles_target = [None] * 6
        self._joint_angles = [None] * 6
        self._swing_anim = [0.0] * 6

        self._voltage = 0.0
        self._current = 0.0
        self._mode = "standard"
        self._gait = "walk1"
        self._connected = False
        self._blink_state = True

        self._render_fps = 0
        self._render_frame_count = 0
        self._fps_timer = QTimer(self)
        self._fps_timer.timeout.connect(self._update_render_fps)
        self._fps_timer.start(1000)

        self._blink_timer = QTimer(self)
        self._blink_timer.timeout.connect(self._toggle_blink)
        self._blink_timer.start(500)

        # QPainter est leger, on peut remonter a 30Hz sans bloquer la boucle Qt.
        # Override via env var HEXAPOD_GUI_ANIM_MS.
        anim_ms = int(os.environ.get("HEXAPOD_GUI_ANIM_MS", "33"))
        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._animate)
        self._anim_timer.start(anim_ms)

    # ── API publique (change-detection pour eviter update() inutiles) ──

    def set_all_touch(self, states):
        new = list(states[:6])
        while len(new) < 6:
            new.append(False)
        if new == self._touch:
            return
        self._touch = new
        self.update()

    def set_all_legs(self, swing=None, disabled=None, touch_states=None):
        changed = False
        if swing is not None:
            new = list(swing[:6])
            if new != self._swing:
                self._swing = new
                changed = True
        if touch_states is not None:
            new = list(touch_states[:6])
            if new != self._touch:
                self._touch = new
                changed = True
        if changed:
            self.update()

    def set_servo_pulses(self, pulses):
        if len(pulses) != 18:
            return
        changed = False
        for leg in range(6):
            gc, gf, gt = SERVO_GPIO[leg]
            new_target = [
                _pwm_to_angle(pulses[gc], leg, 0),
                _pwm_to_angle(pulses[gf], leg, 1),
                _pwm_to_angle(pulses[gt], leg, 2),
            ]
            if self._joint_angles_target[leg] != new_target:
                self._joint_angles_target[leg] = new_target
                changed = True
            if self._joint_angles[leg] is None:
                self._joint_angles[leg] = list(new_target)
                changed = True
        # Repaint direct sur nouvelle reception : le lerp _animate ajoute
        # juste des frames intermediaires. Sans cet update(), _animate seul
        # ne repeignait pas fiablement les deltas (repro : 3D figee meme
        # quand les sliders test servo bougeaient).
        if changed:
            self.update()

    def set_telemetry(self, voltage=None, current=None, fps=None,
                      mode=None, gait=None, connected=None):
        changed = False
        if voltage is not None and voltage != self._voltage:
            self._voltage = voltage; changed = True
        if current is not None and current != self._current:
            self._current = current; changed = True
        if mode is not None and mode != self._mode:
            self._mode = mode; changed = True
        if gait is not None and gait != self._gait:
            self._gait = gait; changed = True
        if connected is not None and connected != self._connected:
            self._connected = connected; changed = True
        if changed:
            self.update()

    def _update_render_fps(self):
        self._render_fps = self._render_frame_count
        self._render_frame_count = 0

    # ── Animation ──

    def _toggle_blink(self):
        self._blink_state = not self._blink_state
        v_crit = 0.5 < self._voltage < 6.0
        i_crit = self._current > 10.0
        if v_crit or i_crit:
            self.update()

    def _animate(self):
        changed = False
        for i in range(6):
            target = 1.0 if self._swing[i] else 0.0
            diff = target - self._swing_anim[i]
            if abs(diff) > 0.01:
                self._swing_anim[i] += diff * 0.2
                changed = True

        tick_ms = max(1, self._anim_timer.interval())
        LERP = min(1.0, 0.25 * tick_ms / 16.0)
        THRESHOLD = 0.05
        for leg in range(6):
            target = self._joint_angles_target[leg]
            if target is None:
                continue
            current = self._joint_angles[leg]
            if current is None:
                self._joint_angles[leg] = list(target)
                changed = True
                continue
            for j in range(3):
                diff = target[j] - current[j]
                if abs(diff) > THRESHOLD:
                    current[j] += diff * LERP
                    changed = True
                elif current[j] != target[j]:
                    current[j] = target[j]
                    changed = True
        if changed:
            self.update()

    # ── Geometrie des pattes (identique a l'ancienne version OpenGL) ──

    def _leg_joints(self, leg_id):
        hx, hy, hz = HIP_POS[leg_id]
        right = leg_id > 2
        angles = self._joint_angles[leg_id]
        if angles:
            coxa_deg, femur_deg, tibia_deg = angles
        else:
            coxa_deg, femur_deg, tibia_deg = COXA_ATTACH[leg_id], FEMUR_ATTACH, TIBIA_ATTACH

        hip_angle = math.atan2(hy, hx)
        coxa_rad = _rad(coxa_deg)
        direction = (hip_angle + coxa_rad) if right else (hip_angle - coxa_rad)

        cx = hx + COXA_LEN * math.cos(direction)
        cy = hy + COXA_LEN * math.sin(direction)
        cz = hz

        fem_rad = _rad(femur_deg)
        fx = cx + FEMUR_LEN * math.cos(fem_rad) * math.cos(direction)
        fy = cy + FEMUR_LEN * math.cos(fem_rad) * math.sin(direction)
        fz = cz + FEMUR_LEN * math.sin(fem_rad)

        tib_rad = _rad(tibia_deg)
        tib_abs = fem_rad - (math.pi - tib_rad)
        tx = fx + TIBIA_LEN * math.cos(tib_abs) * math.cos(direction)
        ty = fy + TIBIA_LEN * math.cos(tib_abs) * math.sin(direction)
        tz = fz + TIBIA_LEN * math.sin(tib_abs)

        return [(hx, hy, hz), (cx, cy, cz), (fx, fy, fz), (tx, ty, tz)]

    # ── Rendu QPainter ──

    def paintEvent(self, event):
        self._render_frame_count += 1
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        # Fond
        p.fillRect(0, 0, w, h, QColor(5, 10, 20))

        cam = self._camera

        # Grille au sol
        self._draw_grid(p, w, h, cam)

        # Corps + pattes (tri en profondeur par composant)
        self._draw_robot(p, w, h, cam)

        # Overlay 2D (titre, telemetrie, labels pattes)
        self._draw_overlay(p, w, h, cam)
        p.end()

    def _draw_grid(self, p: QPainter, w: int, h: int, cam: _Camera):
        pen = QPen(QColor(20, 50, 85), 1)
        p.setPen(pen)
        z = -95
        size = 300
        step = 50
        # Lignes Y
        for x in range(-size, size + 1, step):
            a = cam.project((x, -size, z), w, h)
            b = cam.project((x, +size, z), w, h)
            p.drawLine(QPointF(a[0], a[1]), QPointF(b[0], b[1]))
        # Lignes X
        for y in range(-size, size + 1, step):
            a = cam.project((-size, y, z), w, h)
            b = cam.project((+size, y, z), w, h)
            p.drawLine(QPointF(a[0], a[1]), QPointF(b[0], b[1]))

    def _draw_robot(self, p: QPainter, w: int, h: int, cam: _Camera):
        # On collecte tous les primitives avec leur depth (centroide), puis on
        # trie back-to-front pour un rendu correct sans Z-buffer.
        items = []  # (depth, drawer_fn)

        # Corps : hexagone (face superieure) + ombre (face inferieure)
        body_top = [cam.project((x, y, 0.0), w, h) for (x, y) in BODY_VERTS_2D]
        body_bot = [cam.project((x, y, -BODY_THICKNESS), w, h) for (x, y) in BODY_VERTS_2D]
        body_depth = sum(pt[2] for pt in body_top) / len(body_top)

        def draw_body():
            # Cotes (quads)
            n = len(body_top)
            for i in range(n):
                j = (i + 1) % n
                poly = QPolygonF([
                    QPointF(body_top[i][0], body_top[i][1]),
                    QPointF(body_top[j][0], body_top[j][1]),
                    QPointF(body_bot[j][0], body_bot[j][1]),
                    QPointF(body_bot[i][0], body_bot[i][1]),
                ])
                p.setPen(QPen(QColor(8, 14, 28), 1))
                p.setBrush(QColor(20, 26, 44))
                p.drawPolygon(poly)
            # Face superieure
            poly_top = QPolygonF([QPointF(pt[0], pt[1]) for pt in body_top])
            p.setPen(QPen(QColor(60, 90, 140), 1.5))
            p.setBrush(QColor(30, 40, 68))
            p.drawPolygon(poly_top)

        items.append((body_depth, draw_body))

        # Pattes (segments + joints + shield + pied + touch)
        for leg in range(6):
            joints3d = self._leg_joints(leg)
            joints2d = [cam.project(pt, w, h) for pt in joints3d]
            swing = self._swing[leg]
            touch = self._touch[leg]
            leg_depth = sum(pt[2] for pt in joints2d) / 4

            # Couleurs
            seg_col = QColor(58, 58, 68)
            joint_col = QColor(35, 35, 48)
            shield_col = QColor(60, 130, 230) if not swing else QColor(100, 80, 180)
            tibia_col = QColor(100, 50, 50) if swing else QColor(58, 58, 68)
            foot_col = QColor(40, 40, 55)
            touch_halo_col = QColor(76, 255, 229, 200) if touch else QColor(40, 40, 55, 140)

            def draw_leg(j2=joints2d, seg_col=seg_col, joint_col=joint_col,
                         shield_col=shield_col, tibia_col=tibia_col,
                         foot_col=foot_col, touch_halo_col=touch_halo_col):
                hip, coxa_end, knee, foot = j2

                # Coxa : ligne epaisse
                p.setPen(QPen(seg_col, 8, Qt.PenStyle.SolidLine,
                              Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(hip[0], hip[1]),
                           QPointF(coxa_end[0], coxa_end[1]))
                # Femur
                p.setPen(QPen(seg_col, 9, Qt.PenStyle.SolidLine,
                              Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(coxa_end[0], coxa_end[1]),
                           QPointF(knee[0], knee[1]))
                # Tibia (base, sous le shield)
                p.setPen(QPen(tibia_col, 10, Qt.PenStyle.SolidLine,
                              Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(knee[0], knee[1]),
                           QPointF(foot[0], foot[1]))

                # Shield sur la portion centrale du tibia
                t1, t2 = 0.15, 0.7
                s1 = (knee[0] + (foot[0] - knee[0]) * t1,
                      knee[1] + (foot[1] - knee[1]) * t1)
                s2 = (knee[0] + (foot[0] - knee[0]) * t2,
                      knee[1] + (foot[1] - knee[1]) * t2)
                p.setPen(QPen(shield_col, 14, Qt.PenStyle.SolidLine,
                              Qt.PenCapStyle.FlatCap))
                p.drawLine(QPointF(s1[0], s1[1]), QPointF(s2[0], s2[1]))

                # Joints (cercles = "blocs servos")
                p.setPen(QPen(QColor(70, 90, 120), 1))
                p.setBrush(joint_col)
                for jx, jy, _jz in (hip, coxa_end, knee):
                    p.drawEllipse(QPointF(jx, jy), 7, 7)

                # Pied + halo touch
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(touch_halo_col)
                halo_r = 9 if touch else 5
                p.drawEllipse(QPointF(foot[0], foot[1]), halo_r, halo_r)
                p.setPen(QPen(QColor(30, 40, 50), 1))
                p.setBrush(foot_col)
                p.drawEllipse(QPointF(foot[0], foot[1]), 4, 4)

            items.append((leg_depth, draw_leg))

        # Tri back-to-front (depth decroissant = d'abord les plus loin)
        items.sort(key=lambda it: -it[0])
        for _d, fn in items:
            fn()

    def _draw_overlay(self, p: QPainter, w: int, h: int, cam: _Camera):
        # Labels pattes
        font_lbl = QFont("Share Tech Mono", 9, QFont.Weight.Bold)
        p.setFont(font_lbl)
        metrics = p.fontMetrics()
        bar_h = 28
        for leg in range(6):
            hx, hy, hz = HIP_POS[leg]
            sx, sy, _d = cam.project((hx, hy, hz + 30.0), w, h)
            if sx < 0 or sx > w or sy < 0 or sy > (h - bar_h):
                continue
            name = LEG_NAMES[leg]
            tw = metrics.horizontalAdvance(name)
            th = metrics.height()
            tx = int(sx - tw / 2)
            ty = int(sy + th / 3)
            pad = 2
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 20, 40, 160))
            p.drawRoundedRect(tx - pad, ty - th + 2,
                              tw + pad * 2, th - 2, 2, 2)
            p.setPen(QColor("#00d4ff"))
            p.drawText(tx, ty, name)

        # Badge connexion (titre "3D View" est dans la QGroupBox wrapper)
        conn_col = "#4eff8f" if self._connected else "#ff4d6d"
        conn_text = "TCP" if self._connected else "OFF"
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(conn_col))
        p.drawEllipse(10, 12, 8, 8)
        p.setPen(QColor("#7a8ba8"))
        p.setFont(QFont("Share Tech Mono", 10))
        p.drawText(22, 20, conn_text)

        # FPS
        fps = self._render_fps
        if fps > 0:
            col = "#4eff8f" if fps >= 45 else "#ffd166" if fps >= 20 else "#ff4d6d"
            p.setPen(QColor(col))
            p.setFont(QFont("monospace", 9))
            fps_text = f"{fps} FPS"
            tw = p.fontMetrics().horizontalAdvance(fps_text)
            p.drawText(w - 10 - tw, 20, fps_text)

        # V/I/MODE/GAIT sont affiches dans la status bar du HexapodViewPanel.

    # ── Camera souris (identique a l'ancienne version) ──

    def mousePressEvent(self, event):
        self._last_mouse = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
        elif event.button() == Qt.MouseButton.RightButton:
            self._right_dragging = True

    def mouseReleaseEvent(self, event):
        self._dragging = False
        self._right_dragging = False

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        dx = pos.x() - self._last_mouse.x()
        dy = pos.y() - self._last_mouse.y()
        self._last_mouse = pos

        if self._dragging:
            self._camera.yaw += dx * 0.5
            # Clamp cote positif : pitch=+25 par defaut (avant=top ecran),
            # autorise [5, 89] pour eviter la vue strictement de cote (5) et
            # strictement au-dessus (89, sans profondeur).
            self._camera.pitch = max(5, min(89, self._camera.pitch + dy * 0.5))
            self.update()
        elif self._right_dragging:
            self._camera.target[2] += dy * 0.5
            self.update()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        self._camera.distance = max(100, min(1500, self._camera.distance - delta * 0.5))
        self.update()


class HexapodViewPanel(QGroupBox):
    """Cadre 3D View : vue hexapod + barre de status V/I/mode/gait en bas."""

    def __init__(self, parent=None):
        super().__init__("3D View", parent)
        self.setProperty("raised", True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 0)
        layout.setSpacing(0)

        self._view = HexapodGLView()
        self._view.setStyleSheet("border: 1px solid #2b3a66;")
        layout.addWidget(self._view, stretch=1)

        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFixedHeight(1)
        separator.setStyleSheet("background-color: #2b3a66; border: none;")
        layout.addWidget(separator)

        bar = QHBoxLayout()
        bar.setContentsMargins(4, 6, 4, 6)
        bar.setSpacing(10)

        mono = "font-family: 'Share Tech Mono', monospace; font-size: 12px;"
        self._v_lbl = QLabel()
        self._v_warn = QLabel("⚠")
        self._i_lbl = QLabel()
        self._i_warn = QLabel("⚠")
        self._mode_lbl = QLabel()
        self._gait_lbl = QLabel()
        for lbl in (self._v_lbl, self._i_lbl, self._mode_lbl, self._gait_lbl):
            lbl.setStyleSheet(mono)
            lbl.setTextFormat(Qt.TextFormat.RichText)
        for w in (self._v_warn, self._i_warn):
            w.setStyleSheet(f"{mono} font-weight: bold;")
            w.setVisible(False)

        bar.addWidget(self._v_lbl)
        bar.addWidget(self._v_warn)
        bar.addSpacing(6)
        bar.addWidget(self._i_lbl)
        bar.addWidget(self._i_warn)
        bar.addSpacing(6)
        bar.addWidget(self._mode_lbl)
        bar.addWidget(self._gait_lbl)
        bar.addStretch()
        layout.addLayout(bar)

        self.set_telemetry(voltage=0.0, current=0.0, mode="---", gait="---")

    # ── API forwards (compat HexapodGLView) ──

    def set_telemetry(self, voltage=None, current=None, fps=None,
                      mode=None, gait=None, connected=None):
        self._view.set_telemetry(voltage=voltage, current=current, fps=fps,
                                 mode=mode, gait=gait, connected=connected)
        if voltage is not None:
            v_crit = 0.5 < voltage < 6.0
            v_warn = 0.5 < voltage < 6.4
            col = "#ff4d6d" if v_crit else "#ffd166" if v_warn else "#4eff8f"
            self._v_lbl.setText(
                f'<span style="color:#ffffff">V:</span> '
                f'<span style="color:{col}">{voltage:.2f}V</span>'
            )
            active = v_warn or v_crit
            self._v_warn.setVisible(active)
            if active:
                self._v_warn.setStyleSheet(
                    f"color: {col}; font-family: 'Share Tech Mono', monospace; "
                    f"font-size: 14px; font-weight: bold;"
                )
        if current is not None:
            i_crit = current > 10.0
            i_warn = current > 8.0
            col = "#ff4d6d" if i_crit else "#ffd166" if i_warn else "#4eff8f"
            self._i_lbl.setText(
                f'<span style="color:#ffffff">I:</span> '
                f'<span style="color:{col}">{current:.2f}A</span>'
            )
            active = i_warn or i_crit
            self._i_warn.setVisible(active)
            if active:
                self._i_warn.setStyleSheet(
                    f"color: {col}; font-family: 'Share Tech Mono', monospace; "
                    f"font-size: 14px; font-weight: bold;"
                )
        if mode is not None:
            self._mode_lbl.setText(
                f'<span style="color:#ffffff">MODE:</span> '
                f'<span style="color:#00d4ff">{mode.upper()}</span>'
            )
        if gait is not None:
            self._gait_lbl.setText(
                f'<span style="color:#ffffff">GAIT:</span> '
                f'<span style="color:#2ee6d0">{gait.upper()}</span>'
            )

    def set_servo_pulses(self, pulses):
        self._view.set_servo_pulses(pulses)

    def set_all_touch(self, states):
        self._view.set_all_touch(states)

    def set_all_legs(self, swing, disabled, touch_states):
        self._view.set_all_legs(swing, disabled, touch_states)
