#!/bin/bash
# Restaure le support manette DS4 (DualShock 4, Sony 054C:05C4) en BLUETOOTH
# sur Jetson Orin Nano / JetPack 7.x (kernel L4T 6.8).
#
# Pourquoi ce script : le kernel L4T 6.8 a CONFIG_HID_SONY / CONFIG_HID_PLAYSTATION
# DESACTIVES (ils etaient presents en JP6/5.15). Consequences sans ce fix :
#   - USB : la DS4 marche quand meme via hid-generic.
#   - Bluetooth : elle s'appaire mais AUCUN device input n'est cree.
# Deux corrections necessaires, faites ici :
#   1. compiler hid-playstation en module out-of-tree (gere la DS4 USB + BT en 6.8),
#      l'installer et l'auto-charger au boot ;
#   2. mettre ClassicBondedOnly=false dans /etc/bluetooth/input.conf, sinon BlueZ
#      rejette le HID de la DS4 ("Rejected connection from !bonded device" : la cle
#      d'appairage DS4 est store_hint=0, donc non "bonded" au sens strict).
#
# Idempotent. Usage : sudo ./deploy/setup-ds4-bluetooth.sh
# Apres : appairer la DS4 UNE fois (PS+Share -> double-flash) via la GUI (onglet
# Manette) ou bluetoothctl (scan on / pair <MAC> / trust <MAC> / connect <MAC>).
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "ERREUR : lancer avec sudo  ->  sudo ./deploy/setup-ds4-bluetooth.sh"
    exit 1
fi

KREL="$(uname -r)"
KVER_MM="$(uname -r | grep -oE '^[0-9]+\.[0-9]+')"   # ex: 6.8
DEST="/lib/modules/$KREL/updates"
KO="$DEST/hid-playstation.ko"

echo "[1/4] Driver hid-playstation (kernel $KREL)..."
if [[ -f "$KO" ]] && modinfo "$KO" 2>/dev/null | grep -q "vermagic: *$KREL"; then
    echo "  deja installe et compatible -> skip build"
else
    if [[ ! -e "/lib/modules/$KREL/build" ]]; then
        echo "  headers kernel absents -> apt-get install nvidia-l4t-kernel-headers"
        apt-get install -y nvidia-l4t-kernel-headers
    fi
    command -v gcc  >/dev/null || apt-get install -y build-essential
    command -v curl >/dev/null || apt-get install -y curl

    BUILD="$(mktemp -d)"
    trap 'rm -rf "$BUILD"' EXIT
    echo "  fetch source kernel v$KVER_MM (amont)..."
    curl -fsSL -o "$BUILD/hid-playstation.c" \
        "https://raw.githubusercontent.com/torvalds/linux/v${KVER_MM}/drivers/hid/hid-playstation.c"
    curl -fsSL -o "$BUILD/hid-ids.h" \
        "https://raw.githubusercontent.com/torvalds/linux/v${KVER_MM}/drivers/hid/hid-ids.h"
    printf 'obj-m += hid-playstation.o\n' > "$BUILD/Makefile"
    echo "  compilation (out-of-tree)..."
    make -C "/lib/modules/$KREL/build" M="$BUILD" modules
    install -d "$DEST"
    install -m 644 "$BUILD/hid-playstation.ko" "$KO"
    echo "  installe -> $KO"
fi

echo "[2/4] depmod + auto-load au boot..."
depmod -a "$KREL"
echo "hid-playstation" > /etc/modules-load.d/hid-playstation.conf
modprobe hid-playstation 2>/dev/null || true

echo "[3/4] BlueZ : ClassicBondedOnly=false..."
CONF=/etc/bluetooth/input.conf
if [[ -f "$CONF" ]]; then
    cp -n "$CONF" "$CONF.orig" 2>/dev/null || true
    if grep -qE "^#?ClassicBondedOnly=" "$CONF"; then
        sed -i 's/^#\?ClassicBondedOnly=.*/ClassicBondedOnly=false/' "$CONF"
    elif grep -qE "^\[General\]" "$CONF"; then
        sed -i '/^\[General\]/a ClassicBondedOnly=false' "$CONF"
    else
        printf '[General]\nClassicBondedOnly=false\n' >> "$CONF"
    fi
else
    printf '[General]\nClassicBondedOnly=false\n' > "$CONF"
fi
grep -nE "ClassicBondedOnly" "$CONF"

echo "[4/4] restart bluetooth..."
systemctl restart bluetooth

echo ""
echo "OK. Driver DS4 installe + BlueZ configure."
echo "Reste a APPAIRER la DS4 une fois. Recommande (appaire ET rend le bond persistant"
echo "pour que l'appui PS reconnecte seul a chaque boot) :"
echo "  sudo ./deploy/persist-ds4-key.sh"
echo "Sinon appairage simple (NON persistant -> a refaire a chaque boot) :"
echo "  bluetoothctl --timeout 15 scan on ; bluetoothctl pair <MAC> ; trust <MAC> ; connect <MAC>"
echo "Depannage si elle ne reconnecte plus un jour : ./deploy/repair-ds4.sh"
