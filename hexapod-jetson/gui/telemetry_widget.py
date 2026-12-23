"""Widget de télémétrie / HUD : batterie, courant, mode, gait, FPS."""

from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QLabel, QGroupBox, QGridLayout,
)
from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QColor

from .theme import COL_GREEN, COL_YELLOW, COL_RED, COL_BLUE, COL_SUBTEXT

# Seuils CLAUDE.md
VOLTAGE_WARNING = 6.4
VOLTAGE_CRITICAL = 6.0
CURRENT_WARNING = 8.0
CURRENT_CRITICAL = 10.0


class TelemetryWidget(QGroupBox):
    """Barre de télémétrie compacte."""

    def __init__(self, parent=None):
        super().__init__("Télémétrie", parent)

        grid = QGridLayout(self)
        grid.setSpacing(8)

        # Rangée 0 : labels
        headers = ["Tension", "Courant", "Mode", "Gait", "FPS", "Connexion"]
        self._values: dict[str, QLabel] = {}

        for col, name in enumerate(headers):
            lbl_h = QLabel(name)
            lbl_h.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_h.setStyleSheet(f"color: {COL_SUBTEXT}; font-size: 11px;")
            grid.addWidget(lbl_h, 0, col)

            lbl_v = QLabel("--")
            lbl_v.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_v.setProperty("value", True)
            grid.addWidget(lbl_v, 1, col)
            self._values[name] = lbl_v

        self._values["Connexion"].setText("---")

    @Slot(float)
    def set_voltage(self, v: float):
        lbl = self._values["Tension"]
        lbl.setText(f"{v:.1f}V")
        if v <= 0:
            lbl.setStyleSheet(f"color: {COL_SUBTEXT};")
        elif v < VOLTAGE_CRITICAL:
            lbl.setStyleSheet(f"color: {COL_RED}; font-weight: bold;")
        elif v < VOLTAGE_WARNING:
            lbl.setStyleSheet(f"color: {COL_YELLOW};")
        else:
            lbl.setStyleSheet(f"color: {COL_GREEN};")

    @Slot(float)
    def set_current(self, a: float):
        lbl = self._values["Courant"]
        lbl.setText(f"{a:.1f}A")
        if a > CURRENT_CRITICAL:
            lbl.setStyleSheet(f"color: {COL_RED}; font-weight: bold;")
        elif a > CURRENT_WARNING:
            lbl.setStyleSheet(f"color: {COL_YELLOW};")
        else:
            lbl.setStyleSheet(f"color: {COL_GREEN};")

    @Slot(str)
    def set_mode(self, mode: str):
        self._values["Mode"].setText(mode.upper())

    @Slot(str)
    def set_gait(self, gait: str):
        self._values["Gait"].setText(gait)

    @Slot(int)
    def set_fps(self, fps: int):
        self._values["FPS"].setText(str(fps))

    @Slot(bool)
    def set_connected(self, connected: bool):
        lbl = self._values["Connexion"]
        if connected:
            lbl.setText("CONNECTÉ")
            lbl.setStyleSheet(f"color: {COL_GREEN}; font-weight: bold;")
        else:
            lbl.setText("DÉCONNECTÉ")
            lbl.setStyleSheet(f"color: {COL_RED};")
