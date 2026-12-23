#!/usr/bin/env python3
"""Le moteur C++ peut-il etre redemarre sans faire tomber le robot ?

_Derniere mise a jour : 2026-08-21_

    exit 0 = sur, on peut redemarrer
    exit 1 = occupe, surtout pas

POURQUOI CE SCRIPT EXISTE. Chez fit-tracker, `systemctl restart` est anodin.
Ici il ne l'est pas : la sequence d'arret de `main.cpp` coupe le relais
(`walk.set_torque_state(false)` puis `serial.send_relay(false)`), donc les 18
servos lachent d'un coup. Redemarrer pendant que l'hexapode est debout, c'est
le faire s'ecrouler — depuis un PC, en poussant un commit, sans le voir.

CE QU'ON REGARDE. Le moteur diffuse a 10 Hz sur le TCP 8888 une ligne de la
forme :

    |V=..|I=..|TOUCH=..|SERVO=..|TORQUE=0|MODE=..|GAIT=..|STANCE=none|INPUT=..|FLAGS=0|

Deux champs suffisent a decider :
  - `TORQUE=1`      le relais alimente les servos ;
  - `STANCE!=none`  une pose est active (stand / sit / calibpos), donc le
                    moteur envoie des positions.

L'un ou l'autre veut dire « le robot fait quelque chose » : on ne redemarre pas.

Cas particulier : si la connexion echoue, c'est que le moteur ne tourne pas.
Il n'y a alors rien a faire tomber — c'est sur.
"""

import re
import socket
import sys

HOST = "127.0.0.1"
PORT = 8888
TIMEOUT_S = 3.0


def read_telemetry(host: str = HOST, port: int = PORT) -> str | None:
    """Renvoie la premiere ligne de telemetrie recue, ou None."""
    try:
        sock = socket.create_connection((host, port), TIMEOUT_S)
    except OSError:
        return None

    sock.settimeout(TIMEOUT_S)
    buf = b""
    try:
        # Le serveur envoie d'abord "ack", puis la telemetrie a 10 Hz : deux
        # ou trois lectures suffisent largement.
        for _ in range(5):
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
            for line in buf.decode(errors="replace").splitlines():
                if line.startswith("|V="):
                    return line
    except OSError:
        pass
    finally:
        sock.close()
    return None


def blocking_reason(line: str) -> str | None:
    """Renvoie la raison de ne pas redemarrer, ou None si c'est sur."""
    torque = re.search(r"\|TORQUE=(\d+)\|", line)
    if torque and torque.group(1) != "0":
        return "torque actif (servos alimentes)"

    stance = re.search(r"\|STANCE=([^|]*)\|", line)
    if stance and stance.group(1) != "none":
        return f"pose active (STANCE={stance.group(1)})"

    return None


def main() -> int:
    line = read_telemetry()
    if line is None:
        print("moteur injoignable — rien a faire tomber, redemarrage sur")
        return 0

    reason = blocking_reason(line)
    if reason:
        print(f"redemarrage refuse : {reason}")
        return 1

    print("robot au repos — redemarrage sur")
    return 0


if __name__ == "__main__":
    sys.exit(main())
