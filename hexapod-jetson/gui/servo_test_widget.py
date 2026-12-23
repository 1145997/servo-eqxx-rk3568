"""Widget de test des servos avec interpolation fluide et mode serie direct.

Deux modes de communication :
- TCP : envoie raw_pwm via le serveur C++ (necessite hexapod en cours)
- Serie direct : parle directement au Servo2040 via pyserial (standalone)

L'interpolation exponentielle garantit des mouvements fluides meme quand
l'utilisateur deplace brusquement un slider.
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox,
    QLabel, QSlider, QPushButton, QComboBox, QSpinBox, QCheckBox, QStyle,
    QLineEdit,
)
from PySide6.QtCore import Qt, Signal, Slot, QTimer

from .theme import COL_GREEN, COL_BLUE, COL_RED, COL_YELLOW, COL_PEACH, COL_SURFACE
# Source de verite unique (servo_calibration.json avec fallback hardcode).
# Voir gui/servo_calibration.py pour le detail.
from .servo_calibration import SERVO_DATA, LEG_NAMES, JOINT_NAMES

# Protocole binaire Servo2040
_SET_CMD = 0xD3
_PIN_SERVO1 = 0
_PIN_RELAY = 26

# Facteurs de lerp pour chaque vitesse (appliques a 142Hz).
# Recalibres pour preserver le meme temps de montee qu'a 50Hz (f142 = 1 - (1-f50)^0.35).
SPEED_PRESETS = {
    "Lent":    0.011,  # ~1.5s pour couvrir la plage
    "Normal":  0.036,  # ~0.4s
    "Rapide":  0.096,  # ~0.15s
    "Instant": 1.00,   # pas d'interpolation
}
SPEED_NAMES = list(SPEED_PRESETS.keys())


def _build_servo_packet(pwm_values: list[int]) -> bytes:
    """Construit le paquet binaire Servo2040 pour 18 servos."""
    packet = bytearray(3 + 18 * 2)
    packet[0] = _SET_CMD
    packet[1] = _PIN_SERVO1
    packet[2] = 18
    for i in range(18):
        val = max(500, min(2500, pwm_values[i]))
        packet[3 + i * 2] = val & 0x7F
        packet[3 + i * 2 + 1] = (val >> 7) & 0x7F
    return bytes(packet)


_GET_CMD = 0xC7


def _build_relay_packet(enable: bool) -> bytes:
    """Construit le paquet binaire pour le relais (torque)."""
    packet = bytearray(5)
    packet[0] = _SET_CMD
    packet[1] = _PIN_RELAY
    packet[2] = 1
    val = 1 if enable else 0
    packet[3] = val & 0x7F
    packet[4] = (val >> 7) & 0x7F
    return bytes(packet)


def _read_get_response(ser, start_reg: int, count: int, timeout: float = 0.05):
    """Envoie GET et lit la reponse binaire. Retourne les valeurs decodees ou None."""
    import select
    ser.reset_input_buffer()
    ser.write(bytes([_GET_CMD, start_reg, count]))
    resp_size = 3 + count * 2
    buf = bytearray()
    import time
    deadline = time.monotonic() + timeout
    while len(buf) < resp_size and time.monotonic() < deadline:
        avail = ser.in_waiting
        if avail:
            buf.extend(ser.read(min(avail, resp_size - len(buf))))
        else:
            time.sleep(0.002)
    if len(buf) < resp_size:
        return None
    if buf[0] != _GET_CMD or buf[1] != start_reg or buf[2] != count:
        return None
    vals = []
    for i in range(count):
        lo = buf[3 + i * 2] & 0x7F
        hi = buf[3 + i * 2 + 1] & 0x7F
        vals.append(lo | (hi << 7))
    return vals


class _ClickSlider(QSlider):
    """Slider qui saute directement a la position cliquee."""

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            val = QStyle.sliderValueFromPosition(
                self.minimum(), self.maximum(),
                int(event.position().x()), self.width(),
            )
            self.setValue(val)
        super().mousePressEvent(event)


class ServoTestWidget(QWidget):
    """Fenetre de test des servos avec interpolation fluide."""

    # Signaux pour le mode TCP (connectes par MainWindow)
    send_pwm = Signal(list)
    relay_on = Signal()
    relay_off = Signal()
    # Signaux telemetrie (positions lues + touch sensors)
    servo_positions_read = Signal(list)   # list[int] 18 PWM us lus du firmware
    touch_sensors_read = Signal(list)     # list[bool] 6 touch states
    # Commande manuelle via la zone de texte
    manual_command = Signal(str)
    # Emis quand le widget s'active — pour stopper le walk engine (posclear)
    activated = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)

        # --- Etat interpolation ---
        self._target_pwm = [1500] * 18    # Cible (entier, vient des sliders)
        self._current_pwm = [1500.0] * 18  # Position actuelle (float pour lerp)
        self._lerp_factor = SPEED_PRESETS["Normal"]
        self._init_mid_values()

        # --- Etat actif : ne pas envoyer tant que l'utilisateur n'a pas interagi ---
        # Evite le conflit avec le walk engine quand l'onglet n'est pas utilise
        self._active = False

        # --- Serie directe ---
        self._serial = None  # serial.Serial ou None
        self._serial_mode = False

        self._build_ui()

        # --- Timer principal : interpolation + envoi ---
        # Cadence 142Hz (7ms) QUAND le widget est actif (user manipule un
        # slider) pour aligner le SET sur le heartbeat Java et eviter le bruit
        # PWM. En idle (widget inactif), on retombe a 50Hz (20ms) : sinon
        # les 18 setText/tick sur les labels caches declenchent des recalculs
        # de stylesheet en continu sur le main thread, ce qui bouffe la file
        # d'events Qt et fait laguer les hover/clics (surtout sur VNC).
        self._tick_timer = QTimer(self)
        self._tick_timer.timeout.connect(self._tick)
        self._tick_timer.start(20)  # idle: 50Hz — boost a 7ms dans _set_active

        # --- Timer lecture capteurs (serie directe, 10Hz) ---
        self._read_timer = QTimer(self)
        self._read_timer.timeout.connect(self._read_sensors)
        # Demarre quand on passe en mode serie directe

        # --- Sweep state ---
        self._sweeping = False
        self._sweep_timer = QTimer(self)
        self._sweep_timer.timeout.connect(self._sweep_tick)
        self._sweep_leg = ""
        self._sweep_joint = ""
        self._sweep_step = 0
        self._sweep_total = 0

    # -----------------------------------------------------------------
    # Construction de l'UI
    # -----------------------------------------------------------------

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(10, 14, 10, 10)

        # === Cadre Contrôle (3 lignes : actions, connexion, vitesse) ===
        control_group = QGroupBox("Controle")
        control_layout = QVBoxLayout(control_group)
        control_layout.setSpacing(14)
        control_layout.setContentsMargins(10, 10, 10, 10)

        # === Ligne 1 : actions (relay ON/OFF, Desactiver, Tous->Mid) ===
        actions_bar = QHBoxLayout()
        actions_bar.setSpacing(10)

        btn_on = QPushButton("RELAY ON")
        btn_on.setProperty("btnStyle", "success")
        btn_on.clicked.connect(self._relay_on)
        btn_off = QPushButton("RELAY OFF")
        btn_off.setProperty("btnStyle", "danger")
        btn_off.clicked.connect(self._relay_off)

        actions_bar.addWidget(btn_on)
        actions_bar.addWidget(btn_off)
        actions_bar.addStretch()

        btn_stop = QPushButton("Desactiver")
        btn_stop.setToolTip("Arrete d'envoyer des positions (redonne le controle au walk engine)")
        btn_stop.setProperty("btnStyle", "warning")
        btn_stop.clicked.connect(self._deactivate)
        actions_bar.addWidget(btn_stop)

        btn_mid = QPushButton("Tous -> Mid")
        btn_mid.clicked.connect(self._all_to_mid)
        actions_bar.addWidget(btn_mid)

        control_layout.addLayout(actions_bar)

        # === Ligne 2 : connexion + port + status ===
        conn_bar = QHBoxLayout()
        conn_bar.setSpacing(8)

        conn_bar.addWidget(QLabel("Connexion:"))
        self._mode_combo = QComboBox()
        self._mode_combo.addItems(["TCP (serveur C++)", "Serie directe"])
        self._mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        conn_bar.addWidget(self._mode_combo)

        self._port_label = QLabel("/dev/servo2040")
        self._port_label.setStyleSheet(f"color: {COL_PEACH};")
        conn_bar.addWidget(self._port_label)

        self._serial_status = QLabel("")
        conn_bar.addWidget(self._serial_status)
        conn_bar.addStretch()

        control_layout.addLayout(conn_bar)

        # === Ligne 3 : vitesse d'interpolation + status TX ===
        speed_bar = QHBoxLayout()
        speed_bar.setSpacing(8)

        speed_bar.addWidget(QLabel("Vitesse:"))
        self._speed_combo = QComboBox()
        self._speed_combo.addItems(SPEED_NAMES)
        self._speed_combo.setCurrentText("Normal")
        self._speed_combo.currentTextChanged.connect(self._on_speed_changed)
        speed_bar.addWidget(self._speed_combo)

        speed_bar.addSpacing(10)
        self._interp_check = QCheckBox("Interpolation active")
        self._interp_check.setChecked(True)
        self._interp_check.toggled.connect(self._on_interp_toggled)
        speed_bar.addWidget(self._interp_check)

        speed_bar.addStretch()

        self._send_label = QLabel("")
        self._send_label.setStyleSheet(f"color: {COL_PEACH}; font-family: monospace;")
        speed_bar.addWidget(self._send_label)

        control_layout.addLayout(speed_bar)
        layout.addWidget(control_group)

        # === Grille 6 pattes x 3 joints = 18 sliders ===
        self._sliders: dict[str, dict[str, QSlider]] = {}
        self._labels: dict[str, dict[str, QLabel]] = {}
        self._current_labels: dict[str, dict[str, QLabel]] = {}

        sliders_group = QGroupBox("Sliders servos")
        grid_widget = QWidget()
        grid = QGridLayout(grid_widget)
        grid.setSpacing(4)
        grid.setContentsMargins(4, 4, 4, 4)

        # Headers colonnes
        grid.addWidget(QLabel(""), 0, 0)
        for col, joint in enumerate(JOINT_NAMES):
            lbl = QLabel(joint.upper())
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(f"color: {COL_BLUE}; font-weight: bold; font-size: 11px;")
            lbl.setFixedHeight(16)
            base_col = col * 3 + 1
            grid.addWidget(lbl, 0, base_col, 1, 3)

        for row, leg in enumerate(LEG_NAMES):
            # Nom de la patte
            lbl_leg = QLabel(leg)
            lbl_leg.setStyleSheet(
                f"color: {COL_YELLOW}; font-weight: bold; font-size: 14px;"
            )
            grid.addWidget(lbl_leg, row + 1, 0)

            self._sliders[leg] = {}
            self._labels[leg] = {}
            self._current_labels[leg] = {}

            for col, joint in enumerate(JOINT_NAMES):
                data = SERVO_DATA[leg][joint]
                gpio = data["gpio"]
                lo = data["min"]
                hi = data["max"]
                mid = data["mid"]

                slider = _ClickSlider(Qt.Orientation.Horizontal)
                slider.setMinimum(lo)
                slider.setMaximum(hi)
                slider.setValue(mid)
                slider.setTickInterval(100)

                # Label cible (valeur du slider)
                target_label = QLabel(f"{mid}")
                target_label.setFixedWidth(42)
                target_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                target_label.setStyleSheet(
                    "font-family: monospace; font-size: 12px;"
                )

                # Label courant (valeur interpolee reellement envoyee)
                current_label = QLabel(f"{mid}")
                current_label.setFixedWidth(42)
                current_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                current_label.setStyleSheet(
                    f"font-family: monospace; font-size: 11px; color: {COL_GREEN};"
                )

                slider.valueChanged.connect(
                    lambda v, l=leg, j=joint, lbl=target_label: self._on_slider(
                        l, j, v, lbl
                    )
                )

                base_col = col * 3 + 1
                grid.addWidget(current_label, row + 1, base_col)
                grid.addWidget(slider, row + 1, base_col + 1)
                grid.addWidget(target_label, row + 1, base_col + 2)

                self._sliders[leg][joint] = slider
                self._labels[leg][joint] = target_label
                self._current_labels[leg][joint] = current_label

        sliders_layout = QVBoxLayout(sliders_group)
        sliders_layout.setContentsMargins(8, 8, 8, 8)
        sliders_layout.addWidget(grid_widget)
        layout.addWidget(sliders_group, stretch=1)

        # === Controles de groupe ===
        group_box = QGroupBox("Groupes")
        group_layout = QVBoxLayout(group_box)
        group_layout.setSpacing(10)

        # Ligne 1 : groupes par joint (COXA / FEMUR / TIBIA)
        joints_row = QHBoxLayout()
        joints_row.setSpacing(10)
        for joint in JOINT_NAMES:
            btn = QPushButton(f"Tous {joint.upper()} -> Mid")
            btn.clicked.connect(lambda _, j=joint: self._group_to_mid(j))
            joints_row.addWidget(btn)
        group_layout.addLayout(joints_row)

        # Ligne 2 : groupes par patte (L1-R3)
        legs_row = QHBoxLayout()
        legs_row.setSpacing(10)
        for leg in LEG_NAMES:
            btn = QPushButton(f"{leg} -> Mid")
            btn.clicked.connect(lambda _, l=leg: self._leg_to_mid(l))
            legs_row.addWidget(btn)
        group_layout.addLayout(legs_row)

        layout.addWidget(group_box)

        # === Test patte individuelle ===
        single_group = QGroupBox("Test patte individuelle")
        single_layout = QHBoxLayout(single_group)
        single_layout.setSpacing(10)

        # --- Selection (gauche) ---
        single_layout.addWidget(QLabel("Patte:"))
        self._leg_combo = QComboBox()
        self._leg_combo.addItems(LEG_NAMES)
        single_layout.addWidget(self._leg_combo)

        single_layout.addSpacing(12)

        single_layout.addWidget(QLabel("Joint:"))
        self._joint_combo = QComboBox()
        self._joint_combo.addItems(JOINT_NAMES)
        single_layout.addWidget(self._joint_combo)

        single_layout.addStretch()

        # --- Actions (droite) ---
        btn_sweep = QPushButton("Sweep")
        btn_sweep.setProperty("btnStyle", "warning")
        btn_sweep.clicked.connect(self._sweep_selected)
        single_layout.addWidget(btn_sweep)

        btn_mid_one = QPushButton("-> Mid")
        btn_mid_one.clicked.connect(self._mid_selected)
        single_layout.addWidget(btn_mid_one)

        btn_sweep_all = QPushButton("Sweep all legs")
        btn_sweep_all.clicked.connect(self._sweep_all_legs)
        single_layout.addWidget(btn_sweep_all)
        layout.addWidget(single_group)

        # === Ligne Poses + Commande manuelle ===
        bottom_row = QHBoxLayout()

        # Poses
        pose_group = QGroupBox("Poses")
        pose_layout = QHBoxLayout(pose_group)
        pose_layout.setSpacing(10)
        poses = [
            ("Position Mid", self._all_to_mid),
            ("Min", self._all_to_min),
            ("Max", self._all_to_max),
        ]
        for name, callback in poses:
            btn = QPushButton(name)
            btn.clicked.connect(callback)
            pose_layout.addWidget(btn)
        pose_layout.addStretch()
        bottom_row.addWidget(pose_group)

        # Commande manuelle
        manual_group = QGroupBox("Commande manuelle")
        manual_layout = QHBoxLayout(manual_group)
        manual_layout.setSpacing(10)
        self._cmd_input = QLineEdit()
        self._cmd_input.setPlaceholderText("walk1:0.5,0.3  ou  torque  ...")
        self._cmd_input.returnPressed.connect(self._send_manual)
        send_btn = QPushButton("Envoyer")
        send_btn.clicked.connect(self._send_manual)
        manual_layout.addWidget(self._cmd_input)
        manual_layout.addWidget(send_btn)
        bottom_row.addWidget(manual_group)

        layout.addLayout(bottom_row)

    # -----------------------------------------------------------------
    # Initialisation des valeurs mid
    # -----------------------------------------------------------------

    def _init_mid_values(self):
        """Initialise target et current aux mid calibres."""
        for leg in LEG_NAMES:
            for joint in JOINT_NAMES:
                data = SERVO_DATA[leg][joint]
                gpio = data["gpio"]
                self._target_pwm[gpio] = data["mid"]
                self._current_pwm[gpio] = float(data["mid"])

    # -----------------------------------------------------------------
    # Mode connexion
    # -----------------------------------------------------------------

    def _on_mode_changed(self, index: int):
        if index == 1:
            self._open_serial()
        else:
            self._close_serial()

    def _open_serial(self):
        try:
            import serial as pyserial
            port = "/dev/servo2040"
            self._serial = pyserial.Serial(port, 115200, timeout=0.1)
            self._serial_mode = True
            self._serial_status.setText("Connecte")
            self._serial_status.setStyleSheet(f"color: {COL_GREEN}; font-weight: bold;")
            self._port_label.setText(port)
            self._read_timer.start(100)  # Lire capteurs a 10Hz
        except ImportError:
            self._serial_status.setText("pyserial manquant!")
            self._serial_status.setStyleSheet(f"color: {COL_RED};")
            self._serial_mode = False
            self._mode_combo.setCurrentIndex(0)
        except Exception as e:
            # Essayer /dev/ttyACM0 en fallback
            try:
                import serial as pyserial
                port = "/dev/ttyACM0"
                self._serial = pyserial.Serial(port, 115200, timeout=0.1)
                self._serial_mode = True
                self._serial_status.setText(f"Connecte ({port})")
                self._serial_status.setStyleSheet(
                    f"color: {COL_YELLOW}; font-weight: bold;"
                )
                self._port_label.setText(port)
                self._read_timer.start(100)  # Lire capteurs a 10Hz
            except Exception:
                self._serial_status.setText(f"Echec: {e}")
                self._serial_status.setStyleSheet(f"color: {COL_RED};")
                self._serial_mode = False
                self._mode_combo.setCurrentIndex(0)

    def _close_serial(self):
        self._read_timer.stop()
        if self._serial is not None:
            try:
                self._serial.close()
            except Exception:
                pass
            self._serial = None
        self._serial_mode = False
        self._serial_status.setText("")

    # -----------------------------------------------------------------
    # Relay (torque)
    # -----------------------------------------------------------------

    def _relay_on(self):
        if self._serial_mode and self._serial:
            self._serial.write(_build_relay_packet(True))
        else:
            self.relay_on.emit()

    def _relay_off(self):
        if self._serial_mode and self._serial:
            self._serial.write(_build_relay_packet(False))
        else:
            self.relay_off.emit()

    # -----------------------------------------------------------------
    # Vitesse / interpolation
    # -----------------------------------------------------------------

    def _on_speed_changed(self, name: str):
        self._lerp_factor = SPEED_PRESETS.get(name, 0.10)

    def _on_interp_toggled(self, checked: bool):
        if not checked:
            self._lerp_factor = 1.0
            self._speed_combo.setEnabled(False)
        else:
            self._speed_combo.setEnabled(True)
            self._on_speed_changed(self._speed_combo.currentText())

    # -----------------------------------------------------------------
    # Slider events
    # -----------------------------------------------------------------

    def _set_active(self, active: bool):
        """Active ou desactive le widget. Emet 'activated' sur transition False->True.
        Boost la cadence du tick a 142Hz quand actif, redescend a 50Hz en idle
        pour ne pas saturer la boucle Qt du main thread (cf. __init__)."""
        if active and not self._active:
            self.activated.emit()
        self._active = active
        if hasattr(self, "_tick_timer"):
            self._tick_timer.start(7 if active else 20)

    def _deactivate(self):
        """Desactive l'envoi de positions — rend le controle au walk engine."""
        self._active = False
        if hasattr(self, "_tick_timer"):
            self._tick_timer.start(20)

    def _send_manual(self):
        text = self._cmd_input.text().strip()
        if text:
            self.manual_command.emit(text)
            self._cmd_input.clear()

    def _on_slider(self, leg: str, joint: str, value: int, label: QLabel):
        gpio = SERVO_DATA[leg][joint]["gpio"]
        self._target_pwm[gpio] = value
        label.setText(str(value))
        self._set_active(True)  # Active l'envoi des que l'user touche un slider

    # -----------------------------------------------------------------
    # Lecture capteurs (serie directe, 10Hz)
    # -----------------------------------------------------------------

    def _read_sensors(self):
        if not self._serial_mode or not self._serial:
            return
        try:
            # Lire les touch sensors (registres 18-23) — une seule GET courte
            touch_raw = _read_get_response(self._serial, 18, 6)
            if touch_raw and len(touch_raw) == 6:
                # Remap S0-S5 vers L1,L2,L3,R1,R2,R3
                TOUCH_THRESHOLD = 50
                touch = [
                    touch_raw[5] > TOUCH_THRESHOLD,  # L1 = S5
                    touch_raw[3] > TOUCH_THRESHOLD,  # L2 = S3
                    touch_raw[1] > TOUCH_THRESHOLD,  # L3 = S1
                    touch_raw[4] > TOUCH_THRESHOLD,  # R1 = S4
                    touch_raw[2] > TOUCH_THRESHOLD,  # R2 = S2
                    touch_raw[0] > TOUCH_THRESHOLD,  # R3 = S0
                ]
                self.touch_sensors_read.emit(touch)

            # Les positions servo sont publiees par _tick() (142Hz, tous modes).
            # On ne les re-emet pas ici : ce serait redondant et doublonnerait
            # le stream a 10Hz en mode serie.
        except Exception:
            pass

    # -----------------------------------------------------------------
    # Tick principal : interpolation + envoi (~142Hz)
    # -----------------------------------------------------------------

    def _tick(self):
        factor = self._lerp_factor
        moved = False

        for i in range(18):
            target = self._target_pwm[i]
            current = self._current_pwm[i]
            diff = target - current

            if abs(diff) < 0.5:
                # Arrive a destination
                if self._current_pwm[i] != float(target):
                    self._current_pwm[i] = float(target)
                    moved = True
            else:
                # Interpolation exponentielle
                self._current_pwm[i] = current + diff * factor
                moved = True

        # Mettre a jour les labels courants
        for leg in LEG_NAMES:
            for joint in JOINT_NAMES:
                gpio = SERVO_DATA[leg][joint]["gpio"]
                val = int(round(self._current_pwm[gpio]))
                self._current_labels[leg][joint].setText(str(val))

        # N'envoyer que si l'utilisateur a active le widget
        # (sinon conflit avec le walk engine)
        if self._active:
            pwm_int = [int(round(v)) for v in self._current_pwm]
            self._send_positions(pwm_int)
            # Source de verite unique pour la 3D view : on publie _current_pwm
            # (ce qui est reellement envoye), peu importe le mode TCP/serie.
            # Avant, l'emission n'avait lieu que depuis _read_sensors en mode
            # serie a 10Hz → la 3D restait figee en mode TCP.
            if moved:
                self.servo_positions_read.emit(pwm_int)
            self._send_label.setText("TX 142Hz (actif)")
        else:
            self._send_label.setText("inactif (clique sur un slider pour activer)")

    def _send_positions(self, pwm_values: list[int]):
        """Envoie les 18 PWM selon le mode actif."""
        if self._serial_mode and self._serial:
            try:
                self._serial.write(_build_servo_packet(pwm_values))
            except Exception:
                self._serial_status.setText("Erreur envoi!")
                self._serial_status.setStyleSheet(f"color: {COL_RED};")
                self._close_serial()
                self._mode_combo.setCurrentIndex(0)
        else:
            self.send_pwm.emit(pwm_values)

    # -----------------------------------------------------------------
    # Positions preset
    # -----------------------------------------------------------------

    def _all_to_mid(self):
        self._set_active(True)
        self._init_mid_values()
        for leg in LEG_NAMES:
            for joint in JOINT_NAMES:
                data = SERVO_DATA[leg][joint]
                self._sliders[leg][joint].setValue(data["mid"])

    def _all_to_min(self):
        self._set_active(True)
        for leg in LEG_NAMES:
            for joint in JOINT_NAMES:
                data = SERVO_DATA[leg][joint]
                self._sliders[leg][joint].setValue(data["min"])

    def _all_to_max(self):
        self._set_active(True)
        for leg in LEG_NAMES:
            for joint in JOINT_NAMES:
                data = SERVO_DATA[leg][joint]
                self._sliders[leg][joint].setValue(data["max"])

    def _group_to_mid(self, joint: str):
        self._set_active(True)
        for leg in LEG_NAMES:
            data = SERVO_DATA[leg][joint]
            self._sliders[leg][joint].setValue(data["mid"])

    def _leg_to_mid(self, leg: str):
        self._set_active(True)
        for joint in JOINT_NAMES:
            data = SERVO_DATA[leg][joint]
            self._sliders[leg][joint].setValue(data["mid"])

    def _mid_selected(self):
        self._set_active(True)
        leg = self._leg_combo.currentText()
        joint = self._joint_combo.currentText()
        data = SERVO_DATA[leg][joint]
        self._sliders[leg][joint].setValue(data["mid"])

    # -----------------------------------------------------------------
    # Sweep (aller-retour fluide)
    # -----------------------------------------------------------------

    def _start_sweep(self):
        """Applique un lerp modere pendant le sweep.
        Le sweep fait deja un easing sinusoidal ; un lerp reduit lisse encore les
        steps de 7ms pour un mouvement physique plus fluide."""
        self._saved_lerp_factor = self._lerp_factor
        # Equivalent de 0.35 a 50Hz, recalibre pour 142Hz (1 - 0.65^0.35 ≈ 0.144).
        self._lerp_factor = 0.144

    def _end_sweep(self):
        """Restaure le lerp interne apres un sweep."""
        if hasattr(self, "_saved_lerp_factor"):
            self._lerp_factor = self._saved_lerp_factor

    def _sweep_selected(self):
        if self._sweeping:
            return
        self._set_active(True)
        self._sweep_leg = self._leg_combo.currentText()
        self._sweep_joint = self._joint_combo.currentText()
        self._sweep_step = 0
        self._sweep_total = 342  # mid -> max -> min -> mid (~2.4s a 7ms)
        self._sweeping = True
        self._start_sweep()
        self._sweep_timer.start(7)  # ~142Hz comme le tick principal

    def _sweep_all_legs(self):
        """Sweep le joint selectionne sur toutes les pattes en meme temps."""
        if self._sweeping:
            return
        self._set_active(True)
        self._sweep_leg = "__ALL__"
        self._sweep_joint = self._joint_combo.currentText()
        self._sweep_step = 0
        self._sweep_total = 342
        self._sweeping = True
        self._start_sweep()
        self._sweep_timer.start(7)

    def _sweep_tick(self):
        import math

        joint = self._sweep_joint
        legs = LEG_NAMES if self._sweep_leg == "__ALL__" else [self._sweep_leg]
        step = self._sweep_step
        total = self._sweep_total
        third = total // 3  # 60 steps par phase

        for leg in legs:
            data = SERVO_DATA[leg][joint]
            lo, hi, mid = data["min"], data["max"], data["mid"]
            slider = self._sliders[leg][joint]

            if step < third:
                # Phase 1 : mid -> max (easing sinusoidal)
                t = step / (third - 1)
                t_ease = (1.0 - math.cos(t * math.pi)) / 2.0
                val = int(mid + (hi - mid) * t_ease)
            elif step < 2 * third:
                # Phase 2 : max -> min
                t = (step - third) / (third - 1)
                t_ease = (1.0 - math.cos(t * math.pi)) / 2.0
                val = int(hi + (lo - hi) * t_ease)
            else:
                # Phase 3 : min -> mid
                t = (step - 2 * third) / (third - 1)
                t_ease = (1.0 - math.cos(t * math.pi)) / 2.0
                val = int(lo + (mid - lo) * t_ease)

            slider.setValue(val)

        self._sweep_step += 1

        if self._sweep_step >= total:
            self._sweep_timer.stop()
            self._sweeping = False
            self._end_sweep()
            for leg in legs:
                data = SERVO_DATA[leg][joint]
                self._sliders[leg][joint].setValue(data["mid"])

    # -----------------------------------------------------------------
    # Cleanup
    # -----------------------------------------------------------------

    def closeEvent(self, event):
        self._tick_timer.stop()
        self._sweep_timer.stop()
        self._close_serial()
        super().closeEvent(event)
