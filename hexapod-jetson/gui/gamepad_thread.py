"""QThread qui lit la manette evdev et traduit en commandes TCP via signaux Qt.

Reutilise la logique de controller/gamepad.py (HexapodController, GamepadMapping,
normalize_axis, apply_deadzone). La difference cle : au lieu d'envoyer
directement via socket, on emet le signal `command_to_send(str)` qui est
connecte au tcp_client de la GUI - donc un seul socket TCP partage avec la
GUI au lieu de deux clients distincts.
"""

import select
import time

from PySide6.QtCore import QThread, Signal

import evdev
from evdev import ecodes

from controller import (
    HexapodController, GamepadMapping, GAIT_LABELS,
    normalize_axis, apply_deadzone,
)
from . import app_settings

SEND_INTERVAL = 0.02  # 50Hz pump des sticks
QUIT_HOLD_S = 1.5     # defaut anti-accident ; surcharge par app_settings.quit_hold_seconds()
BEAT_INTERVAL = 0.15  # battement "beat" du pilote reseau (>= 5 Hz, failsafe etape 1)


class EvdevGamepadSource:
    """Source d'événements manette LOCALE : evdev + grab + touchpad DS4.

    Étape 5 (PLAN_DEPORT_VIDEO) : tout ce qui est spécifique au matériel local
    vit ici ; GamepadThread.run() ne consomme que des triplets
    (type, code, value). L'équivalent réseau est
    gui/gamepad_net.py::NetworkGamepadSource (alimenté par le WS /input).

    poll() lève OSError quand la manette disparaît (débranchée) — le thread
    traduit en device_disconnected. Le touchpad reste optionnel : sa perte
    n'arrête jamais la manette.
    """

    wants_beat = False  # client historique : ne s'annonce pas au failsafe (2.6)

    def __init__(self, device_path: str):
        self._device_path = device_path
        self._device = None
        self._touchpad = None

    def open(self):
        self._device = evdev.InputDevice(self._device_path)
        try:
            self._device.grab()
        except OSError:
            pass  # deja grabbe par un autre process, on continue en best-effort

        # Touchpad DS4 : device evdev distinct de la manette (hid-playstation en
        # crée trois : manette, Motion Sensors, Touchpad). On l'ouvre en plus
        # pour récupérer son clic (BTN_LEFT), sinon il serait invisible ici.
        # Facultatif : son absence ne doit jamais empêcher la manette de marcher.
        try:
            for p in evdev.list_devices():
                d = evdev.InputDevice(p)
                if d.path != self._device.path and d.uniq \
                        and d.uniq == self._device.uniq \
                        and "touchpad" in d.name.lower():
                    self._touchpad = d
                    break
                d.close()
        except Exception:
            self._touchpad = None

    def abs_info(self):
        try:
            return dict(self._device.capabilities()[ecodes.EV_ABS])
        except KeyError:
            return {}

    def poll(self, timeout_s):
        fds = [self._device.fd] + ([self._touchpad.fd] if self._touchpad else [])
        r, _, _ = select.select(fds, [], [], timeout_s)
        events = []
        if self._touchpad is not None and self._touchpad.fd in r:
            try:
                for ev in self._touchpad.read():
                    events.append((ev.type, ev.code, ev.value))
            except OSError:
                pass  # touchpad perdu : on continue à la manette seule
        if self._device.fd in r:
            for ev in self._device.read():  # OSError propage = manette perdue
                events.append((ev.type, ev.code, ev.value))
        return events

    def fresh(self):
        return True   # présence physique : pas de notion de fraîcheur

    def take_resync(self):
        return False

    def close(self):
        if self._device is None:
            return
        try:
            self._device.ungrab()
            self._device.close()
        except OSError:
            pass


