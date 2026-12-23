"""Joystick virtuel tactile/souris pour contrôler le robot sans manette."""

import math
from PySide6.QtWidgets import QWidget, QVBoxLayout, QLabel, QHBoxLayout, QGroupBox
from PySide6.QtCore import Qt, Signal, QPointF, QRectF, QTimer
from PySide6.QtGui import QPainter, QPen, QBrush, QColor, QFont, QMouseEvent

from .theme import (
    COL_SURFACE, COL_OVERLAY, COL_BLUE, COL_TEXT, COL_SUBTEXT, COL_GREEN,
    COL_BLUE_DIM, COL_SEP, COL_DARK, COL_PEACH, COL_FRAME_BG,
)

# Padding circulaire : reduit le rayon du cercle pour laisser la place aux
# textes value (haut) et label (bas) sans qu'ils se collent au bord.
# Centralise ici pour que _to_normalized et paintEvent restent coherents.
_CIRCLE_PADDING = 28


class JoystickPad(QWidget):
    """Un pad de joystick unique (cercle avec position XY)."""

    moved = Signal(float, float)   # x, y normalisés [-1, 1]
    released = Signal()

    def __init__(self, label: str = "", parent=None):
        super().__init__(parent)
        self._label = label
        self._pos = QPointF(0, 0)  # Position normalisée [-1, 1]
        self._dragging = False
        self.setMinimumSize(120, 120)
        self.setMaximumSize(200, 200)

    def _to_normalized(self, widget_pos: QPointF) -> tuple[float, float]:
        w, h = self.width(), self.height()
        cx, cy = w / 2, h / 2
        radius = min(w, h) / 2 - _CIRCLE_PADDING
        if radius <= 0:
            return 0.0, 0.0
        x = (widget_pos.x() - cx) / radius
        y = -(widget_pos.y() - cy) / radius  # Y inversé (haut = positif)
        # Clamper au cercle
        dist = math.sqrt(x * x + y * y)
        if dist > 1.0:
            x /= dist
            y /= dist
        return x, y

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            x, y = self._to_normalized(event.position())
            self._pos = QPointF(x, y)
            self.moved.emit(x, y)
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent):
        if self._dragging:
            x, y = self._to_normalized(event.position())
            self._pos = QPointF(x, y)
            self.moved.emit(x, y)
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._pos = QPointF(0, 0)
            self.released.emit()
            self.update()

    def set_external_pos(self, x: float, y: float):
        """Met a jour la position visuelle depuis une source externe (manette,
        sync TCP). Ignore l'update si le user est en train de dragger pour
        eviter les boucles. N'emet PAS de signal moved (lecture seule)."""
        if self._dragging:
            return
        # Clamp au cercle (cohérent avec _to_normalized)
        x = max(-1.0, min(1.0, x))
        y = max(-1.0, min(1.0, y))
        dist = math.sqrt(x * x + y * y)
        if dist > 1.0:
            x /= dist
            y /= dist
        new_pos = QPointF(x, y)
        if new_pos != self._pos:
            self._pos = new_pos
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        cx, cy = w / 2, h / 2
        radius = min(w, h) / 2 - _CIRCLE_PADDING

        # Zone du joystick (cercle exterieur) : fond tres sombre pour que le
        # knob et la croix d'axes ressortent. Bordure cyan diluee.
        p.setPen(QPen(QColor(COL_BLUE_DIM), 2))
        p.setBrush(QBrush(QColor(COL_FRAME_BG)))
        p.drawEllipse(QPointF(cx, cy), radius, radius)

        # Croix de repere : trait plein COL_SEP, plus visible que le dotted
        # COL_OVERLAY precedent qui se perdait dans le fond.
        p.setPen(QPen(QColor(COL_SEP), 1, Qt.PenStyle.SolidLine))
        p.drawLine(QPointF(cx - radius, cy), QPointF(cx + radius, cy))
        p.drawLine(QPointF(cx, cy - radius), QPointF(cx, cy + radius))

        # Curseur : teal quand idle (meilleur contraste que l'ancien
        # COL_OVERLAY.lighter), cyan plein pendant drag.
        knob_x = cx + self._pos.x() * radius
        knob_y = cy - self._pos.y() * radius  # Y inversé
        knob_radius = 14

        fill = QColor(COL_BLUE)
        border = QColor(COL_BLUE).darker(180) if self._dragging else QColor(COL_BLUE_DIM)
        p.setPen(QPen(border, 2))
        p.setBrush(QBrush(fill))
        p.drawEllipse(QPointF(knob_x, knob_y), knob_radius, knob_radius)

        # Label sous le cercle, aligne en bas du widget pour l'eloigner du cercle.
        p.setPen(QColor(COL_SUBTEXT))
        p.setFont(QFont("sans-serif", 9, QFont.Weight.Bold))
        p.drawText(QRectF(0, h - 16, w, 14),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                   self._label)

        # Valeurs au-dessus du cercle, rapprochees du centre.
        p.setPen(QColor(COL_PEACH))
        p.setFont(QFont("monospace", 9, QFont.Weight.Bold))
        rect_w = w * 0.35
        p.drawText(QRectF(w * 0.15, 2, rect_w, 14),
                   Qt.AlignmentFlag.AlignCenter,
                   f"x: {self._pos.x():+.2f}")
        p.drawText(QRectF(w * 0.5, 2, rect_w, 14),
                   Qt.AlignmentFlag.AlignCenter,
                   f"y: {self._pos.y():+.2f}")

        p.end()


class VirtualJoystickWidget(QGroupBox):
    """Widget avec deux joysticks virtuels : Walk (XY) et Body (rotation/pitch)."""

    walk_changed = Signal(float, float)    # x, y
    body_changed = Signal(float, float)    # rotation, pitch
    walk_released = Signal()
    body_released = Signal()

    def __init__(self, parent=None):
        super().__init__("Joystick Virtuel", parent)
        self.setProperty("raised", True)

        layout = QHBoxLayout(self)

        self._walk_pad = JoystickPad("Walk (direction)")
        self._body_pad = JoystickPad("Body (rotation/pitch)")

        self._walk_pad.moved.connect(self.walk_changed.emit)
        self._walk_pad.released.connect(self.walk_released.emit)
        self._body_pad.moved.connect(self.body_changed.emit)
        self._body_pad.released.connect(self.body_released.emit)

        layout.addWidget(self._walk_pad)
        layout.addWidget(self._body_pad)

    def set_walk_pos(self, x: float, y: float):
        """Sync externe du pad walk (manette / autre client). Ignore si user drag."""
        self._walk_pad.set_external_pos(x, y)

    def set_body_pos(self, rotation: float, pitch: float):
        """Sync externe du pad body (manette / autre client). Ignore si user drag."""
        self._body_pad.set_external_pos(rotation, pitch)
