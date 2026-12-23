"""Onglet "Manette" : detection live des manettes evdev, activation
toggle, preview des sticks/boutons, status connexion. Le widget gere son
propre QThread interne ; le main_window se contente de connecter les
signaux command_to_send -> tcp_client.send et active_changed -> joystick
virtuel disabled."""

import json
from pathlib import Path

from PySide6.QtCore import Qt, Signal, Slot, QTimer
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QComboBox, QGroupBox, QProgressBar, QFormLayout,
    QCheckBox, QStackedWidget, QListWidget, QListWidgetItem,
    QDialog, QTableWidget, QTableWidgetItem, QHeaderView, QDialogButtonBox,
)

from .gamepad_thread import GamepadThread
from .gamepad_detect import detect_gamepads
# Libellés touches/actions : mêmes tables que le menu de l'appli distante,
# pour que les deux interfaces nomment les choses pareil (source unique).
from .gamepad_remap import (
    LIBELLES as _DS4_BUTTON_NAMES,
    LIBELLES_ACTION as _ACTION_LABELS,
    assigner_touche,
)
from . import app_settings
from .theme import (
    COL_GREEN, COL_RED, COL_YELLOW, COL_BLUE, COL_SUBTEXT, COL_PEACH,
    COL_TEXT, COL_BG, COL_SURFACE, COL_OVERLAY, COL_PANEL, COL_SEP,
    COL_BLUE_DIM, COL_FRAME_BG, COL_PANEL_GRAD_TOP, COL_PANEL_GRAD_BOT,
    COL_TEAL,
)


DEFAULT_MAPPING = Path(__file__).parent.parent / "controller" / "gamepad_mapping.json"
DEVICE_REFRESH_MS = 1500  # poll evdev 1.5s pour rafraichir la combo

# Traduction code evdev -> nom physique sur la DS4 (driver hid-playstation,
# kernel 6.8 JP7.x). Codes semantiques. Cf. memoire ds4-bluetooth-broken-jetpack7.
_DS4_AXIS_NAMES = {
    "ABS_X": "L-stick X",
    "ABS_Y": "L-stick Y",
    "ABS_RX": "R-stick X",
    "ABS_RY": "R-stick Y",
    "ABS_Z": "L2 (gachette)",
    "ABS_RZ": "R2 (gachette)",
}

# Labels pour les axes logiques (cote walk engine).
_AXIS_ACTION_LABELS = {
    "walk_x": "Walk lateral (gauche/droite)",
    "walk_y": "Walk avant/arriere",
    "body_rotate": "Rotation corps (yaw)",
    "body_pitch": "Inclinaison corps (pitch)",
}


