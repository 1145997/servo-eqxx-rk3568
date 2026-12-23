#!/bin/bash
# Re-appaire la manette DS4 (DualShock 4, Sony 054C:05C4) en Bluetooth sur la
# Jetson. A lancer quand la manette ne se reconnecte pas toute seule.
#
# Pourquoi c'est parfois necessaire : le DS4 transmet sa cle de liaison avec
# store_hint=0, donc BlueZ ne la persiste pas par defaut -> apres une extinction
# le bond est perdu (Paired/Bonded: no) et l'appui PS ne suffit plus. Ce script
# refait un appairage propre en une commande. Pour ne plus avoir a le relancer a
# chaque boot, voir persist-ds4-key.sh (rend le bond persistant).
# Cf. setup-ds4-bluetooth.sh + memoire ds4-bluetooth-broken-jetpack7.
#
# Usage : ./deploy/repair-ds4.sh [MAC]   (pas besoin de sudo)
set -uo pipefail

MAC="${1:-1C:96:5A:67:9B:6F}"

# Etat propre : sans bond persistant, une entree en cache peut bloquer le re-pairage.
bluetoothctl remove "$MAC" >/dev/null 2>&1 || true

if [[ -t 0 ]]; then
    read -rp ">>> Mets la DS4 en appairage (PS+Share ~3s -> double-flash blanc), puis ENTREE... "
fi

echo ">>> Scan (15s)..."
bluetoothctl --timeout 15 scan on >/dev/null 2>&1

echo ">>> Pairage / trust / connect..."
bluetoothctl pair "$MAC"    || true
bluetoothctl trust "$MAC"   || true
bluetoothctl connect "$MAC" || true

echo ""
if bluetoothctl info "$MAC" | grep -q "Connected: yes"; then
    echo "OK : manette connectee. (GUI onglet Manette -> Rafraichir si besoin.)"
else
    echo "Echec. Verifie le double-flash et relance, ou : sudo systemctl restart bluetooth"
    exit 1
fi
