"""Overlay d'alertes visuelles pour tension/courant critiques."""

from PySide6.QtWidgets import QWidget, QLabel, QVBoxLayout
from PySide6.QtCore import Qt, QTimer, Slot, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QPainter, QColor

from .theme import COL_RED, COL_YELLOW

VOLTAGE_WARNING = 6.4
VOLTAGE_CRITICAL = 6.0
CURRENT_WARNING = 8.0
CURRENT_CRITICAL = 10.0


class AlertOverlay(QWidget):
    """Bandeau d'alerte semi-transparent affiché en haut de la fenêtre."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setVisible(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._label = QLabel()
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setStyleSheet(
            "font-size: 16px; font-weight: bold; padding: 8px;"
        )
        layout.addWidget(self._label)

        self._blink_timer = QTimer(self)
        self._blink_timer.timeout.connect(self._toggle_visibility)
        self._blink_visible = True
        self._level = ""  # "", "warning", "critical"

    def update_alert(self, voltage: float, current: float):
        # Déterminer le niveau d'alerte
        level = ""
        messages = []

        if voltage > 0:
            if voltage < VOLTAGE_CRITICAL:
                level = "critical"
                messages.append(f"TENSION CRITIQUE : {voltage:.1f}V")
            elif voltage < VOLTAGE_WARNING:
                level = "warning"
                messages.append(f"Tension basse : {voltage:.1f}V")

        if current > CURRENT_CRITICAL:
            level = "critical"
            messages.append(f"COURANT CRITIQUE : {current:.1f}A")
        elif current > CURRENT_WARNING:
            if level != "critical":
                level = "warning"
            messages.append(f"Courant élevé : {current:.1f}A")

        if level != self._level:
            self._level = level
            if level == "critical":
                self._label.setStyleSheet(
                    f"font-size: 16px; font-weight: bold; padding: 8px; "
                    f"background-color: {COL_RED}; color: #1e1e2e;"
                )
                self._blink_timer.start(500)
                self.setVisible(True)
            elif level == "warning":
                self._label.setStyleSheet(
                    f"font-size: 14px; font-weight: bold; padding: 6px; "
                    f"background-color: {COL_YELLOW}; color: #1e1e2e;"
                )
                self._blink_timer.stop()
                self._blink_visible = True
                self.setVisible(True)
            else:
                self._blink_timer.stop()
                self.setVisible(False)

        if messages:
            self._label.setText(" | ".join(messages))

    def _toggle_visibility(self):
        self._blink_visible = not self._blink_visible
        self._label.setVisible(self._blink_visible)
