"""Fenetre de configuration / calibration des servomoteurs."""

import json
import os

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox,
    QLabel, QSpinBox, QPushButton, QMessageBox, QFileDialog,
)
from PySide6.QtCore import Qt, Signal

from .theme import COL_BLUE, COL_GREEN, COL_RED, COL_YELLOW, COL_PEACH
# Source de verite unique (servo_calibration.json avec fallback hardcode).
# Voir gui/servo_calibration.py pour le detail.
from .servo_calibration import (
    DEFAULT_CALIB, LEG_NAMES, JOINT_NAMES, CONFIG_FILE,
)


class ServoConfigWidget(QWidget):
    """Fenetre de configuration des valeurs de calibration servo."""

    config_saved = Signal(dict)  # Emis apres sauvegarde avec le dict complet
    reload_requested = Signal()  # Demande un hot-reload de la calib au moteur (sans restart)

    def __init__(self, parent=None):
        super().__init__(parent)

        self._spinboxes: dict[str, dict[str, dict[str, QSpinBox]]] = {}

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(10, 14, 10, 10)

        # === Cadre Actions (boutons + status) ===
        actions_group = QGroupBox("Actions")
        actions_vlayout = QVBoxLayout(actions_group)
        actions_vlayout.setSpacing(18)

        actions_bar = QHBoxLayout()
        actions_bar.setSpacing(10)

        btn_load = QPushButton("Charger")
        btn_load.setToolTip("Charger depuis servo_calibration.json")
        btn_load.clicked.connect(self._load)
        actions_bar.addWidget(btn_load)

        btn_defaults = QPushButton("Defaut")
        btn_defaults.setToolTip("Restaurer les valeurs par defaut")
        btn_defaults.clicked.connect(self._reset_defaults)
        actions_bar.addWidget(btn_defaults)

        actions_bar.addStretch()

        btn_save = QPushButton("Sauvegarder")
        # Meme style que RELAY ON : variante "success" gere par theme.py
        btn_save.setProperty("btnStyle", "success")
        btn_save.clicked.connect(self._save)
        actions_bar.addWidget(btn_save)

        btn_reload = QPushButton("Appliquer au moteur")
        btn_reload.setToolTip("Hot-reload : le moteur relit servo_calibration.json "
                              "sans restart. Sauvegarder d'abord.")
        btn_reload.clicked.connect(self.reload_requested.emit)
        actions_bar.addWidget(btn_reload)

        actions_vlayout.addLayout(actions_bar)

        # Status (sous les boutons, dans le cadre Actions)
        self._status = QLabel("")
        self._status.setStyleSheet("font-size: 11px;")
        actions_vlayout.addWidget(self._status)

        layout.addWidget(actions_group)

        # === Cadre Calibration servos (grille) ===
        calib_group = QGroupBox("Calibration servos")
        calib_layout = QVBoxLayout(calib_group)
        calib_layout.setContentsMargins(10, 10, 10, 10)

        info = QLabel("Calibration servos (PWM us) — mid = (cal_a + cal_b) / 2")
        info.setStyleSheet(f"color: {COL_BLUE}; font-size: 10px; font-weight: bold;")
        info.setFixedHeight(14)
        calib_layout.addWidget(info)

        # === Grille : 6 pattes x 3 joints x 3 colonnes (cal_a, cal_b, mid) ===
        grid_widget = QWidget()
        grid = QGridLayout(grid_widget)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(2)
        grid.setContentsMargins(4, 4, 4, 4)

        # Headers colonnes (COXA / FEMUR / TIBIA) couvrant 3 sous-colonnes chacun
        grid.addWidget(QLabel(""), 0, 0)
        for col, joint in enumerate(JOINT_NAMES):
            lbl = QLabel(joint.upper())
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(f"color: {COL_BLUE}; font-weight: bold; font-size: 11px;")
            lbl.setFixedHeight(16)
            base_col = col * 3 + 1
            grid.addWidget(lbl, 0, base_col, 1, 3)

        # Sub-headers cal_a / cal_b / mid
        for col, joint in enumerate(JOINT_NAMES):
            base_col = col * 3 + 1
            for i, sub in enumerate(["cal_a", "cal_b", "mid"]):
                lbl = QLabel(sub)
                lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lbl.setStyleSheet(f"color: {COL_BLUE}; font-size: 10px; font-weight: bold;")
                lbl.setFixedHeight(16)
                grid.addWidget(lbl, 1, base_col + i)

        # Lignes pour chaque patte
        for row, leg in enumerate(LEG_NAMES):
            lbl_leg = QLabel(leg)
            lbl_leg.setStyleSheet(
                f"color: {COL_YELLOW}; font-weight: bold; font-size: 14px;"
            )
            grid.addWidget(lbl_leg, row + 2, 0)

            self._spinboxes[leg] = {}

            for col, joint in enumerate(JOINT_NAMES):
                data = DEFAULT_CALIB[leg][joint]
                self._spinboxes[leg][joint] = {}
                base_col = col * 3 + 1

                # cal_a
                sp_a = QSpinBox()
                sp_a.setRange(500, 2500)
                sp_a.setValue(data["cal_a"])
                sp_a.setSuffix(" us")
                sp_a.setMaximumHeight(24)
                grid.addWidget(sp_a, row + 2, base_col)
                self._spinboxes[leg][joint]["cal_a"] = sp_a

                # cal_b
                sp_b = QSpinBox()
                sp_b.setRange(500, 2500)
                sp_b.setValue(data["cal_b"])
                sp_b.setSuffix(" us")
                sp_b.setMaximumHeight(24)
                grid.addWidget(sp_b, row + 2, base_col + 1)
                self._spinboxes[leg][joint]["cal_b"] = sp_b

                # mid (calcule, read-only)
                mid_label = QLabel(str((data["cal_a"] + data["cal_b"]) // 2))
                mid_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                mid_label.setStyleSheet(
                    f"color: {COL_GREEN}; font-family: monospace; font-size: 12px; font-weight: bold;"
                )
                grid.addWidget(mid_label, row + 2, base_col + 2)
                self._spinboxes[leg][joint]["mid_label"] = mid_label

                # Connecter les spinbox pour mettre a jour le mid
                sp_a.valueChanged.connect(
                    lambda v, l=leg, j=joint: self._update_mid(l, j)
                )
                sp_b.valueChanged.connect(
                    lambda v, l=leg, j=joint: self._update_mid(l, j)
                )

        # Proportions des colonnes : cal_a/cal_b plus larges, mid compact
        for col in range(JOINT_NAMES.__len__()):
            base = col * 3 + 1
            grid.setColumnStretch(base, 3)      # cal_a
            grid.setColumnStretch(base + 1, 3)  # cal_b
            grid.setColumnStretch(base + 2, 2)  # mid

        calib_layout.addWidget(grid_widget, stretch=1)
        layout.addWidget(calib_group, stretch=1)


        # Charger depuis fichier si existant
        if os.path.exists(CONFIG_FILE):
            self._load_from_file(CONFIG_FILE)

    def _update_mid(self, leg: str, joint: str):
        sp = self._spinboxes[leg][joint]
        a = sp["cal_a"].value()
        b = sp["cal_b"].value()
        sp["mid_label"].setText(str((a + b) // 2))

    def _get_config(self) -> dict:
        """Retourne la config actuelle sous forme de dict."""
        config = {}
        for leg in LEG_NAMES:
            config[leg] = {}
            for joint in JOINT_NAMES:
                sp = self._spinboxes[leg][joint]
                config[leg][joint] = {
                    "gpio": DEFAULT_CALIB[leg][joint]["gpio"],
                    "cal_a": sp["cal_a"].value(),
                    "cal_b": sp["cal_b"].value(),
                }
        return config

    def _set_config(self, config: dict):
        """Applique un dict de config aux spinbox."""
        for leg in LEG_NAMES:
            if leg not in config:
                continue
            for joint in JOINT_NAMES:
                if joint not in config[leg]:
                    continue
                data = config[leg][joint]
                sp = self._spinboxes[leg][joint]
                sp["cal_a"].setValue(data.get("cal_a", 2000))
                sp["cal_b"].setValue(data.get("cal_b", 1000))
                self._update_mid(leg, joint)

    def _reset_defaults(self):
        self._set_config(DEFAULT_CALIB)
        self._status.setText("Valeurs par defaut restaurees")
        self._status.setStyleSheet(f"color: {COL_YELLOW}; font-size: 11px;")

    def _save(self):
        config = self._get_config()
        try:
            with open(CONFIG_FILE, "w") as f:
                json.dump(config, f, indent=2)
            self._status.setText(f"Sauvegarde: {CONFIG_FILE}")
            self._status.setStyleSheet(f"color: {COL_GREEN}; font-size: 11px;")
            self.config_saved.emit(config)
        except Exception as e:
            self._status.setText(f"Erreur: {e}")
            self._status.setStyleSheet(f"color: {COL_RED}; font-size: 11px;")

    def _load(self):
        self._load_from_file(CONFIG_FILE)

    def _load_from_file(self, path: str):
        try:
            with open(path) as f:
                config = json.load(f)
            self._set_config(config)
            self._status.setText(f"Charge: {path}")
            self._status.setStyleSheet(f"color: {COL_GREEN}; font-size: 11px;")
        except FileNotFoundError:
            self._status.setText("Pas de fichier de config")
            self._status.setStyleSheet(f"color: {COL_YELLOW}; font-size: 11px;")
        except Exception as e:
            self._status.setText(f"Erreur: {e}")
            self._status.setStyleSheet(f"color: {COL_RED}; font-size: 11px;")