class _StickBar(QProgressBar):
    """Barre horizontale [-1, 1] avec curseur centre. Visuel pour preview stick."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(-100, 100)
        self.setValue(0)
        self.setTextVisible(True)
        self.setFormat("%p%")
        self.setMaximumHeight(18)

    def set_normalized(self, val: float):
        v = max(-1.0, min(1.0, val))
        self.setValue(int(v * 100))


class GamepadWidget(QWidget):
    """Panel onglet Manette : detection + activation + preview live."""

    # Forward du signal du thread interne, pour que main_window connecte
    # directement -> tcp_client.send sans avoir a connaitre le thread.
    follow_hold = Signal(bool)  # relais de l'homme-mort du thread
    command_to_send = Signal(str)

    # Indique si le controle manette est actif (pour griser le joystick virtuel)
    active_changed = Signal(bool)

    # Demande d'arret complet (bouton PS) : relaye vers main_window pour faire
    # le meme cleanup + fermeture que le bouton EXIT.
    quit_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread: GamepadThread | None = None
        self._active = False
        self._menu_dialog: ControllerMenuDialog | None = None  # menu actif (anti double-ouverture)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(10, 14, 10, 10)

        # --- Selection device ---
        dev_group = QGroupBox("Manette detectee")
        dev_layout = QVBoxLayout(dev_group)
        dev_layout.setSpacing(8)

        self._device_combo = QComboBox()
        self._device_combo.setMinimumHeight(28)
        dev_layout.addWidget(self._device_combo)

        info_row = QHBoxLayout()
        self._refresh_btn = QPushButton("Rafraichir")
        self._refresh_btn.clicked.connect(self._refresh_devices)
        info_row.addWidget(self._refresh_btn)
        info_row.addStretch()
        self._device_status = QLabel()
        info_row.addWidget(self._device_status)
        dev_layout.addLayout(info_row)

        layout.addWidget(dev_group)

        # --- Activation ---
        self._toggle_btn = QPushButton("Activer le controle manette")
        self._toggle_btn.setCheckable(True)
        self._toggle_btn.setMinimumHeight(40)
        self._toggle_btn.clicked.connect(self._on_toggle)
        layout.addWidget(self._toggle_btn)

        # Parametres globaux. Memes reglages que la page "Parametres" du menu
        # manette (appui Options) : source unique = app_settings. Editables a la
        # souris ici, a la manette via le menu. Les deux vues restent synchro
        # (la GUI rafraichit ces controles quand le menu manette se ferme).
        settings_group = QGroupBox("Parametres")
        sform = QFormLayout(settings_group)
        sform.setSpacing(8)

        self._connect_combo = QComboBox()
        for label, val in [("Lance la GUI complete", "gui"),
                           ("Lance le pilotage seul", "pilot"),
                           ("Ne rien lancer", "none")]:
            self._connect_combo.addItem(label, val)
        self._connect_combo.setToolTip(
            "Ce que fait le watcher de session quand une manette se connecte.\n"
            "Pilotage seul = controller/gamepad.py headless (sans fenetre GUI)."
        )
        self._connect_combo.currentIndexChanged.connect(self._on_connect_combo)
        sform.addRow("A la connexion", self._connect_combo)

        self._pshold_combo = QComboBox()
        for v in app_settings.QUIT_HOLD_CHOICES:
            self._pshold_combo.addItem(f"{v:.1f} s", v)
        self._pshold_combo.setToolTip(
            "Duree de maintien du bouton PS pour declencher l'arret complet."
        )
        self._pshold_combo.currentIndexChanged.connect(self._on_pshold_combo)
        sform.addRow("Appui PS avant arret", self._pshold_combo)

        self._autoact_cb = QCheckBox("Activer la manette a l'ouverture de la GUI")
        self._autoact_cb.toggled.connect(self._on_autoact_toggled)
        sform.addRow("", self._autoact_cb)

        layout.addWidget(settings_group)
        self._refresh_settings_controls()

        # --- Preview live ---
        preview_group = QGroupBox("Preview live")
        preview_layout = QFormLayout(preview_group)
        preview_layout.setSpacing(6)

        self._bars = {}
        for name, label in [
            ("walk_x", "Walk X"), ("walk_y", "Walk Y"),
            ("body_rotate", "Body yaw"), ("body_pitch", "Body pitch"),
        ]:
            bar = _StickBar()
            self._bars[name] = bar
            preview_layout.addRow(label, bar)

        layout.addWidget(preview_group)

        # --- Etat logique ---
        state_group = QGroupBox("Etat")
        state_layout = QFormLayout(state_group)
        state_layout.setSpacing(4)

        self._gait_label = QLabel("—")
        self._gait_label.setStyleSheet(f"color: {COL_BLUE}; font-weight: bold")
        state_layout.addRow("Gait", self._gait_label)

        self._mode_label = QLabel("—")
        self._mode_label.setStyleSheet(f"color: {COL_PEACH}; font-weight: bold")
        state_layout.addRow("Mode", self._mode_label)

        self._race_label = QLabel("inactif")
        state_layout.addRow("Race trigger", self._race_label)

        self._last_action_label = QLabel("—")
        self._last_action_label.setStyleSheet(f"color: {COL_SUBTEXT}")
        state_layout.addRow("Derniere action", self._last_action_label)

        layout.addWidget(state_group)

        # --- Mapping (lecture seule, généré depuis le JSON) ---
        layout.addWidget(self._build_mapping_view(DEFAULT_MAPPING))

        layout.addStretch()

        # --- Polling devices pour auto-detect ---
        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self._refresh_devices)
        self._refresh_timer.start(DEVICE_REFRESH_MS)
        self._refresh_devices()  # premier remplissage

        # Auto-activation au démarrage si une manette est déjà détectée.
        # Délai 200ms pour laisser main_window finir ses connexions de
        # signaux (command_to_send → tcp.send) avant que le thread démarre
        # et envoie ses premiers events.
        if self._device_combo.currentData() is not None:
            QTimer.singleShot(200, self._auto_activate)

    def _auto_activate(self):
        """Active le contrôle manette si une est détectée et qu'on n'est
        pas déjà actif. Appelé au démarrage de la GUI uniquement (pas
        à chaque rafraîchissement) pour éviter le re-toggle inopportun.
        Gaté par le réglage `gamepad_autoactivate`."""
        if not app_settings.gamepad_autoactivate():
            return
        if (self._toggle_btn.isEnabled()
                and not self._toggle_btn.isChecked()
                and self._device_combo.currentData() is not None):
            self._toggle_btn.setChecked(True)
            self._start_thread()

    # --- Mapping view (read-only) ---

    def _build_mapping_view(self, mapping_path: Path) -> QGroupBox:
        """Construit un cadre montrant chaque entrée du mapping JSON :
        contrôle physique (Carre, X, L1, etc.) + action (stand, gait_prev,
        etc.). Lecture seule pour V1 ; édition prévue plus tard (étape 2
        phase 2 : GUI key-bindings editor)."""
        group = QGroupBox("Mapping de la manette")
        grid = QGridLayout(group)
        grid.setSpacing(4)
        grid.setContentsMargins(8, 12, 8, 8)
        grid.setColumnStretch(0, 0)
        grid.setColumnStretch(1, 1)

        try:
            with open(mapping_path) as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            grid.addWidget(QLabel(f"Erreur de chargement : {e}"), 0, 0, 1, 2)
            return group

        row = 0

        def add_row(physical: str, action_label: str):
            nonlocal row
            phys_lbl = QLabel(physical)
            phys_lbl.setStyleSheet(f"color: {COL_BLUE}; font-weight: bold")
            act_lbl = QLabel(action_label)
            act_lbl.setStyleSheet(f"color: {COL_SUBTEXT}")
            grid.addWidget(phys_lbl, row, 0)
            grid.addWidget(act_lbl, row, 1)
            row += 1

        # Sticks (axes)
        for axis_logical, cfg in data.get("axes", {}).items():
            code = cfg.get("code", "?")
            physical = _DS4_AXIS_NAMES.get(code, code)
            action_text = _AXIS_ACTION_LABELS.get(axis_logical, axis_logical)
            add_row(physical, action_text)

        # Boutons
        for cfg in data.get("buttons", {}).values():
            code = cfg.get("code", "?")
            physical = _DS4_BUTTON_NAMES.get(code, code)
            action = cfg.get("action", "?")
            action_text = _ACTION_LABELS.get(action, action)
            add_row(physical, action_text)

        # D-pad
        dpad_dir_label = {
            ("ABS_HAT0Y", -1): "D-pad ↑",
            ("ABS_HAT0Y", 1): "D-pad ↓",
            ("ABS_HAT0X", -1): "D-pad ←",
            ("ABS_HAT0X", 1): "D-pad →",
        }
        for cfg in data.get("dpad", {}).values():
            axis_code = cfg.get("axis", "?")
            value = int(cfg.get("value", 0))
            physical = dpad_dir_label.get((axis_code, value), f"{axis_code}={value}")
            action = cfg.get("action", "?")
            if action.startswith("mode:"):
                action_text = f"Mode {action.split(':', 1)[1]}"
            else:
                action_text = _ACTION_LABELS.get(action, action)
            add_row(physical, action_text)

        return group

    # --- Device discovery ---

    def _refresh_devices(self):
        """Met a jour la combo des devices. Conserve la selection si toujours valide."""
        current_path = self._device_combo.currentData()
        devices = detect_gamepads()

        self._device_combo.blockSignals(True)
        self._device_combo.clear()
        if not devices:
            self._device_combo.addItem("(aucune manette detectee)", None)
            self._device_combo.setEnabled(False)
            self._toggle_btn.setEnabled(False)
            self._device_status.setText("")
        else:
            self._device_combo.setEnabled(True)
            for path, name in devices:
                self._device_combo.addItem(f"{name}  ({path})", path)
            # Restaurer la selection precedente si possible
            if current_path:
                for i in range(self._device_combo.count()):
                    if self._device_combo.itemData(i) == current_path:
                        self._device_combo.setCurrentIndex(i)
                        break
            self._toggle_btn.setEnabled(True)
            self._device_status.setText(
                f"<span style='color:{COL_GREEN}'>{len(devices)} detectee(s)</span>"
            )
        self._device_combo.blockSignals(False)

    # --- Activation / desactivation du thread ---

    @Slot()
    def _on_toggle(self):
        if self._toggle_btn.isChecked():
            self._start_thread()
        else:
            self._stop_thread()

    @Slot(int)
    def _on_connect_combo(self, _idx: int):
        """Action a la connexion manette (lue par le watcher de session)."""
        app_settings.set_setting("gamepad_connect_action", self._connect_combo.currentData())

    @Slot(int)
    def _on_pshold_combo(self, _idx: int):
        """Duree d'appui long PS (relue par le thread manette a son demarrage)."""
        app_settings.set_setting("quit_hold_seconds", float(self._pshold_combo.currentData()))

    @Slot(bool)
    def _on_autoact_toggled(self, checked: bool):
        """Auto-activation de la manette a l'ouverture de la GUI."""
        app_settings.set_setting("gamepad_autoactivate", bool(checked))

    def _refresh_settings_controls(self):
        """Recharge les widgets de reglages depuis app_settings (apres edition
        via le menu manette). Bloque les signaux pour ne pas reecrire."""
        action = app_settings.gamepad_connect_action()
        hold = app_settings.quit_hold_seconds()
        autoact = app_settings.gamepad_autoactivate()
        for w in (self._connect_combo, self._pshold_combo, self._autoact_cb):
            w.blockSignals(True)
        i = self._connect_combo.findData(action)
        if i >= 0:
            self._connect_combo.setCurrentIndex(i)
        j = self._pshold_combo.findData(hold)
        if j < 0 and self._pshold_combo.count() > 0:
            # Tolerance float : prendre le choix le plus proche de la valeur.
            j = min(range(self._pshold_combo.count()),
                    key=lambda k: abs(float(self._pshold_combo.itemData(k)) - hold))
        if j >= 0:
            self._pshold_combo.setCurrentIndex(j)
        self._autoact_cb.setChecked(autoact)
        for w in (self._connect_combo, self._pshold_combo, self._autoact_cb):
            w.blockSignals(False)

    def _start_thread(self):
        path = self._device_combo.currentData()
        if not path:
            self._toggle_btn.setChecked(False)
            return
        self._thread = GamepadThread(path, str(DEFAULT_MAPPING), self)
        self._thread.command_to_send.connect(self.command_to_send.emit)
        self._thread.axis_changed.connect(self._on_axis)
        self._thread.button_pressed.connect(self._on_button)
        self._thread.state_changed.connect(self._on_state)
        self._thread.device_disconnected.connect(self._on_disconnected)
        self._thread.error.connect(self._on_error)
        self._thread.remap_menu_requested.connect(self._open_controller_menu)
        self._thread.quit_requested.connect(self.quit_requested.emit)
        self._thread.follow_hold.connect(self.follow_hold.emit)
        self._thread.start()
        self._set_active(True)
        self._toggle_btn.setText("Desactiver le controle manette")

    def reload_mapping(self):
        """Relit le mapping dans le thread manette local. Appelé quand l'appli
        distante remappe une touche : les deux pilotes partagent le fichier,
        la manette branchée ici doit suivre sans rebrancher. Ne fait que poser
        un flag → appelable depuis un thread non-Qt (handler HTTP)."""
        if self._thread is not None:
            self._thread.reload_mapping()

    def _stop_thread(self):
        if self._thread is not None:
            self._thread.stop()
            self._thread.wait(1000)
            self._thread = None
        self._set_active(False)
        self._toggle_btn.setText("Activer le controle manette")
        self._toggle_btn.setChecked(False)
        # Reset preview
        for bar in self._bars.values():
            bar.set_normalized(0)
        self._gait_label.setText("—")
        self._mode_label.setText("—")
        self._race_label.setText("inactif")

    def _set_active(self, active: bool):
        if active != self._active:
            self._active = active
            self.active_changed.emit(active)

    def shutdown(self):
        """Arret propre appele depuis main_window au close."""
        self._refresh_timer.stop()
        self._stop_thread()

    # --- Slots du thread ---

    @Slot(str, float)
    def _on_axis(self, name: str, value: float):
        bar = self._bars.get(name)
        if bar:
            bar.set_normalized(value)

    @Slot(str)
    def _on_button(self, action: str):
        self._last_action_label.setText(action)

    @Slot(dict)
    def _on_state(self, state: dict):
        self._gait_label.setText(state.get("gait_label", "?"))
        self._mode_label.setText(state.get("mode", "?"))
        race = state.get("race_active", False)
        if race:
            self._race_label.setText(
                f"<span style='color:{COL_YELLOW};font-weight:bold'>actif (R2)</span>"
            )
        else:
            self._race_label.setText("inactif")

    @Slot()
    def _on_disconnected(self):
        self._last_action_label.setText("manette deconnectee")
        self._stop_thread()

    @Slot(str)
    def _on_error(self, msg: str):
        self._last_action_label.setText(
            f"<span style='color:{COL_RED}'>erreur: {msg}</span>"
        )
        self._stop_thread()

    @Slot()
    def _open_controller_menu(self):
        """Options pressed → ouvre le menu manette (racine : Mapping / Parametres).
        Si déjà ouvert, no-op (le menu lui-même gere le 2e Options : retour ou
        fermeture)."""
        if self._thread is None:
            return
        if self._menu_dialog is not None:
            return  # déjà ouvert
        self._thread.set_menu_active(True)
        self._menu_dialog = ControllerMenuDialog(str(DEFAULT_MAPPING), self._thread, parent=self)
        self._menu_dialog.exec()
        self._menu_dialog = None
        self._thread.set_menu_active(False)
        # Les reglages ont pu changer via la page Parametres -> resync les
        # controles souris de l'onglet.
        self._refresh_settings_controls()
        # Relancer le thread : recharge le mapping (rebind eventuel) ET la duree
        # d'appui PS (lue au demarrage du thread).
        if self._active:
            self._stop_thread()
            QTimer.singleShot(200, self._restart_after_menu)

    def _restart_after_menu(self):
        """Re-toggle pour relancer le thread avec le nouveau mapping / reglages."""
        if not self._toggle_btn.isChecked():
            self._toggle_btn.setChecked(True)
        self._start_thread()


