"""Vue 3D isometrique de l'hexapod avec pattes articulees et touch sensors."""

import math
from PySide6.QtWidgets import QWidget
from PySide6.QtCore import Qt, QPointF, QTimer, Slot
from PySide6.QtGui import (
    QPainter, QPen, QBrush, QColor, QFont, QPainterPath,
    QLinearGradient, QRadialGradient, QPolygonF,
)

from .theme import COL_SURFACE, COL_DARK, COL_OVERLAY, COL_BLUE, COL_TEXT
from .theme import COL_GREEN, COL_RED, COL_TEAL, COL_SUBTEXT, COL_YELLOW, COL_MAUVE

# Calibration et mapping GPIO : source de verite unique (servo_calibration.json
# avec fallback hardcode). Voir gui/servo_calibration.py.
from .servo_calibration import (
    LEG_NAMES, SERVO_GPIO, SERVO_CALIB,
    COXA_ATTACH, FEMUR_ATTACH, TIBIA_ATTACH,
    pwm_to_angle as _pwm_to_angle,
)

# Dimensions robot (mm) depuis ik_solver.h
COXA_LEN = 43.0
FEMUR_LEN = 80.0
TIBIA_LEN = 134.0

# Hip positions (X=droite, Y=avant, Z=haut)
HIP_POS = [
    (-63.0, +83.5, -10.0),   # L1 (leg 0)
    (-81.5,   0.0, -10.0),   # L2 (leg 1)
    (-63.0, -83.5, -10.0),   # L3 (leg 2)
    (+63.0, +83.5, -10.0),   # R1 (leg 3)
    (+81.5,   0.0, -10.0),   # R2 (leg 4)
    (+63.0, -83.5, -10.0),   # R3 (leg 5)
]

# Corps hexagonal (sommets dans le plan XY, Z=0)
BODY_VERTS = [
    (+63.0, +83.5),   # L1 coin
    (+81.5,   0.0),   # L2 coin
    (+63.0, -83.5),   # L3 coin
    (-63.0, -83.5),   # R3 coin
    (-81.5,   0.0),   # R2 coin
    (-63.0, +83.5),   # R1 coin
]

BODY_HEIGHT = 12.0  # epaisseur du corps

# Couleurs (palette sombre type robot)
COL_BODY_TOP = "#1a1a2e"
COL_BODY_SIDE = "#111122"
COL_BODY_EDGE = "#333355"
COL_COXA = "#2a2a3a"        # segment coxa (sombre)
COL_FEMUR = "#2a2a3a"       # segment femur (sombre)
COL_TIBIA = "#b8c920"       # tibia jaune-vert (comme yellow2.png)
COL_TIBIA_DARK = "#8a9a18"
COL_SERVO_BLOCK = "#1e1e2e" # bloc servo (tres sombre)
COL_SERVO_EDGE = "#3a3a5a"
COL_SERVO_BLUE = "#2299dd"  # sticker bleu sur les servos
COL_LEG_SWING = "#882233"
COL_TIBIA_SWING = "#aa5533"
COL_JOINT = "#444466"
COL_FOOT = "#333344"
COL_TOUCH_ON = COL_TEAL
COL_TOUCH_OFF = "#1a1a2e"


def _rad(deg):
    return deg * math.pi / 180.0


class Projection:
    """Projection 3D isometrique avec rotation."""

    def __init__(self, rot_x=-25.0, rot_z=35.0, scale=1.0, cx=0.0, cy=0.0):
        self.rot_x = _rad(rot_x)
        self.rot_z = _rad(rot_z)
        self.scale = scale
        self.cx = cx
        self.cy = cy

    def project(self, x, y, z):
        """Projette un point 3D (mm) en 2D (pixels)."""
        cz = math.cos(self.rot_z)
        sz = math.sin(self.rot_z)
        x2 = x * cz - y * sz
        y2 = x * sz + y * cz

        cx = math.cos(self.rot_x)
        sx = math.sin(self.rot_x)
        sy = y2 * cx - z * sx
        # depth pour le tri
        depth = y2 * sx + z * cx

        px = self.cx + x2 * self.scale
        py = self.cy - sy * self.scale  # Y inverse pour l'ecran
        return px, py, depth


