"""Vue de dessus de l'hexapod avec etat des pattes et capteurs touch."""

import math
from PySide6.QtWidgets import QWidget
from PySide6.QtCore import Qt, QRectF, QPointF, Slot
from PySide6.QtGui import (
    QPainter, QPen, QBrush, QColor, QFont, QPainterPath,
    QRadialGradient, QLinearGradient,
)

from .theme import (
    COL_GREEN, COL_RED, COL_SURFACE, COL_OVERLAY, COL_TEXT,
    COL_BLUE, COL_SUBTEXT, COL_YELLOW, COL_DARK, COL_TEAL, COL_MAUVE,
)

# Leg id: 0=R1, 1=R2, 2=R3, 3=L1, 4=L2, 5=L3
LEG_NAMES = ["R1", "R2", "R3", "L1", "L2", "L3"]

# Positions normalisees (centre = 0,0) — vue de dessus, X=avant, Y=gauche
# Le robot "regarde" vers la droite sur l'ecran
LEG_POSITIONS = [
    (+0.38, -0.55),   # R1 avant-droit
    ( 0.00, -0.72),   # R2 milieu-droit
    (-0.38, -0.55),   # R3 arriere-droit
    (+0.38, +0.55),   # L1 avant-gauche
    ( 0.00, +0.72),   # L2 milieu-gauche
    (-0.38, +0.55),   # L3 arriere-gauche
]

# Points d'attache sur le corps (hip positions)
HIP_POSITIONS = [
    (+0.20, -0.28),   # R1
    ( 0.00, -0.35),   # R2
    (-0.20, -0.28),   # R3
    (+0.20, +0.28),   # L1
    ( 0.00, +0.35),   # L2
    (-0.20, +0.28),   # L3
]

# Corps hexagonal (6 sommets)
BODY_SHAPE = [
    (+0.26, -0.22),   # avant-droit
    ( 0.00, -0.38),   # milieu-droit
    (-0.26, -0.22),   # arriere-droit
    (-0.26, +0.22),   # arriere-gauche
    ( 0.00, +0.38),   # milieu-gauche
    (+0.26, +0.22),   # avant-gauche
]


