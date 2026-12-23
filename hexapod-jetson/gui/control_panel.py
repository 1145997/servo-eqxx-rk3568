"""Panel de controle : modes, gaits, positions, actions, commande manuelle."""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QGroupBox, QPushButton, QLineEdit, QLabel, QButtonGroup,
)
from PySide6.QtCore import Signal, Qt, QTimer


def _make_btn(text: str, tooltip: str = "", checkable: bool = False) -> QPushButton:
    btn = QPushButton(text)
    if tooltip:
        btn.setToolTip(tooltip)
    btn.setCheckable(checkable)
    return btn


class ControlPanel(QWidget):
    """Panel lateral avec tous les controles du robot."""

    command_requested = Signal(str)  # Commande TCP a envoyer
    exit_requested = Signal()         # Bouton Exit en bas

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(10, 14, 10, 10)

        # -- Modes --
        mode_group = QGroupBox("Modes")
        mode_layout = QGridLayout(mode_group)
        mode_layout.setSpacing(10)
        self._mode_btns = QButtonGroup(self)
        self._mode_btns.setExclusive(True)

        modes = [
            ("Standard", "standard"), ("Race", "race"), ("Offroad", "offroad"),
            ("Custom", "custom"), ("Quad", "quad"), ("Block", "block"),
        ]
        for idx, (label, cmd) in enumerate(modes):
            btn = _make_btn(label, f"Mode {label}", checkable=True)
            btn.clicked.connect(lambda checked, c=cmd: self.command_requested.emit(c))
            self._mode_btns.addButton(btn, idx)
            mode_layout.addWidget(btn, idx // 3, idx % 3)

        self._mode_btns.button(0).setChecked(True)
        layout.addWidget(mode_group)

        # -- Gaits --
        gait_group = QGroupBox("Gaits")
        gait_layout = QGridLayout(gait_group)
        gait_layout.setSpacing(10)
        self._gait_btns = QButtonGroup(self)
        self._gait_btns.setExclusive(True)

        gaits = [
            ("Tripod", "walk1"), ("Wave", "walk2"), ("Ripple", "walk3"),
            ("Walk15", "walk15"), ("Walk25", "walk25"), ("WaveSeq", "walkwave"),
        ]
        for idx, (label, cmd) in enumerate(gaits):
            btn = _make_btn(label, f"Gait {cmd}", checkable=True)
            btn.clicked.connect(lambda checked, c=cmd: self._on_gait(c))
            self._gait_btns.addButton(btn, idx)
            gait_layout.addWidget(btn, idx // 3, idx % 3)

        self._gait_btns.button(0).setChecked(True)
        self._current_gait = "walk1"
        layout.addWidget(gait_group)

        # -- Torque (toggle separe) --
        torque_group = QGroupBox("Alimentation")
        torque_layout = QHBoxLayout(torque_group)

        self._torque_btn = _make_btn("Torque", "Toggle alimentation servos", checkable=True)
        self._torque_btn.clicked.connect(self._on_torque)
        torque_layout.addWidget(self._torque_btn)
        torque_layout.addStretch()

        layout.addWidget(torque_group)

        # -- Positions (exclusives, mais decochables en recliquant) --
        pos_group = QGroupBox("Position")
        pos_layout = QGridLayout(pos_group)
        pos_layout.setSpacing(10)
        self._pos_btns = {}
        self._active_pos = None

        positions = [
            ("Stand", "stand"), ("Sit", "sit"), ("CalibPos", "calibpos"),
        ]
        for idx, (label, cmd) in enumerate(positions):
            btn = _make_btn(label, f"Position: {cmd}", checkable=True)
            btn.clicked.connect(lambda checked, c=cmd: self._on_position(c))
            self._pos_btns[cmd] = btn
            pos_layout.addWidget(btn, 0, idx)

        layout.addWidget(pos_group)

        # -- Actions (ponctuelles, pas exclusives) --
        actions_group = QGroupBox("Actions")
        actions_layout = QGridLayout(actions_group)
        actions_layout.setSpacing(10)

        actions = [
            ("Home", "home"), ("Calibrate", "calibrate"), ("Level", "level"),
            ("Bounce", "bounce"), ("Jump", "jump"), ("Beep", "beep"),
            ("AutoSit", "autosit"), ("Crab", "crab"), ("Keep", "keep"),
            ("Reboot", "reboot"),
        ]
        # Stocker par cmd pour pouvoir flasher visuellement quand un autre
        # client (manette) declenche l'action (cf. flash_action).
        self._action_btns = {}
        for idx, (label, cmd) in enumerate(actions):
            btn = _make_btn(label, f"Action: {cmd}")
            btn.clicked.connect(lambda checked, c=cmd: self.command_requested.emit(c))
            actions_layout.addWidget(btn, idx // 3, idx % 3)
            self._action_btns[cmd] = btn

        layout.addWidget(actions_group)

        layout.addStretch()

        # -- Exit (bas gauche) : coupe relay, stop envoi, ferme l'appli --
        exit_bar = QHBoxLayout()
        self._exit_btn = QPushButton("EXIT")
        self._exit_btn.setToolTip(
            "Coupe l'alimentation servos (relais), arrete l'envoi SET 142Hz\n"
            "et ferme l'application. L'hexapod ne tiendra plus en stand."
        )
        self._exit_btn.setProperty("btnStyle", "danger")
        self._exit_btn.clicked.connect(self.exit_requested.emit)
        exit_bar.addWidget(self._exit_btn)
        exit_bar.addStretch()
        layout.addLayout(exit_bar)

    def _on_position(self, cmd: str):
        if self._active_pos == cmd:
            # Reclique sur la position active -> decocher (off)
            self._pos_btns[cmd].setChecked(False)
            self._active_pos = None
            self.command_requested.emit("posclear")
        else:
            # Nouvelle position -> decocher l'ancienne, activer la nouvelle
            if self._active_pos and self._active_pos in self._pos_btns:
                self._pos_btns[self._active_pos].setChecked(False)
            self._active_pos = cmd
            self._pos_btns[cmd].setChecked(True)
            self.command_requested.emit(cmd)

    def _on_torque(self):
        # Qt a deja toggle le bouton visuellement avant d'appeler ce slot.
        # On revertit cet auto-toggle et on laisse le serveur diffuser l'etat
        # reel via TORQUE=X dans la telemetrie — c'est lui la source de verite.
        # Ca evite les desyncs (ex : servo test widget a bascule le relay, ou
        # service C++ redemarre avec torque OFF alors que le bouton GUI etait ON).
        self._torque_btn.setChecked(not self._torque_btn.isChecked())
        self.command_requested.emit("torque")

    def _on_gait(self, gait_cmd: str):
        self._current_gait = gait_cmd
        self.command_requested.emit(gait_cmd)

    @property
    def current_gait(self) -> str:
        return self._current_gait

    def set_active_mode(self, mode: str):
        modes = ["standard", "race", "offroad", "custom", "quad", "block"]
        if mode in modes:
            self._mode_btns.button(modes.index(mode)).setChecked(True)

    def set_active_gait(self, gait: str):
        gaits = ["walk1", "walk2", "walk3", "walk15", "walk25", "walkwave"]
        if gait in gaits:
            self._gait_btns.button(gaits.index(gait)).setChecked(True)
            self._current_gait = gait

    def set_active_position(self, pos: str):
        if pos in self._pos_btns:
            if self._active_pos and self._active_pos in self._pos_btns:
                self._pos_btns[self._active_pos].setChecked(False)
            self._active_pos = pos
            self._pos_btns[pos].setChecked(True)

    def clear_active_position(self):
        """Decoche le bouton position actif (ex: posclear cote serveur)."""
        if self._active_pos and self._active_pos in self._pos_btns:
            self._pos_btns[self._active_pos].setChecked(False)
        self._active_pos = None

    def flash_action(self, action_name: str, duration_ms: int = 180):
        """Simule visuellement un appui sur le bouton d'action quand un
        autre client (manette) a declenche la commande. setDown(True/False)
        ne declenche pas le signal clicked -> pas de boucle."""
        btn = self._action_btns.get(action_name)
        if not btn:
            return
        btn.setDown(True)
        QTimer.singleShot(duration_ms, lambda: btn.setDown(False))

    def set_torque(self, on: bool):
        self._torque_btn.setChecked(on)
