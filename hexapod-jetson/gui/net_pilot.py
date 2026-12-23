"""Pont pilote réseau (PLAN_DEPORT_VIDEO étape 5).

WS /input (stream_server) → NetworkGamepadSource → GamepadThread (mapping,
deadzones, dispatch, pump — l'aval existant, inchangé) → TCP 8888.

Le pont ouvre son PROPRE socket TCP vers le moteur C++ (HexapodConnection,
même classe que le CLI) au lieu de passer par le tcp_client partagé de la
GUI : le pilote web est ainsi un client distinct aux yeux du failsafe de
l'étape 1 — ses battements n'arment que lui, et sa déconnexion ne coupe que
lui (règle du §9 du plan). Fermer le WS ferme ce socket → mécanisme 1 du
failsafe, comme un débranchement de manette locale.

Écarts assumés avec le pilotage local (documentés au plan) :
  - Options (menu de remap) : non câblé — le menu est une dialog Qt sur
    l'écran de la Jetson, invisible pour un pilote distant ;
  - PS appui long ("quit") : ne ferme PAS la GUI (un pilote distant perdrait
    caméra et flux sans recours) — il termine la session de pilotage web
    (walkclear + setclear, le client peut se reconnecter).
"""

import threading

from controller import DEFAULT_MAPPING
from controller.gamepad import HexapodConnection

from .gamepad_net import NetworkGamepadSource
from .gamepad_remap import assigner, lire
from .gamepad_thread import GamepadThread


class NetPilotBridge:
    """Callbacks input_open/input_state/input_closed pour StreamServer.

    Appelés séquentiellement depuis le thread WS de la session active (le
    serveur n'accepte qu'un pilote à la fois) ; le lock ne protège que le
    recouvrement open/close entre deux sessions successives.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 8888,
                 mapping_path: str = str(DEFAULT_MAPPING),
                 on_mapping_changed=None):
        self._host = host
        self._port = port
        self._mapping_path = mapping_path
        # Prévenu après un remappage : la manette branchée sur la Jetson lit le
        # MÊME fichier et doit se recharger aussi (source unique).
        self._on_mapping_changed = on_mapping_changed
        self._lock = threading.Lock()
        self._conn = None
        self._source = None
        self._thread = None
        # Dernière action DISPATCHÉE par le pont (donc après application du
        # mapping) : l'appli l'affiche en surimpression. Le compteur permet au
        # client de distinguer deux fois la même action.
        self._action = ""
        self._action_seq = 0

    # ── Callbacks StreamServer ──

    def on_open(self) -> bool:
        with self._lock:
            self._teardown()
            conn = HexapodConnection(self._host, self._port)
            if not conn.connect():
                return False   # moteur C++ injoignable → 503 côté WS

            def sink(cmd: str):
                # Draine la télémétrie broadcast (10 Hz) que le moteur envoie à
                # tous ses clients : sans lecture, le tampon finirait par
                # bloquer le thread télémétrie C++. Les battements (≥ 5 Hz)
                # garantissent un drain régulier même stick immobile.
                sock = conn.sock
                if sock is not None:
                    try:
                        while sock.recv(4096):
                            pass
                    except (BlockingIOError, InterruptedError):
                        pass
                    except OSError:
                        pass
                conn.send(cmd)

            source = NetworkGamepadSource()
            thread = GamepadThread(None, self._mapping_path,
                                   source=source, command_sink=sink,
                                   action_sink=self._note_action)
            thread.start()
            self._conn, self._source, self._thread = conn, source, thread
            return True

    def on_state(self, state: dict):
        source, thread = self._source, self._thread
        if source is None or thread is None:
            return False
        if thread.isFinished():
            # PS appui long distant (ou erreur) : le thread s'est arrêté seul
            # après walkclear/setclear. False → le serveur ferme la session WS,
            # le client peut se reconnecter (nouvelle session propre).
            return False
        source.push_state(state)
        return None

    def send_command(self, cmd: str) -> bool:
        """Commande du menu de l'appli, envoyée sur le socket DU PILOTE : le
        moteur voit le même client que les mouvements, donc le failsafe garde
        une identité de pilote cohérente."""
        conn = self._conn
        if conn is None or not conn.connected:
            return False
        return conn.send(cmd)

    def mapping(self) -> list:
        """Touches actuelles, pour l'onglet MANETTE de l'appli."""
        return lire(self._mapping_path)

    def set_mapping(self, action: str, index: int) -> str:
        """Assigne la touche `index` (standard W3C) à `action`. Retourne ""
        si c'est fait, sinon la raison du refus.

        Le mapping est rechargé À CHAUD des deux côtés : le thread du pilote
        distant (sans couper sa session, cf. reload_mapping) et celui de la
        manette locale. Sans ça, un remappage n'aurait d'effet qu'au prochain
        redémarrage — l'utilisateur croirait que le menu ne fait rien."""
        raison = assigner(self._mapping_path, action, index)
        if raison:
            return raison
        thread = self._thread
        if thread is not None:
            thread.reload_mapping()
        if self._on_mapping_changed is not None:
            self._on_mapping_changed()
        return ""

    def _note_action(self, action: str):
        self._action = action
        self._action_seq += 1

    def last_action(self) -> dict:
        """Pour le SSE : dernière action et son numéro d'ordre."""
        return {"nom": self._action, "seq": self._action_seq}

    def on_closed(self):
        with self._lock:
            self._teardown()

    # ── interne ──

    def _teardown(self):
        # close() de la source → poll() lève OSError → run() envoie
        # walkclear + setclear sur le socket dédié avant de finir.
        if self._source is not None:
            self._source.close()
        if self._thread is not None:
            self._thread.wait(1500)
        if self._conn is not None:
            self._conn.close()
        self._conn = self._source = self._thread = None
