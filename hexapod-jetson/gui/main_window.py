"""Fenêtre principale de la GUI hexapod."""

import os
import re
import subprocess
import sys
import threading
import time
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QHBoxLayout, QVBoxLayout, QSplitter, QTabWidget,
)
from PySide6.QtCore import Qt, QTimer, Signal, Slot

from .tcp_client import TcpClient
from .stream_server import StreamServer, qimage_jpeg_source
from .net_pilot import NetPilotBridge
from .telemetry_widget import TelemetryWidget
from .hexapod_gl_view import HexapodViewPanel
from .control_panel import ControlPanel
from .virtual_joystick import VirtualJoystickWidget
from .video_widget import VideoWidget
from .follower import Follower, FollowMode
from .log_widget import LogWidget
from .servo_test_widget import ServoTestWidget
from .servo_config_widget import ServoConfigWidget
from .gamepad_widget import GamepadWidget
from .theme import DARK_STYLESHEET


# Regex pour parser les status relayés par le serveur C++
# Format: |V=..|I=..|TOUCH=..|SERVO=..|TORQUE=..|MODE=..|GAIT=..|STANCE=..|INPUT=wx,wy,wr,by,bp|FLAGS=..|
STATUS_RE = re.compile(
    r"\|V=([0-9.]+)\|I=([0-9.]+)\|"
    r"(?:TOUCH=([01]{6})\|)?"
    r"(?:SERVO=([0-9,]+)\|)?"
    r"(?:TORQUE=([01])\|)?"
    r"(?:MODE=([a-z]+)\|)?"
    r"(?:GAIT=([a-z0-9]+)\|)?"
    r"(?:STANCE=([a-z]+)\|)?"
    r"(?:INPUT=([-0-9.,]+)\|)?"
    r"(?:FLAGS=(\d+)\|)?"
)

# Format event ponctuel (action declenchee par un autre client) : |EVENT=<action>|
EVENT_RE = re.compile(r"\|EVENT=([a-z_]+)\|")