class Hexapod3DView(QWidget):
    """Vue 3D isometrique de l'hexapod."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(300, 280)
        self._swing = [False] * 6
        self._touch = [False] * 6
        self._disabled = [False] * 6

        # Angles reels des joints (degrees) — None = utiliser les angles par defaut
        # [leg][joint] : joint 0=coxa, 1=femur, 2=tibia
        self._joint_angles: list[list[float] | None] = [None] * 6

        # Animation swing
        self._swing_anim = [0.0] * 6  # 0=sol, 1=en l'air
        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._animate)
        self._anim_timer.start(30)  # ~33fps

    @Slot(int, bool)
    def set_leg_swing(self, leg_id: int, swing: bool):
        if 0 <= leg_id < 6:
            self._swing[leg_id] = swing

    def set_all_legs(
        self,
        swing_states: list[bool],
        disabled_states: list[bool] | None = None,
        touch_states: list[bool] | None = None,
    ):
        self._swing = list(swing_states[:6])
        while len(self._swing) < 6:
            self._swing.append(False)
        if disabled_states:
            self._disabled = list(disabled_states[:6])
        if touch_states:
            self._touch = list(touch_states[:6])

    def set_all_touch(self, touch_states: list[bool]):
        self._touch = list(touch_states[:6])
        while len(self._touch) < 6:
            self._touch.append(False)
        self.update()

    def set_servo_pulses(self, pulses: list[int]):
        """Met a jour les angles des joints depuis les 18 PWM reels du firmware."""
        if len(pulses) != 18:
            return
        for leg in range(6):
            gc, gf, gt = SERVO_GPIO[leg]
            coxa_deg = _pwm_to_angle(pulses[gc], leg, 0)
            femur_deg = _pwm_to_angle(pulses[gf], leg, 1)
            tibia_deg = _pwm_to_angle(pulses[gt], leg, 2)
            self._joint_angles[leg] = [coxa_deg, femur_deg, tibia_deg]
        self.update()

    def _animate(self):
        changed = False
        for i in range(6):
            target = 1.0 if self._swing[i] else 0.0
            diff = target - self._swing_anim[i]
            if abs(diff) > 0.01:
                self._swing_anim[i] += diff * 0.2
                changed = True
            elif self._swing_anim[i] != target:
                self._swing_anim[i] = target
                changed = True
        if changed:
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        sc = min(w, h) / 500.0

        proj = Projection(rot_x=-28.0, rot_z=30.0, scale=sc, cx=w/2, cy=h/2 + 20*sc)

        # Fond
        bg_grad = QLinearGradient(0, 0, 0, h)
        bg_grad.setColorAt(0.0, QColor("#0d1117"))
        bg_grad.setColorAt(1.0, QColor("#161b22"))
        p.fillRect(self.rect(), QBrush(bg_grad))

        # Titre
        p.setPen(QColor(COL_BLUE))
        p.setFont(QFont("sans-serif", 9, QFont.Weight.Bold))
        p.drawText(8, 16, "3D View")

        # Plan de sol (grille)
        self._draw_ground(p, proj)

        # Ombres des pieds
        self._draw_shadows(p, proj)

        # Trier les elements par profondeur pour le rendu correct
        elements = []

        # Corps
        elements.append(("body", 0, 0.0))

        # Pattes — calculer la profondeur de chaque patte
        for i in range(6):
            hx, hy, hz = HIP_POS[i]
            _, _, depth = proj.project(hx, hy, hz)
            elements.append(("leg", i, depth))

        # Trier : dessiner les plus lointains d'abord
        elements.sort(key=lambda e: e[2])

        for kind, idx, _ in elements:
            if kind == "body":
                self._draw_body(p, proj)
            elif kind == "leg":
                self._draw_leg(p, proj, idx)

        # Legende
        self._draw_legend(p, w, h)
        p.end()

    def _draw_ground(self, p: QPainter, proj: Projection):
        """Plan de sol avec grille."""
        pen = QPen(QColor(COL_OVERLAY).darker(200), 1, Qt.PenStyle.DotLine)
        p.setPen(pen)

        ground_z = -self._ground_z()
        for gy in range(-200, 201, 50):
            pts = []
            for gx in range(-200, 201, 50):
                px, py, _ = proj.project(gx, gy, ground_z)
                pts.append(QPointF(px, py))
            for j in range(len(pts) - 1):
                p.drawLine(pts[j], pts[j+1])

        for gx in range(-200, 201, 50):
            pts = []
            for gy in range(-200, 201, 50):
                px, py, _ = proj.project(gx, gy, ground_z)
                pts.append(QPointF(px, py))
            for j in range(len(pts) - 1):
                p.drawLine(pts[j], pts[j+1])

    def _ground_z(self):
        """Hauteur du sol sous le robot (approximation)."""
        # Position Z du pied en position debout
        fem_rad = _rad(FEMUR_ATTACH)
        tib_rad = _rad(TIBIA_ATTACH)
        reach = math.sqrt(FEMUR_LEN**2 + TIBIA_LEN**2
                          - 2 * FEMUR_LEN * TIBIA_LEN * math.cos(tib_rad))
        cos_f = (reach**2 + FEMUR_LEN**2 - TIBIA_LEN**2) / (2 * FEMUR_LEN * reach)
        cos_f = max(-1, min(1, cos_f))
        fem_part = math.acos(cos_f)
        elev = fem_rad - fem_part
        vert = reach * math.sin(elev)
        return abs(HIP_POS[0][2] + vert)

    def _draw_shadows(self, p: QPainter, proj: Projection):
        """Ombres projetees au sol."""
        ground_z = -self._ground_z()
        p.setPen(Qt.PenStyle.NoPen)
        shadow_col = QColor(0, 0, 0, 40)
        p.setBrush(QBrush(shadow_col))

        for i in range(6):
            foot = self._compute_foot_pos(i)
            fx, fy = foot[0], foot[1]
            px, py, _ = proj.project(fx, fy, ground_z)
            r = 8 * proj.scale
            p.drawEllipse(QPointF(px, py), r * 1.5, r * 0.7)

    def _draw_thick_segment(self, p: QPainter, proj: Projection,
                            p1_3d, p2_3d, width_mm: float,
                            fill_col: QColor, edge_col: QColor):
        """Dessine un segment 3D epais (rectangle en perspective)."""
        x1, y1, z1 = p1_3d
        x2, y2, z2 = p2_3d
        # Direction perpendiculaire dans le plan XY pour la largeur
        dx, dy = x2 - x1, y2 - y1
        length = math.sqrt(dx * dx + dy * dy)
        if length < 0.1:
            return
        nx, ny = -dy / length * width_mm / 2, dx / length * width_mm / 2

        # 4 coins du rectangle 3D (haut)
        corners = [
            proj.project(x1 + nx, y1 + ny, z1),
            proj.project(x2 + nx, y2 + ny, z2),
            proj.project(x2 - nx, y2 - ny, z2),
            proj.project(x1 - nx, y1 - ny, z1),
        ]
        poly = QPolygonF([QPointF(c[0], c[1]) for c in corners])
        p.setPen(QPen(edge_col, 1))
        p.setBrush(QBrush(fill_col))
        p.drawPolygon(poly)

    def _draw_servo_block(self, p: QPainter, proj: Projection,
                          pos_3d, direction: float, width_mm=14, height_mm=18, depth_mm=10):
        """Dessine un bloc servo aux dimensions realistes."""
        x, y, z = pos_3d
        hw, hh, hd = width_mm / 2, height_mm / 2, depth_mm / 2
        cd, sd = math.cos(direction), math.sin(direction)

        # 8 coins du bloc
        corners_3d = []
        for dz in (-hd, +hd):
            for along, across in [(-hh, -hw), (+hh, -hw), (+hh, +hw), (-hh, +hw)]:
                cx = x + along * cd - across * sd
                cy = y + along * sd + across * cd
                cz = z + dz
                corners_3d.append((cx, cy, cz))

        corners_2d = [proj.project(*c) for c in corners_3d]
        # Faces: top (4-7), front (0,1,5,4), side (1,2,6,5)
        faces = [
            ([4, 5, 6, 7], QColor(COL_SERVO_BLOCK).lighter(130)),  # top
            ([0, 1, 5, 4], QColor(COL_SERVO_BLOCK).lighter(110)),  # front
            ([1, 2, 6, 5], QColor(COL_SERVO_BLOCK)),               # side
            ([3, 0, 4, 7], QColor(COL_SERVO_BLOCK).lighter(105)),  # other side
            ([2, 3, 7, 6], QColor(COL_SERVO_BLOCK).darker(110)),   # back
        ]
        # Trier les faces par profondeur moyenne
        face_depth = []
        for indices, col in faces:
            avg_d = sum(corners_2d[i][2] for i in indices) / len(indices)
            face_depth.append((avg_d, indices, col))
        face_depth.sort(key=lambda f: f[0])

        for _, indices, col in face_depth:
            poly = QPolygonF([QPointF(corners_2d[i][0], corners_2d[i][1]) for i in indices])
            p.setPen(QPen(QColor(COL_SERVO_EDGE), 0.5))
            p.setBrush(QBrush(col))
            p.drawPolygon(poly)

    def _draw_body(self, p: QPainter, proj: Projection):
        """Corps hexagonal 3D — plaque sombre epaisse."""
        thickness = BODY_HEIGHT

        # Face superieure
        top_pts = []
        for vx, vy in BODY_VERTS:
            px, py, _ = proj.project(vx, vy, 0)
            top_pts.append(QPointF(px, py))

        # Face inferieure
        bot_pts = []
        for vx, vy in BODY_VERTS:
            px, py, _ = proj.project(vx, vy, -thickness)
            bot_pts.append(QPointF(px, py))

        # Faces laterales
        n = len(BODY_VERTS)
        for i in range(n):
            j = (i + 1) % n
            side_poly = QPolygonF([top_pts[i], top_pts[j], bot_pts[j], bot_pts[i]])
            p.setPen(QPen(QColor(COL_BODY_EDGE), 0.5))
            p.setBrush(QBrush(QColor(COL_BODY_SIDE)))
            p.drawPolygon(side_poly)

        # Face du dessus
        top_poly = QPolygonF(top_pts)
        grad = QLinearGradient(top_pts[0], top_pts[3])
        grad.setColorAt(0.0, QColor(COL_BODY_TOP).lighter(140))
        grad.setColorAt(0.5, QColor(COL_BODY_TOP))
        grad.setColorAt(1.0, QColor(COL_BODY_TOP).lighter(110))
        p.setPen(QPen(QColor(COL_BODY_EDGE), 1))
        p.setBrush(QBrush(grad))
        p.drawPolygon(top_poly)

        # Indicateur avant (petit triangle bleu)
        front_x = (BODY_VERTS[0][0] + BODY_VERTS[5][0]) / 2
        front_y = (BODY_VERTS[0][1] + BODY_VERTS[5][1]) / 2
        f1x, f1y, _ = proj.project(front_x + 15, front_y, 2)
        f2x, f2y, _ = proj.project(front_x - 5, front_y + 8, 2)
        f3x, f3y, _ = proj.project(front_x - 5, front_y - 8, 2)
        arrow = QPolygonF([QPointF(f1x, f1y), QPointF(f2x, f2y), QPointF(f3x, f3y)])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(COL_SERVO_BLUE)))
        p.drawPolygon(arrow)

    def _compute_leg_joints(self, leg_id):
        """Calcule les positions 3D des articulations d'une patte.

        Forme de patte (vue de cote, comme sur yellow2.png) :
                  genou (femur end)
                 /    \\
          coxa--/      \\-- pied (au sol)
          (horizontal)  (tibia descend)
        Le femur MONTE depuis le coxa, le tibia REDESCEND au sol.
        """
        hx, hy, hz = HIP_POS[leg_id]
        right = leg_id > 2

        # Angles : reels si disponibles, sinon defaut (attach angles)
        angles = self._joint_angles[leg_id]
        if angles:
            coxa_deg, femur_deg, tibia_deg = angles
        else:
            coxa_deg = COXA_ATTACH[leg_id]
            femur_deg = FEMUR_ATTACH
            tibia_deg = TIBIA_ATTACH

        # Direction du hip vers l'exterieur + angle coxa
        hip_angle = math.atan2(hy, hx)
        coxa_rad = _rad(coxa_deg)
        if right:
            direction = hip_angle - coxa_rad
        else:
            direction = hip_angle + coxa_rad

        # Coxa : horizontal, vers l'exterieur
        cx = hx + COXA_LEN * math.cos(direction)
        cy = hy + COXA_LEN * math.sin(direction)
        cz = hz

        # Femur : MONTE vers le haut a femur_deg depuis l'horizontale
        fem_rad = _rad(femur_deg)
        fem_horiz = FEMUR_LEN * math.cos(fem_rad)
        fem_vert = FEMUR_LEN * math.sin(fem_rad)  # positif = vers le HAUT

        fx = cx + fem_horiz * math.cos(direction)
        fy = cy + fem_horiz * math.sin(direction)
        fz = cz + fem_vert

        # Tibia : REDESCEND au sol
        # tibia_deg = angle entre femur et tibia (loi des cosinus IK)
        # Angle absolu du tibia = angle femur - (pi - angle tibia)
        tib_rad = _rad(tibia_deg)
        tib_abs = fem_rad - (math.pi - tib_rad)
        tib_horiz = TIBIA_LEN * math.cos(tib_abs)
        tib_vert = TIBIA_LEN * math.sin(tib_abs)  # negatif car tib_abs < 0

        tx = fx + tib_horiz * math.cos(direction)
        ty = fy + tib_horiz * math.sin(direction)
        tz = fz + tib_vert

        return [
            (hx, hy, hz),      # hip
            (cx, cy, cz),      # coxa end
            (fx, fy, fz),      # femur end (genou, point haut)
            (tx, ty, tz),      # tibia end (pied, au sol)
        ]

    def _compute_foot_pos(self, leg_id):
        joints = self._compute_leg_joints(leg_id)
        return joints[3]

    def _draw_leg(self, p: QPainter, proj: Projection, leg_id: int):
        """Dessine une patte realiste avec segments epais et blocs servos."""
        joints = self._compute_leg_joints(leg_id)
        swing = self._swing[leg_id]
        touch = self._touch[leg_id]
        disabled = self._disabled[leg_id]

        hip_3d, coxa_3d, knee_3d, foot_3d = joints

        # Direction dans le plan XY pour les blocs servos
        hx, hy = hip_3d[0], hip_3d[1]
        direction = math.atan2(hy, hx)

        # Couleurs selon l'etat
        if disabled:
            coxa_col = QColor(COL_OVERLAY)
            femur_col = QColor(COL_OVERLAY)
            tibia_col = QColor(COL_OVERLAY)
            tibia_edge = QColor(COL_OVERLAY).darker(120)
        elif swing:
            coxa_col = QColor(COL_LEG_SWING)
            femur_col = QColor(COL_LEG_SWING)
            tibia_col = QColor(COL_TIBIA_SWING)
            tibia_edge = QColor(COL_TIBIA_SWING).darker(130)
        else:
            coxa_col = QColor(COL_COXA)
            femur_col = QColor(COL_FEMUR)
            tibia_col = QColor(COL_TIBIA)
            tibia_edge = QColor(COL_TIBIA_DARK)

        # -- Bloc servo au hip (coxa servo) --
        self._draw_servo_block(p, proj, hip_3d, direction, 12, 16, 10)

        # -- Segment coxa (court, horizontal, sombre) --
        self._draw_thick_segment(p, proj, hip_3d, coxa_3d, 10,
                                 coxa_col, coxa_col.darker(130))

        # -- Bloc servo au coxa end (femur servo) --
        self._draw_servo_block(p, proj, coxa_3d, direction, 14, 18, 12)

        # -- Segment femur (monte vers le haut, sombre) --
        self._draw_thick_segment(p, proj, coxa_3d, knee_3d, 12,
                                 femur_col, femur_col.darker(130))

        # -- Bloc servo au genou (tibia servo) --
        self._draw_servo_block(p, proj, knee_3d, direction, 14, 18, 12)

        # -- Segment tibia (descend, JAUNE-VERT comme yellow2.png) --
        self._draw_thick_segment(p, proj, knee_3d, foot_3d, 14,
                                 tibia_col, tibia_edge)

        # -- Sticker bleu sur le tibia (detail visuel) --
        # Petit rectangle bleu au milieu du tibia
        mid_t = 0.5
        mid_3d = (
            knee_3d[0] + (foot_3d[0] - knee_3d[0]) * mid_t,
            knee_3d[1] + (foot_3d[1] - knee_3d[1]) * mid_t,
            knee_3d[2] + (foot_3d[2] - knee_3d[2]) * mid_t,
        )
        blue_len = 0.2
        b1 = (
            knee_3d[0] + (foot_3d[0] - knee_3d[0]) * (mid_t - blue_len / 2),
            knee_3d[1] + (foot_3d[1] - knee_3d[1]) * (mid_t - blue_len / 2),
            knee_3d[2] + (foot_3d[2] - knee_3d[2]) * (mid_t - blue_len / 2),
        )
        b2 = (
            knee_3d[0] + (foot_3d[0] - knee_3d[0]) * (mid_t + blue_len / 2),
            knee_3d[1] + (foot_3d[1] - knee_3d[1]) * (mid_t + blue_len / 2),
            knee_3d[2] + (foot_3d[2] - knee_3d[2]) * (mid_t + blue_len / 2),
        )
        if not disabled:
            self._draw_thick_segment(p, proj, b1, b2, 10,
                                     QColor(COL_SERVO_BLUE), QColor(COL_SERVO_BLUE).darker(120))

        # -- Pied --
        pts = [QPointF(*proj.project(*j)[:2]) for j in joints]
        foot_r = 5 * proj.scale
        p.setPen(QPen(QColor(COL_FOOT).darker(150), 1))
        p.setBrush(QBrush(QColor(COL_FOOT)))
        p.drawEllipse(pts[3], foot_r, foot_r)

        # -- Touch indicator (halo) --
        if touch and not disabled:
            glow_r = foot_r * 2.2
            glow = QRadialGradient(pts[3].x(), pts[3].y(), glow_r)
            glow.setColorAt(0.0, QColor(COL_TOUCH_ON).lighter(140))
            glow.setColorAt(0.3, QColor(COL_TOUCH_ON))
            glow.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(glow))
            p.drawEllipse(pts[3], glow_r, glow_r)

        # -- Nom de la patte --
        p.setPen(QColor(COL_TEXT) if not disabled else QColor(COL_OVERLAY))
        p.setFont(QFont("monospace", max(7, int(8 * proj.scale)), QFont.Weight.Bold))
        p.drawText(
            int(pts[3].x()) - 12, int(pts[3].y()) - int(foot_r) - 5,
            24, 12,
            Qt.AlignmentFlag.AlignCenter,
            LEG_NAMES[leg_id],
        )

    def _draw_legend(self, p: QPainter, w: float, h: float):
        """Legende en bas."""
        p.setFont(QFont("sans-serif", 7))
        y = h - 16
        x = 6
        items = [
            (COL_TIBIA, "Sol"),
            (COL_TIBIA_SWING, "Air"),
            (COL_TOUCH_ON, "Touch"),
        ]
        for col_str, label in items:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor(col_str)))
            p.drawEllipse(QPointF(x + 5, y + 5), 4, 4)
            p.setPen(QColor(COL_SUBTEXT))
            p.drawText(x + 12, y - 1, 40, 14,
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       label)
            x += 52