class GamepadThread(QThread):
    """Thread evdev -> signaux Qt. Cycle de vie :
    1. start() ouvre le device + grab exclusif
    2. boucle event loop interne emet les signaux au main thread
    3. stop() demande arret propre, run() ferme le device
    """

    # Commande TCP a envoyer (la GUI connecte ce signal a tcp_client.send)
    command_to_send = Signal(str)

    # Sticks normalises [-1..1] apres deadzone, emis a 50Hz pour le preview live
    axis_changed = Signal(str, float)  # name = walk_x / walk_y / body_rotate / body_pitch

    # Bouton appuye (preview "derniere action")
    # Homme-mort du suivi de cible : True tant que le bouton est MAINTENU.
    # Le thread ne fait que rapporter l'état ; la décision d'envoyer des
    # commandes appartient à main_window (sécurité centralisée).
    follow_hold = Signal(bool)

    button_pressed = Signal(str)

    # Etat logique du HexapodController (gait courant, mode, race)
    state_changed = Signal(dict)

    # Manette debranchee / device disparu
    device_disconnected = Signal()

    # Erreur fatale (open device, mapping load...)
    error = Signal(str)

    # User a appuyé sur Options : ouvrir le menu de remap GUI
    remap_menu_requested = Signal()

    # User a appuyé sur "quit" (PS) : demande d'arret complet de l'hexapod
    # (= bouton EXIT de la GUI : torque off + fermeture). Relaye vers
    # main_window via GamepadWidget.quit_requested.
    quit_requested = Signal()

    # Mode capture (pour rebind) : prochain event KEY ou ABS est intercepté
    # et émis via control_captured(code_name, type) au lieu de dispatcher
    # l'action normale. Le code_name est le nom evdev (ex: "BTN_A", "ABS_X").
    # type vaut "button", "axis_pos", "axis_neg" ou "dpad".
    control_captured = Signal(str, str)

    # Navigation dans le menu : émis pendant menu_active. Direction =
    # "up", "down", "left", "right", "select", "cancel".
    nav_pressed = Signal(str)
    # Émis quand le D-pad revient au centre (release) → la dialog peut
    # arrêter son auto-repeat. Direction = "up_down" (axe Y) ou "left_right" (axe X).
    nav_released = Signal(str)

    def __init__(self, device_path: str, mapping_path: str, parent=None,
                 *, source=None, command_sink=None, action_sink=None):
        """source : source d'événements à triplets (défaut : EvdevGamepadSource
        sur device_path). command_sink : destination des commandes TCP (défaut :
        le signal command_to_send → tcp_client partagé de la GUI). Le pilote
        réseau (gui/net_pilot.py) injecte une NetworkGamepadSource et un socket
        TCP dédié — pour que le failsafe C++ (étape 1) le voie comme un client
        distinct de la GUI."""
        super().__init__(parent)
        self._device_path = device_path
        self._mapping_path = mapping_path
        self._source = source
        self._command_sink = command_sink
        # Callback d'action DIRECT (et non un branchement sur le signal Qt) :
        # PySide ne retient qu'une reference faible vers un receveur non-Qt,
        # et le branchement mourait aussitot en silence (constate : le robot
        # executait bien l'action, mais le pont ne la voyait jamais).
        self._action_sink = action_sink
        self._stop = False
        self._capture_mode = False  # si true, intercepte le prochain event
        self._menu_active = False   # si true, ignore les actions normales
        self._reload_asked = False  # cf. reload_mapping()

    def set_capture_mode(self, enabled: bool):
        """Active/désactive le mode capture pour rebinding. Thread-safe (flag bool)."""
        self._capture_mode = enabled

    def reload_mapping(self):
        """Relit gamepad_mapping.json sans arrêter le thread (flag bool, pris
        en compte au tour de boucle suivant). Nécessaire pour le remappage
        depuis l'appli : redémarrer le thread fermerait le socket du pilote,
        que le failsafe (étape 1) interpréterait comme une déconnexion —
        walkclear en pleine marche pour un simple changement de touche."""
        self._reload_asked = True

    def set_menu_active(self, enabled: bool):
        """Pendant qu'un menu (remap) est ouvert : désactive l'envoi de
        commandes au robot. Seuls les events Options (fermer le menu) et
        capture (rebind) restent actifs."""
        self._menu_active = enabled

    def stop(self):
        self._stop = True

    def run(self):
        try:
            mapping = GamepadMapping(self._mapping_path)
            source = self._source or EvdevGamepadSource(self._device_path)
            source.open()
        except (OSError, ValueError, FileNotFoundError) as e:
            self.error.emit(f"Ouverture manette : {e}")
            return

        abs_info = source.abs_info()

        send = self._command_sink or self.command_to_send.emit
        controller = HexapodController(send)
        self._emit_state(controller)

        walk_x_code, walk_x_inv = mapping.axis("walk_x")
        walk_y_code, walk_y_inv = mapping.axis("walk_y")
        body_rot_code, body_rot_inv = mapping.axis("body_rotate")
        body_pitch_code, body_pitch_inv = mapping.axis("body_pitch")

        axis_state = {}
        last_send = 0.0
        last_beat = 0.0
        quit_press_t = None  # instant d'appui PS (None = relache) pour l'appui long
        quit_hold = app_settings.quit_hold_seconds()  # seuil appui long PS (relu a chaque appui)

        while not self._stop:
            if self._reload_asked:
                self._reload_asked = False
                try:
                    mapping = GamepadMapping(self._mapping_path)
                    walk_x_code, walk_x_inv = mapping.axis("walk_x")
                    walk_y_code, walk_y_inv = mapping.axis("walk_y")
                    body_rot_code, body_rot_inv = mapping.axis("body_rotate")
                    body_pitch_code, body_pitch_inv = mapping.axis("body_pitch")
                except (OSError, ValueError, KeyError) as e:
                    # Mapping illisible : on garde celui en mémoire plutôt que
                    # de laisser le pilote sans aucune touche.
                    self.error.emit(f"Rechargement mapping : {e}")

            # Source à triplets (evdev local OU réseau — étape 5). Le clic
            # touchpad DS4 arrive dans le même flux (la source evdev fusionne
            # ses devices) : il passe par le pipeline normal, donc désormais
            # gaté par le menu et capturable au rebind, comme le reste.
            try:
                events = source.poll(0.005)
            except OSError:
                self.device_disconnected.emit()
                break

            for etype, code, value in events:
                # Mode capture (rebind) : intercepter avant dispatch normal.
                # Exception : Options reste lié à open_remap_menu pour
                # pouvoir refermer le menu. Pas de capture sur Options.
                if self._capture_mode and etype == ecodes.EV_KEY and value == 1:
                    code_name = self._code_to_name(ecodes.EV_KEY, code)
                    if code_name == "BTN_START":  # Options : non remappable
                        # Laisser dispatcher normalement (= sortir du menu)
                        action = mapping.buttons.get(code)
                        if action == "open_remap_menu":
                            self.remap_menu_requested.emit()
                        continue
                    self.control_captured.emit(code_name, "button")
                    continue
                if self._capture_mode and etype == ecodes.EV_ABS:
                    # D-pad detection (HAT axis with value ±1)
                    if code in (ecodes.ABS_HAT0X, ecodes.ABS_HAT0Y) and value != 0:
                        code_name = self._code_to_name(ecodes.EV_ABS, code)
                        self.control_captured.emit(f"{code_name}={value}", "dpad")
                        continue
                    # Stick / trigger : capture si valeur significative (>0.5 normalisé)
                    norm = normalize_axis(code, value, abs_info)
                    if abs(norm) > 0.5:
                        code_name = self._code_to_name(ecodes.EV_ABS, code)
                        t = "axis_pos" if norm > 0 else "axis_neg"
                        self.control_captured.emit(code_name, t)
                        continue

                # Menu actif : émettre des events de navigation au lieu
                # de dispatcher les actions normales. Permet au user de
                # naviguer dans la dialog avec la manette directement.
                if self._menu_active:
                    if etype == ecodes.EV_KEY and value == 1:
                        # Comparaison sur code (robuste aux alias evdev :
                        # 304 = BTN_A == BTN_SOUTH, 305 = BTN_B == BTN_EAST).
                        # X (Croix) = valider/entrer, O (Cercle) = annuler/retour.
                        if mapping.buttons.get(code) == "open_remap_menu":
                            self.remap_menu_requested.emit()
                        elif code == ecodes.BTN_SOUTH:
                            self.nav_pressed.emit("select")
                        elif code == ecodes.BTN_EAST:
                            self.nav_pressed.emit("cancel")
                    elif etype == ecodes.EV_ABS:
                        if code == ecodes.ABS_HAT0Y:
                            if value < 0:
                                self.nav_pressed.emit("up")
                            elif value > 0:
                                self.nav_pressed.emit("down")
                            else:
                                self.nav_released.emit("up_down")
                        elif code == ecodes.ABS_HAT0X:
                            if value < 0:
                                self.nav_pressed.emit("left")
                            elif value > 0:
                                self.nav_pressed.emit("right")
                            else:
                                self.nav_released.emit("left_right")
                    continue  # autres events ignorés

                if etype == ecodes.EV_ABS:
                    axis_state[code] = normalize_axis(code, value, abs_info)
                    action = mapping.dpad.get((code, value))
                    if action:
                        self._dispatch_action(controller, action)
                elif etype == ecodes.EV_KEY:
                    action = mapping.buttons.get(code)
                    if action == "follow_hold":
                        # HOMME-MORT du suivi : on transmet l'état
                        # appuyé/relâché tel quel. Aucune commande n'est
                        # envoyée d'ici — c'est main_window qui décide,
                        # pour que la sécurité reste à un seul endroit.
                        self.follow_hold.emit(value == 1)
                        if value == 1:
                            self._annonce("follow_hold")
                    elif action == "race_hold":
                        controller.race_modifier(value == 1)
                        self._emit_state(controller)
                        if value == 1:
                            self._annonce("race_hold")
                    elif action == "open_remap_menu" and value == 1:
                        self.remap_menu_requested.emit()
                        self._annonce("open_remap_menu")
                    elif action == "quit":
                        # Appui LONG requis (anti-declenchement accidentel) :
                        # on memorise l'instant d'appui ; le quit est
                        # declenche dans la boucle quand PS est maintenu
                        # >= quit_hold. Relache avant -> annule. La duree
                        # est relue a chaque appui -> un changement de
                        # reglage (menu ou onglet) s'applique aussitot.
                        if value == 1:
                            quit_press_t = time.monotonic()
                            quit_hold = app_settings.quit_hold_seconds()
                            self._annonce("PS maintenu -> quitter...")
                        elif value == 0:
                            quit_press_t = None
                    elif action and value == 1:
                        self._dispatch_action(controller, action)

            # Menu actif : skip le pump périodique des sticks (pas de
            # commandes walk/body envoyées au robot pendant qu'on rebind).
            if self._menu_active:
                continue

            now = time.monotonic()
            # Appui long PS : declenche l'arret quand maintenu >= quit_hold.
            if quit_press_t is not None and now - quit_press_t >= quit_hold:
                quit_press_t = None
                self._dispatch_action(controller, "quit")
            if now - last_send >= SEND_INTERVAL:
                last_send = now

                # Trou de frames réseau (coupure watchdog C++ probable) : on
                # oublie les dernières valeurs envoyées pour que le pump
                # ré-émette l'état courant même si le stick n'a pas bougé —
                # sinon la déduplication laisserait le robot arrêté stick tenu
                # (cf. docs/PROTOCOL.md). No-op pour la source evdev.
                if source.take_resync():
                    controller.reset_state()

                wx = axis_state.get(walk_x_code, 0.0)
                wy = axis_state.get(walk_y_code, 0.0)
                if walk_x_inv: wx = -wx
                if walk_y_inv: wy = -wy
                wx = apply_deadzone(wx, mapping.dz_left)
                wy = apply_deadzone(wy, mapping.dz_left)

                rot = axis_state.get(body_rot_code, 0.0)
                pitch = axis_state.get(body_pitch_code, 0.0)
                if body_rot_inv: rot = -rot
                if body_pitch_inv: pitch = -pitch
                rot = apply_deadzone(rot, mapping.dz_right)
                pitch = apply_deadzone(pitch, mapping.dz_right)

                controller.update_walk(wx, wy)
                controller.update_body(rot, pitch)

                # Battement du pilote réseau (failsafe étape 1) : tant que les
                # frames client sont fraîches, "beat" ≥ 5 Hz annonce le pilote
                # au moteur C++. Frames taries → plus de battement → walkclear
                # côté moteur en 600 ms. La source evdev ne bat jamais (2.6).
                if source.wants_beat and source.fresh() \
                        and now - last_beat >= BEAT_INTERVAL:
                    last_beat = now
                    send("beat")

                # Preview live des sticks (apres deadzone)
                self.axis_changed.emit("walk_x", wx)
                self.axis_changed.emit("walk_y", wy)
                self.axis_changed.emit("body_rotate", rot)
                self.axis_changed.emit("body_pitch", pitch)

        # Cleanup propre : walkclear/setclear pour ne pas laisser l'hexapod en input residuel
        try:
            send("walkclear")
            send("setclear")
        except Exception:
            pass
        source.close()

    def _annonce(self, texte: str):
        """Action dispatchee : signal Qt pour la GUI, callback pour le pont."""
        self.button_pressed.emit(texte)
        if self._action_sink is not None:
            self._action_sink(texte)

    def _dispatch_action(self, controller, action: str):
        """Equivalent du handle_action CLI mais emet les signaux au lieu de print."""
        if action == "gait_prev":
            controller.cycle_gait(-1)
            self._emit_state(controller)
            self._annonce(f"gait_prev -> {GAIT_LABELS.get(controller.current_gait, '?')}")
        elif action == "gait_next":
            controller.cycle_gait(+1)
            self._emit_state(controller)
            self._annonce(f"gait_next -> {GAIT_LABELS.get(controller.current_gait, '?')}")
        elif action.startswith("mode:"):
            mode = action.split(":", 1)[1]
            controller.set_mode(mode)
            self._emit_state(controller)
            self._annonce(f"mode:{mode}")
        elif action == "quit":
            # Arret complet demande depuis la manette : on previent la GUI
            # (qui fera torque off + fermeture, comme le bouton EXIT) puis on
            # arrete proprement le thread.
            self.quit_requested.emit()
            self._stop = True
        else:
            controller.fire_action(action)
            self._annonce(action)

    def _emit_state(self, controller):
        self.state_changed.emit({
            "gait": controller.current_gait,
            "gait_label": GAIT_LABELS.get(controller.current_gait, "?"),
            "mode": controller.current_mode,
            "race_active": controller.race_active,
        })

    @staticmethod
    def _code_to_name(ev_type: int, code: int) -> str:
        """Inverse de resolve_ecode : retourne le nom evdev d'un code."""
        names = ecodes.bytype.get(ev_type, {}).get(code, str(code))
        # evdev renvoie un tuple OU une liste quand un code a plusieurs alias
        # (ex: 304 -> ('BTN_A', 'BTN_GAMEPAD', 'BTN_SOUTH')). Prendre le 1er.
        if isinstance(names, (list, tuple)):
            return names[0]
        return names
