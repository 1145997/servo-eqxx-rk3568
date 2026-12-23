#!/bin/bash
# Reinstallation des prerequis Hexapod sur une Jetson Orin Nano fraiche
# (apres un reflash JetPack). Idempotent. Usage : sudo ./deploy/setup-jetson.sh
#
# Etapes : paquets apt, dependances Python (pip systeme), groupes, install.sh
# (udev + services systemd + lanceur bureau), puis support manette DS4 Bluetooth.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
REAL_USER="${SUDO_USER:-will}"

if [[ $EUID -ne 0 ]]; then
    echo "ERREUR : lancer avec sudo  ->  sudo ./deploy/setup-jetson.sh"
    exit 1
fi

echo "[1/5] Paquets apt..."
apt-get update
apt-get install -y \
    build-essential cmake git curl python3 python3-pip python3-dev \
    python3-gi gstreamer1.0-tools \
    gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad

echo "[2/5] Dependances Python (python3 systeme)..."
# PEP 668 : sur Ubuntu 24.04 (JetPack 7.x) le python systeme est "externally
# managed" -> pip exige --break-system-packages. Sur 22.04 (JetPack 6.x) ce
# flag n existe pas. On le passe seulement si le marqueur EXTERNALLY-MANAGED
# est present. (Alternative plus propre = venv, mais il faudrait alors adapter
# ExecStart dans les .service.)
PIP_FLAGS=""
if ls /usr/lib/python3*/EXTERNALLY-MANAGED >/dev/null 2>&1; then
    PIP_FLAGS="--break-system-packages"
fi
pip3 install $PIP_FLAGS -r "$PROJECT_DIR/requirements.txt"

echo "[3/5] Groupes (acces serie + manette)..."
usermod -aG dialout,input "$REAL_USER"
echo "  $REAL_USER ajoute a dialout,input (re-login requis pour effet)"

echo "[4/5] udev + services systemd + lanceur bureau..."
"$SCRIPT_DIR/install.sh"

echo "[5/5] Manette DS4 en Bluetooth (driver hid-playstation + BlueZ)..."
# Le kernel L4T 6.8 n a pas hid-sony/hid-playstation -> la DS4 ne marche pas en
# BT sans ce fix (build du module + ClassicBondedOnly=false). cf. le script.
# Non-fatal : un echec (reseau, kernel non matche) ne casse pas le reste du setup.
if "$SCRIPT_DIR/setup-ds4-bluetooth.sh"; then
    echo "  DS4 BT pret (reste a appairer la manette)"
else
    echo "  AVERTISSEMENT: setup DS4 BT echoue -> relancer: sudo $SCRIPT_DIR/setup-ds4-bluetooth.sh"
fi

echo ""
echo "Termine. Re-login (pour les groupes), puis branche le Servo2040."
echo "Manette DS4 : appairer + rendre persistant en une fois ->  sudo ./deploy/persist-ds4-key.sh"
echo "             (apres : un simple appui PS reconnecte ; depannage -> ./deploy/repair-ds4.sh)"