class HexapodView(QWidget):
    """Vue de dessus de l'hexapod avec pattes et capteurs touch."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(220, 220)
        # Etat pattes: False = au sol, True = en l'air (swing)
        self._leg_swing = [False] * 6
        self._leg_disabled = [False] * 6
        # Etat capteurs touch (microswitch): True = contact sol
        self._leg_touch = [False] * 6

    @Slot(int, bool)
    def set_leg_swing(self, leg_id: int, swing: bool):
        if 0 <= leg_id < 6:
            self._leg_swing[leg_id] = swing
            self.update()

    @Slot(int, bool)
    def set_leg_disabled(self, leg_id: int, disabled: bool):
        if 0 <= leg_id < 6:
            self._leg_disabled[leg_id] = disabled
            self.update()

    @Slot(int, bool)
    def set_leg_touch(self, leg_id: int, touch: bool):
        if 0 <= leg_id < 6:
            self._leg_touch[leg_id] = touch
            self.update()

    def set_all_legs(
        self,
        swing_states: list[bool],
        disabled_states: list[bool] | None = None,
        touch_states: list[bool] | None = None,
    ):
        self._leg_swing = list(swing_states[:6])
        while len(self._leg_swing) < 6:
            self._leg_swing.append(False)
        if disabled_states:
            self._leg_disabled = list(disabled_states[:6])
        if touch_states:
            self._leg_touch = list(touch_states[:6])
        self.update()

    def set_all_touch(self, touch_states: list[bool]):
        self._leg_touch = list(touch_states[:6])
        while len(self._leg_touch) < 6:
            self._leg_touch.append(False)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        size = min(w, h) - 24
        cx, cy = w / 2, h / 2
        sc = size / 2.0

        # Fond avec grille subtile
        p.fillRect(self.rect(), QColor(COL_DARK))
        self._draw_grid(p, cx, cy, sc)

        # Corps
        self._draw_body(p, cx, cy, sc)

        # Pattes
        for i in range(6):
            self._draw_leg(p, i, cx, cy, sc)

        # Indicateur avant
        self._draw_front(p, cx, cy, sc)

        # Legende
        self._draw_legend(p, w, h)

        p.end()

    def _draw_grid(self, p: QPainter, cx: float, cy: float, sc: float):
        """Grille de fond subtile."""
        pen = QPen(QColor(COL_OVERLAY), 1, Qt.PenStyle.DotLine)
        pen.setColor(QColor(COL_OVERLAY).darker(150))
        p.setPen(pen)
        # Cercles concentriques
        for r in (0.4, 0.7, 1.0):
            p.drawEllipse(QPointF(cx, cy), r * sc, r * sc)
        # Croix centrale
        p.drawLine(QPointF(cx - sc, cy), QPointF(cx + sc, cy))
        p.drawLine(QPointF(cx, cy - sc), QPointF(cx, cy + sc))

    def _draw_body(self, p: QPainter, cx: float, cy: float, sc: float):
        """Corps hexagonal avec gradient."""
        path = QPainterPath()
        pts = [QPointF(cx + v[0] * sc, cy + v[1] * sc) for v in BODY_SHAPE]
        path.moveTo(pts[0])
        for pt in pts[1:]:
            path.lineTo(pt)
        path.closeSubpath()

        # Gradient radial pour donner du volume
        grad = QRadialGradient(cx, cy, 0.35 * sc)
        grad.setColorAt(0.0, QColor(COL_SURFACE).lighter(130))
        grad.setColorAt(1.0, QColor(COL_SURFACE).darker(110))

        p.setPen(QPen(QColor(COL_BLUE).darker(150), 2))
        p.setBrush(QBrush(grad))
        p.drawPath(path)

        # Contour interieur lumineux
        p.setPen(QPen(QColor(COL_BLUE), 1, Qt.PenStyle.DotLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        inner_path = QPainterPath()
        inner = [QPointF(cx + v[0] * sc * 0.85, cy + v[1] * sc * 0.85) for v in BODY_SHAPE]
        inner_path.moveTo(inner[0])
        for pt in inner[1:]:
            inner_path.lineTo(pt)
        inner_path.closeSubpath()
        p.drawPath(inner_path)

    def _draw_front(self, p: QPainter, cx: float, cy: float, sc: float):
        """Marqueur avant du robot."""
        fx = cx + 0.30 * sc
        # Fleche
        p.setPen(QPen(QColor(COL_BLUE), 2))
        p.setBrush(QBrush(QColor(COL_BLUE)))
        arrow = QPainterPath()
        arrow.moveTo(fx + 8, cy)
        arrow.lineTo(fx - 2, cy - 5)
        arrow.lineTo(fx - 2, cy + 5)
        arrow.closeSubpath()
        p.drawPath(arrow)

        p.setPen(QColor(COL_BLUE))
        p.setFont(QFont("sans-serif", 7, QFont.Weight.Bold))
        p.drawText(QRectF(fx + 10, cy - 8, 40, 16),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "AVANT")

    def _draw_leg(self, p: QPainter, idx: int, cx: float, cy: float, sc: float):
        """Dessine une patte avec son etat."""
        hx = cx + HIP_POSITIONS[idx][0] * sc
        hy = cy + HIP_POSITIONS[idx][1] * sc
        lx = cx + LEG_POSITIONS[idx][0] * sc
        ly = cy + LEG_POSITIONS[idx][1] * sc

        disabled = self._leg_disabled[idx]
        swing = self._leg_swing[idx]
        touch = self._leg_touch[idx]

        # Couleurs selon l'etat
        if disabled:
            col_main = QColor(COL_OVERLAY)
            col_seg = QColor(COL_OVERLAY).darker(130)
        elif swing:
            col_main = QColor(COL_RED)
            col_seg = QColor(COL_RED).darker(150)
        else:
            col_main = QColor("#1e3a5f")  # bleu marine
            col_seg = QColor("#162d4a")

        # -- Segment de patte (2 segments : coxa + femur/tibia) --
        # Point intermediaire (genou)
        mx = hx + (lx - hx) * 0.45
        my = hy + (ly - hy) * 0.45

        # Segment coxa (hip -> genou)
        p.setPen(QPen(col_seg, 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(hx, hy), QPointF(mx, my))

        # Segment femur/tibia (genou -> pied)
        p.setPen(QPen(col_main.darker(120), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(mx, my), QPointF(lx, ly))

        # -- Articulation (genou) --
        p.setPen(QPen(QColor(COL_OVERLAY), 1))
        p.setBrush(QBrush(QColor(COL_SURFACE)))
        p.drawEllipse(QPointF(mx, my), 3, 3)

        # -- Pied (cercle avec gradient) --
        foot_r = 13
        grad = QRadialGradient(lx - 2, ly - 2, foot_r)
        grad.setColorAt(0.0, col_main.lighter(140))
        grad.setColorAt(0.7, col_main)
        grad.setColorAt(1.0, col_main.darker(140))

        p.setPen(QPen(col_main.darker(160), 2))
        p.setBrush(QBrush(grad))
        p.drawEllipse(QPointF(lx, ly), foot_r, foot_r)

        # -- Nom de la patte --
        p.setPen(QColor("#1e1e2e"))
        p.setFont(QFont("monospace", 8, QFont.Weight.Bold))
        p.drawText(
            QRectF(lx - foot_r, ly - foot_r, foot_r * 2, foot_r * 2),
            Qt.AlignmentFlag.AlignCenter,
            LEG_NAMES[idx],
        )

        # -- Indicateur microswitch (petit cercle sous le pied) --
        touch_r = 5
        touch_cx = lx
        touch_cy = ly + foot_r + touch_r + 2

        if disabled:
            touch_col = QColor(COL_OVERLAY)
            touch_border = QColor(COL_OVERLAY).darker(120)
        elif touch:
            touch_col = QColor(COL_TEAL)
            touch_border = QColor(COL_TEAL).lighter(130)
        else:
            touch_col = QColor(COL_DARK)
            touch_border = QColor(COL_OVERLAY)

        p.setPen(QPen(touch_border, 1.5))
        p.setBrush(QBrush(touch_col))
        p.drawEllipse(QPointF(touch_cx, touch_cy), touch_r, touch_r)

        # Petit "T" dans le cercle touch
        p.setPen(QColor("#1e1e2e") if touch else QColor(COL_SUBTEXT))
        p.setFont(QFont("monospace", 6, QFont.Weight.Bold))
        p.drawText(
            QRectF(touch_cx - touch_r, touch_cy - touch_r, touch_r * 2, touch_r * 2),
            Qt.AlignmentFlag.AlignCenter,
            "T",
        )

    def _draw_legend(self, p: QPainter, w: float, h: float):
        """Legende en bas."""
        p.setFont(QFont("sans-serif", 7))
        y = h - 18
        x = 8
        items = [
            ("#1e3a5f", "Sol"),
            (COL_RED, "Air"),
            (COL_TEAL, "Touch"),
            (COL_OVERLAY, "Off"),
        ]
        for col_str, label in items:
            col = QColor(col_str)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(col))
            p.drawEllipse(QPointF(x + 5, y + 5), 4, 4)
            p.setPen(QColor(COL_SUBTEXT))
            p.drawText(QRectF(x + 12, y - 2, 40, 14),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       label)
            x += 52