class MainWindow(QMainWindow):
    # Relance caméra demandée à distance : émis depuis un thread HTTP, reçu
    # sur le thread Qt — seul autorisé à toucher les widgets.
    _camera_action = Signal(str)   # "stop" | "start"

    def __init__(self, host: str = "127.0.0.1", port: int = 8888):
        super().__init__()
        self.setWindowTitle("Hexapod Controller")
        self.setMinimumSize(1100, 700)
        self.setStyleSheet(DARK_STYLESHEET)
        # Note : showMaximized() est appele dans app.py APRES window.show(),
        # sinon le state maximized peut etre perdu avant la creation X11 native
        # (cas typique : session VNC avec window manager different).

        self._host = host
        self._port = port
        # Initialises a "" pour que le 1er message de telemetrie force la
        # propagation (sinon set_telemetry skip si la valeur "matche" deja
        # l'init -> la 3D view garde son "---" du constructeur).
        self._current_gait = ""
        # Suivi de cible : ORIENT (pivote seulement) tant que le suivi
        # complet n'est pas validé sur robot. _follow_armed = homme-mort.
        self._follower = Follower(mode=FollowMode.ORIENT)
        self._follow_armed = False
        self._follow_stopped = True
        self._current_mode = ""
        self._fps_counter = 0
        self._fps_value = 0

        # ── TCP Client ──
        self._tcp = TcpClient(self)
        self._tcp.connected.connect(self._on_connected)
        self._tcp.disconnected.connect(self._on_disconnected)
        self._tcp.message_received.connect(self._on_message)
        self._tcp.error_occurred.connect(self._on_tcp_error)
        self._tcp.command_sent.connect(self._on_command_sent)

        # ── Widgets ──
        self._build_ui()

        # ── Timers ──
        self._fps_timer = QTimer(self)
        self._fps_timer.timeout.connect(self._update_fps)
        self._fps_timer.start(1000)

        # ── Connect ──
        self._tcp.connect_to(host, port)
        self._log.log_info(f"Connexion à {host}:{port}...")

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setSpacing(16)
        root.setContentsMargins(12, 12, 12, 12)

        # ── Splitter principal : gauche (onglets) | droite (visu) ──
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # === GAUCHE : onglets (Control / Test Servos / Config) ===
        self._tabs = QTabWidget()
        # La largeur est ajustee dynamiquement selon l'onglet actif
        self._tabs.setMinimumWidth(350)
        self._tabs.currentChanged.connect(self._on_tab_changed)

        # Onglet 1 : Control
        self._control = ControlPanel()
        self._control.command_requested.connect(self._send_command)
        self._control.exit_requested.connect(self._on_exit_requested)
        self._tabs.addTab(self._control, "Control")

        # Onglet 2 : Test Servos
        self._servo_test = ServoTestWidget()
        self._servo_test.send_pwm.connect(self._send_raw_pwm)
        self._servo_test.relay_on.connect(lambda: self._tcp.send("torque_on"))
        self._servo_test.relay_off.connect(lambda: self._tcp.send("torque_off"))
        self._servo_test.manual_command.connect(self._send_command)
        # Quand le servo test devient actif, arreter le walk engine (evite conflit)
        self._servo_test.activated.connect(self._on_servo_test_activated)
        self._tabs.addTab(self._servo_test, "Test")

        # Onglet 3 : Config
        self._servo_config = ServoConfigWidget()
        self._servo_config.config_saved.connect(self._on_config_saved)
        self._servo_config.reload_requested.connect(lambda: self._tcp.send("reloadcalib"))
        self._tabs.addTab(self._servo_config, "Config")

        # Onglet 4 : Manette (DS4 / autre gamepad evdev)
        self._gamepad = GamepadWidget()
        # Les commandes de la manette passent par le tcp_client de la GUI
        # (un seul socket TCP partage avec les boutons + joystick virtuel).
        self._gamepad.command_to_send.connect(self._tcp.send)
        # Quand le controle manette est actif, on grise le joystick virtuel
        # pour eviter les conflits user (decision plan v4 phase 3).
        self._gamepad.active_changed.connect(self._on_gamepad_active)
        # PS (action "quit") => arret complet = meme chose que le bouton EXIT
        # (torque off en securite + fermeture de la GUI).
        self._gamepad.quit_requested.connect(self._on_exit_requested)
        # Homme-mort du suivi sur la manette (L2). Même destination que le
        # bouton GUI : la décision d'envoyer reste au même endroit.
        self._gamepad.follow_hold.connect(self._on_follow_armed)
        self._tabs.addTab(self._gamepad, "Manette")

        splitter.addWidget(self._tabs)

        # === DROITE : telemetrie + video + 3D + joystick + log ===
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setSpacing(16)
        right_layout.setContentsMargins(4, 4, 4, 4)

        # Telemetrie masquee (les infos V/I/mode/gait sont dans la 3D view)
        self._telemetry = TelemetryWidget()
        self._telemetry.hide()

        # Plus d'AlertOverlay — les alertes V/I sont dans la barre 3D view

        # Milieu : video + hexapod 3D view cote a cote
        mid_splitter = QSplitter(Qt.Orientation.Horizontal)

        self._video = VideoWidget()
        self._video.fpv_requested.connect(self._toggle_fpv)
        # Suivi de cible : les détections alimentent le follower, mais rien ne
        # part tant que l'homme-mort n'est pas maintenu (cf. _on_follow_armed).
        self._video.detections_ready.connect(self._on_detections_follow)
        self._video.follow_hold.connect(self._on_follow_armed)
        mid_splitter.addWidget(self._video)

        self._hexapod_view = HexapodViewPanel()
        self._hexapod_view.setMinimumSize(200, 200)
        mid_splitter.addWidget(self._hexapod_view)

        # Connecter les signaux servo test -> vue 3D
        self._servo_test.servo_positions_read.connect(self._hexapod_view.set_servo_pulses)
        self._servo_test.touch_sensors_read.connect(self._hexapod_view.set_all_touch)

        mid_splitter.setSizes([350, 350])
        mid_splitter.setHandleWidth(16)
        right_layout.addWidget(mid_splitter, stretch=3)

        # Joystick + Log cote a cote
        bottom_splitter = QSplitter(Qt.Orientation.Horizontal)

        self._joystick = VirtualJoystickWidget()
        self._joystick.walk_changed.connect(self._on_walk_joystick)
        self._joystick.body_changed.connect(self._on_body_joystick)
        self._joystick.walk_released.connect(self._on_walk_released)
        self._joystick.body_released.connect(self._on_body_released)
        bottom_splitter.addWidget(self._joystick)

        self._log = LogWidget()
        bottom_splitter.addWidget(self._log)

        # Joystick et Log quasi 50/50, Log 5 px plus large.
        bottom_splitter.setSizes([310, 680])
        bottom_splitter.setHandleWidth(16)
        bottom_splitter.setMaximumHeight(200)
        right_layout.addWidget(bottom_splitter)

        splitter.addWidget(right)

        splitter.setSizes([400, 650])
        splitter.setHandleWidth(20)
        root.addWidget(splitter)

        # ── Serveur de flux (PLAN_DEPORT_VIDEO étape 2) ──
        # Vidéo MJPEG + télémétrie/détections en SSE pour les clients distants.
        # Les sources sont POLLÉES depuis les threads HTTP : frames via
        # get_current_frame() (copie sous mutex côté caméra), télémétrie et
        # détections via rebind atomique de _last_telemetry/_last_detections
        # (jamais mutés en place) — aucun verrou, le thread Qt n'est pas touché.
        self._last_telemetry: dict = {}
        self._last_detections = (0.0, [])  # (time.monotonic, liste normalisée)
        self._video.detections_ready.connect(self._on_detections_stream)
        # Pilote réseau (étape 5) : WS /input → GamepadThread (source réseau)
        # → socket TCP dédié vers le moteur (client distinct pour le failsafe).
        self._net_pilot = NetPilotBridge(
            port=self._port,
            # Un remappage venu de l'appli vaut aussi pour la manette branchée
            # ici : même fichier, donc même mapping en mémoire.
            on_mapping_changed=self._gamepad.reload_mapping)
        try:
            self._stream_server = StreamServer(
                jpeg_source=qimage_jpeg_source(
                    lambda: self._video.get_current_frame(0)),
                h264_subscribe=self._video.add_h264_listener,
                h264_unsubscribe=self._video.remove_h264_listener,
                telemetry_source=lambda: self._last_telemetry,
                detections_source=self._stream_detections,
                input_open=self._net_pilot.on_open,
                input_state=self._net_pilot.on_state,
                input_command=self._net_pilot.send_command,
                action_source=self._net_pilot.last_action,
                input_closed=self._net_pilot.on_closed,
                camera_restart=self._relancer_camera,
                mapping_source=self._net_pilot.mapping,
                mapping_set=self._net_pilot.set_mapping)
            self._stream_server.start()
            self._log.log_info(
                f"Serveur de flux : port {self._stream_server.port} "
                "(/stream, /events)")
        except OSError as e:
            # Port occupé (autre instance ?) : la GUI reste utilisable sans flux.
            self._stream_server = None
            self._log.log_error(f"Serveur de flux indisponible : {e}")

        self._camera_action.connect(self._on_camera_action)

        # Mode terrain / headless (GUI lancée avec QT_QPA_PLATFORM=offscreen,
        # aucun écran pour cliquer « Démarrer ») : démarrer la caméra tout
        # seul. singleShot(0) = après que l'event loop a fini d'initialiser.
        if os.environ.get("HEXAPOD_GUI_AUTOCAM") == "1":
            QTimer.singleShot(0, self._video.start_camera)

        # Largeur initiale (onglet Control)
        self._on_tab_changed(self._tabs.currentIndex())

    @Slot(int)
    def _on_tab_changed(self, index: int):
        """Ajuste la largeur du panel selon l'onglet actif."""
        widget = self._tabs.widget(index)
        gamepad = getattr(self, "_gamepad", None)
        # Control + Manette : compacts (boutons / preview, pas de grilles larges)
        if widget is self._control or widget is gamepad:
            self._tabs.setMaximumWidth(420)
        else:
            # Test / Config ont besoin de plus d'espace pour les sliders/grilles
            self._tabs.setMaximumWidth(850)

        # Desactiver le servo test des qu'on quitte cet onglet
        # (evite le conflit avec le walk engine sur torque/stand/sit)
        servo_test = getattr(self, "_servo_test", None)
        if servo_test is not None and widget is not servo_test:
            servo_test._active = False

    # ── Envoi de commandes ──────────────────────────────────────

    @Slot()
    def _on_servo_test_activated(self):
        """Le servo test vient de s'activer — stopper le walk engine."""
        self._tcp.send("posclear")
        # Deselectionner la position active dans le control panel
        if self._control._active_pos:
            self._control._pos_btns[self._control._active_pos].setChecked(False)
            self._control._active_pos = None

    @Slot(str)
    def _send_command(self, cmd: str):
        # Toute commande qui envoie des positions via le walk engine doit
        # desactiver le servo test (sinon double envoi = tremblement)
        walk_commands = (
            "standard", "race", "offroad", "custom", "quad", "block",
            "walk1", "walk2", "walk3", "walk15", "walk25", "walkwave",
            "stand", "sit", "calibpos", "home", "bounce", "jump",
            "level", "crab", "keep",
        )
        if cmd in walk_commands:
            self._servo_test._active = False

        # Tracker mode/gait/position localement
        if cmd in ("standard", "race", "offroad", "custom", "quad", "block"):
            self._current_mode = cmd
            self._telemetry.set_mode(cmd)
            self._hexapod_view.set_telemetry(mode=cmd)
            self._control.set_active_mode(cmd)
        elif cmd in ("walk1", "walk2", "walk3", "walk15", "walk25", "walkwave"):
            self._current_gait = cmd
            self._telemetry.set_gait(cmd)
            self._hexapod_view.set_telemetry(gait=cmd)
            self._control.set_active_gait(cmd)
        elif cmd in ("stand", "sit", "calibpos", "posclear"):
            if cmd != "posclear":
                self._control.set_active_position(cmd)
        elif cmd == "open_config":
            self._tabs.setCurrentWidget(self._servo_config)
            return

        self._tcp.send(cmd)

    # ── Caméra ──────────────────────────────────────────────────

    @Slot()
    def _toggle_fpv(self):
        """Passer en mode FPV (a implementer)."""
        self._log.log_info("FPV Mode: a implementer")

    # ── Config / Test servos ──────────────────────────────────────

    @Slot(dict)
    def _on_config_saved(self, config: dict):
        self._log.log_info("Config servo sauvegardee")

    @Slot(list)
    def _send_raw_pwm(self, pwm_values: list):
        """Envoie les 18 PWM bruts au serveur TCP sous forme de commande spéciale."""
        if len(pwm_values) != 18:
            return
        # Commande spéciale : raw_pwm:v0,v1,...,v17
        csv = ",".join(str(v) for v in pwm_values)
        self._tcp.send(f"raw_pwm:{csv}")

    def get_current_frame(self) -> "QImage | None":
        """Pour le module vision : récupère la dernière frame caméra."""
        return self._video.get_current_frame()

    def _send_shutdown_cleanup(self):
        """Envoie les commandes de securite avant de quitter.

        Objectif : garantir que le Servo2040 ne recoive plus de SET et que le
        relay soit coupe, de sorte que peu importe comment la GUI est fermee
        (bouton Exit, alt-F4, kill, crash, stop du service) l'hexapod ne
        continue pas a tenir debout en consommant du courant.
        """
        try:
            self._tcp.send("torque_off")   # relay OFF + stop_sending cote C++
            self._tcp.send("posclear")     # double securite : arrete walk engine
            # Forcer le flush du socket avant que Qt ne ferme l'application,
            # sinon les deux commandes ci-dessus peuvent etre perdues.
            sock = getattr(self._tcp, "_socket", None)
            if sock and sock.state() == sock.SocketState.ConnectedState:
                sock.flush()
                sock.waitForBytesWritten(200)
        except Exception:
            pass

    @Slot()
    def _on_exit_requested(self):
        """Bouton Exit du control panel."""
        self._send_shutdown_cleanup()
        from PySide6.QtWidgets import QApplication
        QApplication.instance().quit()

    def closeEvent(self, event):
        """Arret propre : coupe les servos, ferme la camera + TCP + manette."""
        self._send_shutdown_cleanup()
        if self._stream_server is not None:
            self._stream_server.stop()
        self._net_pilot.on_closed()   # coupe un éventuel pilote web (walkclear)
        self._gamepad.shutdown()
        # shutdown() et non stop_camera() : attend la fin du démontage Argus,
        # sinon un thread de capture encore vivant est détruit à la sortie de
        # Python → crash du process (cf. gui/camera.py).
        self._video.shutdown()
        self._tcp.disconnect_from()
        super().closeEvent(event)

    @Slot(bool)
    def _on_gamepad_active(self, active: bool):
        """Grise le joystick virtuel pendant que le controle manette est actif."""
        self._joystick.setEnabled(not active)
        if active:
            self._log.log_info("Manette active : joystick virtuel desactive")
        else:
            self._log.log_info("Manette inactive : joystick virtuel reactive")

    # ── Joystick virtuel ────────────────────────────────────────

    # ── Suivi de cible (follower) ──
    #
    # Le robot se déplace ici de sa propre initiative : la règle est qu'AUCUNE
    # commande ne part sans homme-mort maintenu, et que le relâchement envoie
    # immédiatement l'arrêt (pas seulement "plus rien", ce qui laisserait la
    # dernière consigne active côté moteur).

    @Slot(bool)
    def _on_follow_armed(self, armed: bool):
        self._follow_armed = armed
        # Retour visuel : l'homme-mort peut venir de la manette (L2) comme du
        # bouton GUI ; dans les deux cas le bouton doit montrer l'état réel.
        self._video.set_follow_indicator(armed)
        if armed:
            self._log.log_info("Suivi ARMÉ (relâcher pour arrêter)")
        else:
            self._send_follow_stop()
            self._log.log_info("Suivi relâché")

    def _send_follow_stop(self):
        """Coupe rotation ET marche. Idempotent."""
        self._tcp.send("walkclear")
        self._tcp.send("setclear")
        self._follow_stopped = True

    @Slot(list, int, int)
    def _on_detections_follow(self, dets: list, w: int, h: int):
        if not getattr(self, "_follow_armed", False):
            return
        cmd = self._follower.compute(dets, w, h)

        if not cmd.has_target:
            # Cible perdue -> arrêt immédiat (une seule fois, pas de spam TCP)
            if not self._follow_stopped:
                self._send_follow_stop()
            return

        self._follow_stopped = False
        self._tcp.send(f"setrotate:{cmd.rotate:.3f}")
        if self._follower.mode is FollowMode.FOLLOW:
            gait = self._current_gait or "walk1"
            self._tcp.send(f"{gait}:0.000,{cmd.walk_y:.3f}")

    @Slot(float, float)
    def _on_walk_joystick(self, x: float, y: float):
        # Pad emet (x=droite+, y=haut+). Mapping direct walk1:X,Y :
        # input_.x > 0 → body avance vers la droite, input_.y > 0 → body avance.
        # (Ancienne version inversait -x,-y pour compenser une stance buggy
        # corrigee en etape 1.5 — l'inversion etait alors une double negation
        # qui annulait le bug, mais maintenant elle inverse le sens correct.)
        cmd = f"{self._current_gait}:{x:.3f},{y:.3f}"
        self._tcp.send(cmd)

    @Slot(float, float)
    def _on_body_joystick(self, rot: float, pitch: float):
        if abs(rot) > 0.01:
            self._tcp.send(f"setrotate:{rot:.3f}")
        if abs(pitch) > 0.01:
            self._tcp.send(f"setdive:{pitch:.3f},0.000")

    @Slot()
    def _on_walk_released(self):
        self._tcp.send("walkclear")

    @Slot()
    def _on_body_released(self):
        self._tcp.send("setclear")

    # ── Réception TCP ───────────────────────────────────────────

    @Slot()
    def _on_connected(self):
        self._telemetry.set_connected(True)
        self._hexapod_view.set_telemetry(connected=True)
        self._log.log_info(f"Connecté à {self._host}:{self._port}")

    @Slot()
    def _on_disconnected(self):
        self._telemetry.set_connected(False)
        self._hexapod_view.set_telemetry(connected=False)
        self._log.log_info("Déconnecté — reconnexion auto...")

    @Slot(str)
    def _on_message(self, msg: str):
        self._log.log_received(msg)
        self._fps_counter += 1

        # Event ponctuel "|EVENT=<action>|" emis par le serveur quand un
        # autre client (manette) a declenche une action -> flash le bouton.
        ev = EVENT_RE.search(msg)
        if ev:
            self._control.flash_action(ev.group(1))

        # Parser les messages de status
        m = STATUS_RE.search(msg)
        if m:
            voltage = float(m.group(1))
            current = float(m.group(2))

            self._telemetry.set_voltage(voltage)
            self._telemetry.set_current(current)
            self._hexapod_view.set_telemetry(voltage=voltage, current=current)

            # Touch sensors (microswitchs)
            # Format: L1L2L3R1R2R3 -> remap vers leg_id: 0=R1,1=R2,2=R3,3=L1,4=L2,5=L3
            touch_str = m.group(3) or ""
            if touch_str:
                bits = [c == '1' for c in touch_str]
                while len(bits) < 6:
                    bits.append(False)
                touch_by_id = [bits[3], bits[4], bits[5], bits[0], bits[1], bits[2]]
                self._hexapod_view.set_all_touch(touch_by_id)

            # Positions servo reelles (18 PWM us)
            # Ignore si le servo test est actif : il est la source de verite
            # (emet _current_pwm a 142Hz). Sinon la telemetrie C++ 10Hz
            # ecrase le 3D view avec last_pulses_ fige (posclear a coupe
            # sending_active_, en mode serie le C++ ne voit meme pas les
            # nouvelles positions envoyees directement au Servo2040) — on
            # voyait un flicker "la patte descend puis remonte".
            servo_str = m.group(4) or ""
            if servo_str and not self._servo_test._active:
                try:
                    pulses = [int(v) for v in servo_str.split(',')]
                    if len(pulses) == 18:
                        self._hexapod_view.set_servo_pulses(pulses)
                except ValueError:
                    pass

            # Etat torque diffuse par le C++ — source de verite pour le bouton
            # (evite la desync quand on toggle via servo test ou qu'on reconnecte).
            torque_str = m.group(5) or ""
            if torque_str:
                self._control.set_torque(torque_str == "1")

            # Mode/gait diffuses par le C++ — source de verite pour les boutons
            # exclusifs du panel ET pour l'affichage 3D view / telemetry
            # (sync avec commandes envoyees par la manette ou un autre client TCP).
            mode_str = m.group(6) or ""
            if mode_str and mode_str != self._current_mode:
                self._current_mode = mode_str
                self._control.set_active_mode(mode_str)
                self._telemetry.set_mode(mode_str)
                self._hexapod_view.set_telemetry(mode=mode_str)

            gait_str = m.group(7) or ""
            if gait_str and gait_str != self._current_gait:
                self._current_gait = gait_str
                self._control.set_active_gait(gait_str)
                self._telemetry.set_gait(gait_str)
                self._hexapod_view.set_telemetry(gait=gait_str)

            # Stance (stand/sit/none) — sync avec les boutons exclusifs
            # decochables du panel Position. "none" = posclear, on decoche tout.
            stance_str = m.group(8) or ""
            if stance_str:
                if stance_str in ("stand", "sit", "calibpos"):
                    self._control.set_active_position(stance_str)
                else:  # "none" ou autre
                    self._control.clear_active_position()

            # Inputs courants (walk x/y/rot, body yaw/pitch) — sync le joystick
            # virtuel avec ce que la manette ou un autre client envoie. Le
            # joystick ignore l'update s'il est en cours de drag user.
            input_str = m.group(9) or ""
            if input_str:
                try:
                    vals = [float(v) for v in input_str.split(',')]
                    if len(vals) == 5:
                        wx, wy, _wr, by, bp = vals
                        self._joystick.set_walk_pos(wx, wy)
                        self._joystick.set_body_pos(by, bp)
                except ValueError:
                    pass

            # Snapshot télémétrie pour le /events du serveur de flux (rebind
            # atomique : les threads HTTP lisent la référence sans verrou,
            # jamais un dict en cours de remplissage). Ordre touch = télémétrie
            # C++ : L1,L2,L3,R1,R2,R3.
            self._last_telemetry = {
                "v": voltage,
                "i": current,
                "mode": mode_str or self._current_mode,
                "gait": gait_str or self._current_gait,
                "torque": torque_str == "1",
                "touch": [c == "1" for c in touch_str] if touch_str else [False] * 6,
            }

    @Slot(str)
    def _on_tcp_error(self, error: str):
        self._log.log_error(error)

    @Slot(str)
    def _on_command_sent(self, cmd: str):
        self._log.log_sent(cmd)

    # ── FPS ─────────────────────────────────────────────────────

    @Slot()
    def _update_fps(self):
        self._fps_value = self._fps_counter
        self._fps_counter = 0
        self._telemetry.set_fps(self._fps_value)
        self._hexapod_view.set_telemetry(fps=self._fps_value)

    # ── Serveur de flux (sources du /events) ────────────────────

    @Slot(list, int, int)
    def _on_detections_stream(self, dets: list, w: int, h: int):
        """Snapshot des détections pour le SSE, normalisées [0,1] (x,y = coin
        haut-gauche) : indépendant de la résolution affichée côté client."""
        if w <= 0 or h <= 0:
            return
        self._last_detections = (time.monotonic(), [
            {"cls": d.label, "score": round(d.score, 3),
             "x": round(d.x1 / w, 4), "y": round(d.y1 / h, 4),
             "w": round((d.x2 - d.x1) / w, 4), "h": round((d.y2 - d.y1) / h, 4)}
            for d in dets])

    @Slot(str)
    def _on_camera_action(self, quoi: str):
        if quoi == "stop":
            self._video.stop_camera()
        else:
            self._video.start_camera()

    def _relancer_camera(self) -> str:
        """Relance la caméra à la demande d'un client distant (POST /camera).

        Trois gestes, dans cet ordre, tous nécessaires (mesuré 2026-08-22) :

        1. ARRÊTER LE PIPELINE d'abord. Redémarrer le démon pendant que la GUI
           tient une session Argus casse son client — au mieux le flux meurt,
           au pire le processus segfaulte (« Argus client is exiting… » puis
           core dump). C'est ce que faisait le bouton via le lanceur, qui ne
           pouvait pas arrêter le pipeline : la liaison tombait à chaque appui.
        2. REDÉMARRER LE DÉMON, seul remède quand il refuse les sessions
           (« Failed to create CaptureSession »).
        3. SE RELANCER SOI-MÊME. Après un redémarrage du démon, le client
           Argus de CE processus ne rouvre plus jamais de session : 474
           tentatives du watchdog en échec, aucun « VI capture setup complete »
           côté noyau. Seul un processus neuf repart — d'où l'exec, qui garde
           le même environnement et la même ligne de commande.

        Appelé depuis un thread HTTP : la séquence tourne dans son propre
        thread et ne touche aux widgets que par signal.
        """
        def sequence():
            self._camera_action.emit("stop")
            time.sleep(1.5)          # laisser le pipeline se fermer
            subprocess.run(
                ["sudo", "-n", "/usr/bin/systemctl", "restart", "nvargus-daemon"],
                capture_output=True, text=True)
            time.sleep(1.5)          # laisser le démon se remettre en écoute
            # Pas de cleanup torque ici (contrairement à EXIT) : on répare la
            # caméra, on ne couche pas le robot. Le pilote perd sa session le
            # temps du redémarrage, donc le failsafe arrête la marche — c'est
            # exactement ce qu'on veut.
            os.execv(sys.executable, [sys.executable] + sys.argv)

        threading.Thread(target=sequence, daemon=True).start()
        return "caméra relancée — le logiciel redémarre, image dans ~15 s"

    def _stream_detections(self) -> list:
        """Source détections du SSE (appelée depuis les threads HTTP)."""
        ts, dets = self._last_detections
        # Périmées = détection stoppée (stop_detection n'émet pas de liste
        # vide) : ne pas laisser des boîtes figées chez les clients distants.
        if time.monotonic() - ts > 1.0:
            return []
        return dets