class ControllerMenuDialog(QDialog):
    """Menu manette multi-pages (style jeu video), ouvert par Options.

    Page racine : liste de sous-menus. On entre avec X (Croix), on revient
    avec O (Cercle) ou Options.
      - Mapping    : rebinder les controles (capture du prochain input).
      - Parametres : reglages globaux (connexion manette, appui PS,
                     auto-activation), valeur changee avec D-pad gauche/droite
                     ou X.

    Navigation manette :
      D-pad haut/bas       : deplace la selection (auto-repeat si maintenu)
      D-pad gauche/droite  : change la valeur (page Parametres)
      X (Croix)            : entrer / valider / changer la valeur
      O (Cercle) / Options : retour (sous-page -> racine, racine -> fermer)
    """

    PAGE_ROOT = 0
    PAGE_MAPPING = 1
    PAGE_SETTINGS = 2

    def __init__(self, mapping_path: str, thread, parent=None):
        super().__init__(parent)
        self._mapping_path = mapping_path
        self._thread = thread
        self._capturing_for = None  # ((section, key), btn) en cours de capture
        self._data = {}

        # Reglages de la page Parametres. Source unique = app_settings ; chaque
        # entree = liste de (valeur, label affiche). L'ordre des choix donne le
        # sens du cyclage (D-pad droite / X = suivant, D-pad gauche = precedent).
        self._settings_defs = [
            {
                "key": "gamepad_connect_action",
                "label": "A la connexion manette",
                "choices": [("gui", "Lance la GUI complete"),
                            ("pilot", "Lance le pilotage seul"),
                            ("none", "Ne rien lancer")],
            },
            {
                "key": "quit_hold_seconds",
                "label": "Appui PS avant arret",
                "choices": [(v, f"{v:.1f} s") for v in app_settings.QUIT_HOLD_CHOICES],
            },
            {
                "key": "gamepad_autoactivate",
                "label": "Manette active au lancement",
                "choices": [(True, "Oui"), (False, "Non")],
            },
        ]

        self.setWindowTitle("Menu manette")
        # Taille ~85% de la fenetre parent, centree (comme l'ancien remap).
        top = parent.window() if parent is not None else None
        if top is not None:
            w = int(top.width() * 0.85)
            h = int(top.height() * 0.85)
            self.resize(w, h)
            geo = top.geometry()
            self.move(geo.x() + (geo.width() - w) // 2,
                      geo.y() + (geo.height() - h) // 2)
        else:
            self.resize(900, 600)

        self.setStyleSheet(f"""
            QDialog {{
                background-color: qlineargradient(
                    x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COL_BG}, stop:1 {COL_PANEL_GRAD_BOT}
                );
            }}
            QLabel {{ color: {COL_TEXT}; }}
        """)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 16, 16, 16)

        self._title = QLabel("MENU MANETTE")
        self._title.setStyleSheet(f"""
            color: {COL_BLUE};
            font-size: 18px;
            font-weight: bold;
            letter-spacing: 2px;
            padding: 4px 0;
            border-bottom: 1px solid {COL_BLUE_DIM};
        """)
        layout.addWidget(self._title)

        self._status = QLabel("")
        self._status.setStyleSheet(f"color: {COL_SUBTEXT}; padding: 4px;")
        layout.addWidget(self._status)

        self._stack = QStackedWidget()
        self._stack.addWidget(self._build_root_page())      # PAGE_ROOT
        self._stack.addWidget(self._build_mapping_page())   # PAGE_MAPPING
        self._stack.addWidget(self._build_settings_page())  # PAGE_SETTINGS
        layout.addWidget(self._stack)

        # Boutons souris : Retour (sous-pages) + Fermer.
        btn_row = QHBoxLayout()
        self._back_btn = QPushButton("Retour")
        self._back_btn.clicked.connect(self._show_root)
        self._back_btn.setVisible(False)
        btn_row.addWidget(self._back_btn)
        btn_row.addStretch()
        btn_box = QDialogButtonBox(QDialogButtonBox.Close)
        btn_box.rejected.connect(self.reject)
        btn_row.addWidget(btn_box)
        layout.addLayout(btn_row)

        # Signaux du thread manette.
        self._thread.control_captured.connect(self._on_control_captured)
        self._thread.remap_menu_requested.connect(self._on_options_pressed)
        self._thread.nav_pressed.connect(self._on_nav)
        self._thread.nav_released.connect(self._on_nav_released)

        # Auto-repeat D-pad haut/bas (defile en continu si maintenu).
        self._nav_repeat_dir: str | None = None
        self._nav_repeat_timer = QTimer(self)
        self._nav_repeat_timer.setInterval(120)
        self._nav_repeat_timer.timeout.connect(self._nav_repeat_tick)

        self._load_and_populate()
        self._show_root()

    # --- Construction des pages ---

    def _styled_list(self) -> QListWidget:
        lst = QListWidget()
        lst.setSelectionMode(QListWidget.SingleSelection)
        lst.setFocusPolicy(Qt.NoFocus)
        lst.setStyleSheet(f"""
            QListWidget {{
                background-color: {COL_PANEL_GRAD_BOT};
                border: 1.5px solid {COL_BLUE_DIM};
                border-radius: 10px;
                color: {COL_TEXT};
                outline: none;
                font-size: 15px;
            }}
            QListWidget::item {{
                padding: 14px 18px;
                border-bottom: 1px solid {COL_SEP};
            }}
            QListWidget::item:selected {{
                background-color: {COL_OVERLAY};
                color: {COL_BLUE};
            }}
        """)
        return lst

    def _build_root_page(self) -> QWidget:
        self._root_list = self._styled_list()
        self._root_list.addItem(QListWidgetItem("Mapping   —   rebinder les boutons"))
        self._root_list.addItem(
            QListWidgetItem("Parametres   —   connexion, appui PS, auto-activation"))
        # Clic souris simple = entrer dans le sous-menu (a la manette : X).
        self._root_list.itemClicked.connect(lambda _i: self._enter_selected_root())
        return self._root_list

    def _build_settings_page(self) -> QWidget:
        self._settings_list = self._styled_list()
        for _d in self._settings_defs:
            self._settings_list.addItem(QListWidgetItem(""))
        # Double-clic souris = cycle la valeur (la manette utilise gauche/droite/X).
        self._settings_list.itemDoubleClicked.connect(lambda _i: self._change_setting(+1))
        return self._settings_list

    def _build_mapping_page(self) -> QWidget:
        self._table = QTableWidget()
        self._table.setColumnCount(3)
        self._table.setHorizontalHeaderLabels(["Action", "Controle actuel", ""])
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.Fixed)
        hh.resizeSection(2, 130)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(40)
        self._table.setAlternatingRowColors(True)
        self._table.setSelectionBehavior(QTableWidget.SelectRows)
        self._table.setSelectionMode(QTableWidget.SingleSelection)
        self._table.setEditTriggers(QTableWidget.NoEditTriggers)
        self._table.setShowGrid(False)
        self._table.setStyleSheet(f"""
            QTableWidget {{
                background-color: {COL_PANEL_GRAD_BOT};
                alternate-background-color: {COL_BG};
                border: 1.5px solid {COL_BLUE_DIM};
                border-radius: 10px;
                color: {COL_TEXT};
                gridline-color: transparent;
                outline: none;
            }}
            QTableWidget::item {{
                padding: 2px 10px;
                border: none;
            }}
            QTableWidget::item:selected {{
                background-color: {COL_OVERLAY};
                color: {COL_BLUE};
            }}
            QHeaderView::section {{
                background-color: transparent;
                color: {COL_BLUE};
                padding: 6px 10px;
                border: none;
                border-bottom: 1px solid {COL_BLUE_DIM};
                font-weight: bold;
                text-transform: uppercase;
                letter-spacing: 2px;
                font-size: 12px;
            }}
            QHeaderView {{
                background-color: transparent;
            }}
        """)
        return self._table

    # --- Transitions de page ---

    def _current_page(self) -> int:
        return self._stack.currentIndex()

    def _show_root(self):
        self._cancel_capture()
        self._stop_repeat()
        self._stack.setCurrentIndex(self.PAGE_ROOT)
        self._title.setText("MENU MANETTE")
        self._status.setText("D-pad haut/bas : naviguer    X : entrer    O : fermer")
        self._back_btn.setVisible(False)
        if self._root_list.currentRow() < 0:
            self._root_list.setCurrentRow(0)

    def _show_mapping(self):
        self._stop_repeat()
        self._stack.setCurrentIndex(self.PAGE_MAPPING)
        self._title.setText("MAPPING")
        self._status.setText("D-pad haut/bas : choisir    X : rebinder    O : retour")
        self._back_btn.setVisible(True)
        if self._table.rowCount() > 0 and self._table.currentRow() < 0:
            self._table.selectRow(0)

    def _show_settings(self):
        self._stop_repeat()
        self._refresh_settings_items()
        self._stack.setCurrentIndex(self.PAGE_SETTINGS)
        self._title.setText("PARAMETRES")
        self._status.setText(
            "D-pad haut/bas : choisir    gauche/droite ou X : changer    O : retour")
        self._back_btn.setVisible(True)
        if self._settings_list.currentRow() < 0:
            self._settings_list.setCurrentRow(0)

    def _enter_selected_root(self):
        if self._root_list.currentRow() == 1:
            self._show_settings()
        else:
            self._show_mapping()

    # --- Page Parametres ---

    def _setting_index(self, d: dict) -> int:
        """Index du choix courant pour un reglage (tolerant aux float)."""
        val = app_settings.get_setting(d["key"])
        for i, (v, _label) in enumerate(d["choices"]):
            if isinstance(v, float):
                try:
                    if abs(v - float(val)) < 1e-6:
                        return i
                except (TypeError, ValueError):
                    continue
            elif v == val:
                return i
        return 0

    def _refresh_settings_items(self):
        row = self._settings_list.currentRow()
        for i, d in enumerate(self._settings_defs):
            choice_label = d["choices"][self._setting_index(d)][1]
            self._settings_list.item(i).setText(f"{d['label']} :    ◄ {choice_label} ►")
        if row >= 0:
            self._settings_list.setCurrentRow(row)

    def _change_setting(self, delta: int):
        row = self._settings_list.currentRow()
        if not (0 <= row < len(self._settings_defs)):
            return
        d = self._settings_defs[row]
        idx = (self._setting_index(d) + delta) % len(d["choices"])
        new_val, new_label = d["choices"][idx]
        app_settings.set_setting(d["key"], new_val)
        self._refresh_settings_items()
        self._status.setText(f"{d['label']} : {new_label}")

    # --- Navigation manette ---

    @Slot(str)
    def _on_nav(self, direction: str):
        if self._capturing_for is not None:
            return  # capture en cours : seul O / Options agit (annule)
        page = self._current_page()
        if direction in ("up", "down"):
            self._move_current(-1 if direction == "up" else +1)
            self._nav_repeat_dir = direction
            self._nav_repeat_timer.start()
        elif direction == "cancel":
            self._back_or_close()
        elif page == self.PAGE_ROOT:
            if direction == "select":
                self._enter_selected_root()
        elif page == self.PAGE_MAPPING:
            if direction == "select":
                self._rebind_selected()
        elif page == self.PAGE_SETTINGS:
            if direction in ("left", "right", "select"):
                self._change_setting(-1 if direction == "left" else +1)

    @Slot(str)
    def _on_nav_released(self, axis: str):
        if axis == "up_down":
            self._stop_repeat()

    @Slot()
    def _nav_repeat_tick(self):
        if self._nav_repeat_dir == "up":
            self._move_current(-1)
        elif self._nav_repeat_dir == "down":
            self._move_current(+1)

    def _stop_repeat(self):
        self._nav_repeat_dir = None
        self._nav_repeat_timer.stop()

    def _move_current(self, delta: int):
        page = self._current_page()
        if page == self.PAGE_MAPPING:
            self._move_table(delta)
        elif page == self.PAGE_ROOT:
            self._move_list(self._root_list, delta)
        elif page == self.PAGE_SETTINGS:
            self._move_list(self._settings_list, delta)

    @staticmethod
    def _move_list(lst: QListWidget, delta: int):
        n = lst.count()
        if n == 0:
            return
        cur = lst.currentRow()
        if cur < 0:
            cur = 0
        lst.setCurrentRow(max(0, min(n - 1, cur + delta)))

    def _move_table(self, delta: int):
        n = self._table.rowCount()
        if n == 0:
            return
        cur = self._table.currentRow()
        if cur < 0:
            cur = 0
        new_row = max(0, min(n - 1, cur + delta))
        self._table.selectRow(new_row)
        self._table.scrollToItem(self._table.item(new_row, 0))

    def _back_or_close(self):
        if self._capturing_for is not None:
            self._cancel_capture()
            return
        if self._current_page() != self.PAGE_ROOT:
            self._show_root()
        else:
            self.accept()

    @Slot()
    def _on_options_pressed(self):
        self._back_or_close()

    # --- Page Mapping (rebind) ---

    def _load_and_populate(self):
        try:
            with open(self._mapping_path) as f:
                self._data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            self._status.setText(f"Erreur chargement mapping : {e}")
            return
        self._build_table()

    def _build_table(self):
        self._table.setRowCount(0)

        def add_row(label: str, physical: str, ref: tuple):
            row = self._table.rowCount()
            self._table.insertRow(row)
            self._table.setItem(row, 0, QTableWidgetItem(label))
            self._table.setItem(row, 1, QTableWidgetItem(physical))
            btn = QPushButton("Rebinder")
            btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: qlineargradient(
                        x1:0, y1:0, x2:0, y2:1,
                        stop:0 #243858, stop:1 #182842
                    );
                    color: {COL_TEXT};
                    border: none;
                    border-radius: 6px;
                    padding: 4px 14px;
                    min-height: 22px;
                    letter-spacing: 1px;
                    font-weight: bold;
                    text-transform: uppercase;
                    font-size: 11px;
                }}
                QPushButton:hover {{
                    background-color: qlineargradient(
                        x1:0, y1:0, x2:0, y2:1,
                        stop:0 #2f4878, stop:1 #1f3260
                    );
                    color: {COL_BLUE};
                }}
                QPushButton:pressed {{
                    background-color: qlineargradient(
                        x1:0, y1:0, x2:0, y2:1,
                        stop:0 #182842, stop:1 #243858
                    );
                    color: {COL_BLUE};
                }}
            """)
            btn.clicked.connect(lambda _, r=ref, b=btn: self._start_capture(r, b))
            container = QWidget()
            container.setStyleSheet("QWidget { background-color: transparent; }")
            hl = QHBoxLayout(container)
            hl.setContentsMargins(8, 4, 8, 4)
            hl.addWidget(btn)
            self._table.setCellWidget(row, 2, container)

        for axis_logical, cfg in self._data.get("axes", {}).items():
            code = cfg.get("code", "?")
            physical = _DS4_AXIS_NAMES.get(code, code)
            label = _AXIS_ACTION_LABELS.get(axis_logical, axis_logical)
            add_row(label, physical, ("axes", axis_logical))

        for key, cfg in self._data.get("buttons", {}).items():
            action = cfg.get("action", "?")
            if action == "open_remap_menu":
                continue
            code = cfg.get("code", "?")
            physical = _DS4_BUTTON_NAMES.get(code, code)
            label = _ACTION_LABELS.get(action, action)
            add_row(label, physical, ("buttons", key))

        dpad_dir_label = {
            ("ABS_HAT0Y", -1): "D-pad ↑",
            ("ABS_HAT0Y", 1): "D-pad ↓",
            ("ABS_HAT0X", -1): "D-pad ←",
            ("ABS_HAT0X", 1): "D-pad →",
        }
        for key, cfg in self._data.get("dpad", {}).items():
            action = cfg.get("action", "?")
            if action.startswith("mode:"):
                label = f"Mode {action.split(':', 1)[1]}"
            else:
                label = _ACTION_LABELS.get(action, action)
            axis_code = cfg.get("axis", "?")
            value = int(cfg.get("value", 0))
            physical = dpad_dir_label.get((axis_code, value), f"{axis_code}={value}")
            add_row(label, physical, ("dpad", key))

    def _start_capture(self, ref: tuple, btn):
        if self._capturing_for is not None:
            return
        self._capturing_for = (ref, btn)
        btn.setText("Appuyez...")
        self._status.setText("Appuyez sur un controle pour cette action. O / Options annule.")
        self._thread.set_capture_mode(True)

    def _cancel_capture(self):
        if self._capturing_for is None:
            return
        _ref, btn = self._capturing_for
        self._capturing_for = None
        self._thread.set_capture_mode(False)
        btn.setText("Rebinder")
        self._status.setText("Capture annulee.")

    def _rebind_selected(self):
        row = max(0, self._table.currentRow())
        container = self._table.cellWidget(row, 2)
        if container is not None:
            for child in container.findChildren(QPushButton):
                child.click()
                break

    @Slot(str, str)
    def _on_control_captured(self, code_name: str, type_: str):
        if self._capturing_for is None:
            return
        (section, key), btn = self._capturing_for
        self._capturing_for = None
        self._thread.set_capture_mode(False)
        btn.setText("Rebinder")

        if section == "axes":
            if type_ == "button":
                self._status.setText(f"Erreur : {code_name} est un bouton, pas un axe.")
                return
            self._data["axes"][key]["code"] = code_name
            try:
                with open(self._mapping_path, "w") as f:
                    json.dump(self._data, f, indent=4)
            except OSError as e:
                self._status.setText(f"Erreur sauvegarde : {e}")
                return
        else:
            # Boutons et D-pad passent par le module partage avec l'appli
            # Android : memes regles (Options verrouille, echange des touches
            # en cas de conflit) et une seule implementation qui ecrit dans
            # gamepad_mapping.json.
            if type_ in ("axis_pos", "axis_neg"):
                self._status.setText(f"Erreur : {code_name} est un axe, pas une touche.")
                return
            action = self._data[section][key].get("action", "")
            raison = assigner_touche(self._mapping_path, action, code_name)
            if raison:
                self._status.setText(f"Refuse : {raison}.")
                return

        self._thread.reload_mapping()   # effet immediat, sans fermer le menu
        self._load_and_populate()
        self._status.setText(f"OK : {code_name} assigne.")

    # --- Cleanup ---

    def _disconnect_thread(self):
        self._thread.set_capture_mode(False)
        for sig, slot in (
            (self._thread.control_captured, self._on_control_captured),
            (self._thread.remap_menu_requested, self._on_options_pressed),
            (self._thread.nav_pressed, self._on_nav),
            (self._thread.nav_released, self._on_nav_released),
        ):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._stop_repeat()

    def reject(self):
        self._disconnect_thread()
        super().reject()

    def accept(self):
        self._disconnect_thread()
        super().accept()
