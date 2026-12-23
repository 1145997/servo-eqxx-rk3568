#!/bin/bash
# Script de démarrage hexapod — lancé par systemd ou manuellement
# Usage: hexapod.sh [--tcp PORT] [--port DEVICE]

set -euo pipefail

HEXAPOD_DIR="/home/will/Applications/Hexapod"
HEXAPOD_BIN="${HEXAPOD_DIR}/build/hexapod"
SERIAL_PORT="/dev/servo2040"
TCP_PORT=8888

# Surcharges via arguments
while [[ $# -gt 0 ]]; do
    case "$1" in
        --tcp)  TCP_PORT="$2"; shift 2 ;;
        --port) SERIAL_PORT="$2"; shift 2 ;;
        *)      shift ;;
    esac
done

# Vérifier que le binaire existe
if [[ ! -x "$HEXAPOD_BIN" ]]; then
    echo "[hexapod.sh] Binaire introuvable: $HEXAPOD_BIN"
    echo "[hexapod.sh] Compilation..."
    cmake -B "${HEXAPOD_DIR}/build" -DCMAKE_BUILD_TYPE=Release "${HEXAPOD_DIR}"
    cmake --build "${HEXAPOD_DIR}/build" -j$(nproc)
fi

# Déterminer le port série
if [[ -e "$SERIAL_PORT" ]]; then
    echo "[hexapod.sh] Servo2040 détecté : $SERIAL_PORT"
else
    echo "[hexapod.sh] $SERIAL_PORT absent — mode simulation"
fi

# Lancer le programme
exec "$HEXAPOD_BIN" --port "$SERIAL_PORT" --tcp "$TCP_PORT"
