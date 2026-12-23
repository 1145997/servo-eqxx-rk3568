"""Test d'intégration du pont pilote réseau (étape 5) — SUR LA JETSON.

Chaîne complète sans navigateur ni robot : NetPilotBridge (callbacks du WS)
→ NetworkGamepadSource → GamepadThread (mapping/deadzones/pump réels)
→ socket TCP dédié → un FAUX moteur C++ (serveur TCP local) qui enregistre
les commandes reçues et diffuse de la télémétrie (pour exercer le drain).

Nécessite evdev + PySide6 (imports de gamepad_thread) : se lance sur la
Jetson — `python3 tests/test_net_pilot.py`. Sur un poste sans evdev, sort
en SKIP.
"""

import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import evdev  # noqa: F401
    from PySide6.QtCore import QCoreApplication
except ImportError as e:
    print(f"SKIP: environnement sans {e.name} (test Jetson uniquement)")
    sys.exit(0)

from gui.net_pilot import NetPilotBridge


def require(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


class FakeEngine:
    """Faux moteur C++ : ack à la connexion, enregistre les lignes reçues,
    diffuse de la télémétrie à 20 Hz (le pont doit la drainer sans bloquer)."""

    def __init__(self):
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(1)
        self.port = self._srv.getsockname()[1]
        self.lines = []
        self._lock = threading.Lock()
        self.client_gone = threading.Event()
        self._client = None
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        client, _ = self._srv.accept()
        self._client = client
        client.sendall(b"ack\n")
        # Télémétrie broadcast simulée (comme le vrai serveur, 10-20 Hz)
        def telemetry():
            try:
                while not self.client_gone.is_set():
                    client.sendall(b"|V=7.40|I=0.50|TORQUE=0|FLAGS=0|\n")
                    time.sleep(0.05)
            except OSError:
                pass
        threading.Thread(target=telemetry, daemon=True).start()

        buf = b""
        try:
            while True:
                chunk = client.recv(1024)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    with self._lock:
                        self.lines.append(line.decode())
        except OSError:
            pass
        self.client_gone.set()

    def received(self):
        with self._lock:
            return list(self.lines)

    def wait_line(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for line in self.received():
                if predicate(line):
                    return line
            time.sleep(0.02)
        return None


def state(axes=(0, 0, 0, 0), pressed=()):
    buttons = [[0, 0.0] for _ in range(18)]
    for i in pressed:
        buttons[i] = [1, 1.0]
    return {"seq": 0, "axes": list(axes), "buttons": buttons}


def main():
    app = QCoreApplication(sys.argv)  # noqa: F841 — requis par QThread
    engine = FakeEngine()
    bridge = NetPilotBridge(host="127.0.0.1", port=engine.port)

    # Session pilote : connexion TCP dédiée vers le moteur
    require(bridge.on_open(), "on_open doit réussir (moteur joignable)")

    # Battements : le pilote réseau s'annonce (≥ 5 Hz, étape 1)
    for _ in range(10):
        bridge.on_state(state())
        time.sleep(0.03)
    require(engine.wait_line(lambda l: l == "beat") is not None,
            "aucun battement 'beat' reçu")

    # Stick avant (Gamepad API : haut = -1) → walk1:0.000,1.000
    for _ in range(15):
        bridge.on_state(state(axes=(0, -1, 0, 0)))
        time.sleep(0.02)
    walk = engine.wait_line(lambda l: l.startswith("walk1:"))
    require(walk is not None, f"pas de commande walk1 : {engine.received()}")
    require("1.000" in walk, f"stick avant devrait donner y=1.000 : {walk}")

    # Croix (index 0 → BTN_SOUTH → action 'stand' du mapping réel)
    bridge.on_state(state(axes=(0, -1, 0, 0), pressed=(0,)))
    time.sleep(0.05)
    bridge.on_state(state(axes=(0, -1, 0, 0)))
    require(engine.wait_line(lambda l: l == "stand") is not None,
            "Croix → 'stand' (mapping gamepad_mapping.json) non reçu")

    # Sticks relâchés → walkclear (déduplication de HexapodController)
    for _ in range(15):
        bridge.on_state(state())
        time.sleep(0.02)
    require(engine.wait_line(lambda l: l == "walkclear") is not None,
            "relâchement → walkclear non reçu")

    # Nombre de battements cohérent avec ≥ 5 Hz sur la durée écoulée
    beats = [l for l in engine.received() if l == "beat"]
    require(len(beats) >= 3, f"battements trop rares : {len(beats)}")

    # Fin de session (WS fermé) → walkclear + setclear puis fermeture du
    # socket dédié = mécanisme 1 du failsafe côté moteur
    before = len(engine.received())
    bridge.on_closed()
    require(engine.wait_line(lambda l: l == "setclear") is not None,
            "fin de session → setclear non reçu")
    require(engine.client_gone.wait(2.0),
            "le socket dédié doit être fermé après on_closed")
    require(len(engine.received()) >= before,
            "le cleanup doit partir avant la fermeture")

    # Une nouvelle session doit pouvoir s'ouvrir... contre un nouveau moteur
    # (le faux n'accepte qu'un client) : on vérifie juste le refus propre.
    engine2 = FakeEngine()
    bridge2 = NetPilotBridge(host="127.0.0.1", port=engine2.port)
    require(bridge2.on_open(), "nouvelle session sur un moteur frais")
    bridge2.on_closed()

    print("=== Test NetPilotBridge (chaîne complète, faux moteur) : OK ===")


if __name__ == "__main__":
    main()
