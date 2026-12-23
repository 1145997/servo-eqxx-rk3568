#!/bin/bash
# Rend le bond Bluetooth de la manette DS4 PERSISTANT (survit au reboot).
#
# Probleme : le DS4 transmet sa cle de liaison avec store_hint=0, donc BlueZ
# refuse de l'ecrire sur le disque -> Bonded: no, et le bond est perdu a chaque
# extinction (re-appairage requis a chaque boot). Solution : capturer la cle via
# btmon pendant un re-appairage et l'ecrire nous-memes dans /var/lib/bluetooth,
# pour que BlueZ la recharge au demarrage et que l'appui PS reconnecte tout seul.
#
# Usage : sudo ./deploy/persist-ds4-key.sh [MAC]
# Pendant l'execution un re-appairage est demande (PS+Share -> double-flash).
set -uo pipefail

[[ $EUID -eq 0 ]] || { echo "ERREUR : lance avec sudo  ->  sudo ./deploy/persist-ds4-key.sh"; exit 1; }
command -v btmon >/dev/null || { echo "btmon absent -> apt-get install -y bluez"; exit 1; }

MAC="${1:-1C:96:5A:67:9B:6F}"
ADAPTER="$(ls /var/lib/bluetooth 2>/dev/null | grep -E '^[0-9A-F:]{17}$' | head -1)"
[[ -n "$ADAPTER" ]] || { echo "ERREUR : aucun adaptateur dans /var/lib/bluetooth"; exit 1; }
DIR="/var/lib/bluetooth/$ADAPTER/$MAC"
INFO="$DIR/info"
SNOOP="$(mktemp /tmp/ds4-XXXXXX.btsnoop)"
trap 'rm -f "$SNOOP"' EXIT

echo "Adaptateur : $ADAPTER"
echo "Manette    : $MAC"
echo ""

# 1. Capture btmon en arriere-plan (voit l'evenement 'Link Key Notification').
btmon -w "$SNOOP" >/dev/null 2>&1 &
BTMON=$!
sleep 1

# 2. Re-appairage propre : genere une NOUVELLE cle, captee par btmon.
bluetoothctl remove "$MAC" >/dev/null 2>&1 || true
read -rp ">>> Mets la DS4 en appairage (PS+Share -> double-flash blanc), puis ENTREE... "
bluetoothctl --timeout 15 scan on >/dev/null 2>&1
bluetoothctl pair "$MAC"    || true
bluetoothctl trust "$MAC"   || true
bluetoothctl connect "$MAC" || true
sleep 2

# 3. Stop capture.
kill "$BTMON" 2>/dev/null || true
wait "$BTMON" 2>/dev/null || true

# 4. Extraire cle (32 hex) + type depuis la capture.
KEY="$(btmon -r "$SNOOP" 2>/dev/null | grep -i 'link key:' | tail -1 | awk '{print $NF}' | tr 'a-f' 'A-F')"
TYPEHEX="$(btmon -r "$SNOOP" 2>/dev/null | grep -i 'key type:' | tail -1 | grep -oE '0x[0-9a-fA-F]+' | tail -1)"
echo ""
echo "Cle capturee : ${KEY:-(rien)}"
echo "Type         : ${TYPEHEX:-(rien)}"
if [[ -z "$KEY" || ${#KEY} -ne 32 ]]; then
    echo "ECHEC : cle non capturee (32 hex attendus)."
    echo "        Le bond reste non persistant -> utilise deploy/repair-ds4.sh a chaque boot."
    exit 1
fi
TYPE=$(( ${TYPEHEX:-0x05} ))

# 5. Attendre que BlueZ ait (re)cree le repertoire du device, puis injecter [LinkKey].
for _ in 1 2 3 4 5; do [[ -f "$INFO" ]] && break; sleep 1; done
[[ -f "$INFO" ]] || { echo "ECHEC : $INFO introuvable apres pairage"; exit 1; }

if grep -q '^\[LinkKey\]' "$INFO"; then
    echo "[LinkKey] deja present dans $INFO -> deja persistant, rien a faire."
else
    cp -n "$INFO" "$INFO.orig" 2>/dev/null || true
    printf '\n[LinkKey]\nKey=%s\nType=%s\nPINLength=0\n' "$KEY" "$TYPE" >> "$INFO"
    echo "[LinkKey] ecrit dans $INFO (sauvegarde: $INFO.orig)"
fi

# 6. Recharger BlueZ et verifier.
systemctl restart bluetooth
sleep 3
echo ""
echo "=== Etat apres persistance ==="
bluetoothctl info "$MAC" | grep -E 'Paired|Bonded|Connected' || true
echo ""
echo "Si 'Bonded: yes' -> reboote puis appuie PS SEUL : la manette doit reconnecter sans rien."
echo "Si ca echoue au reboot -> le store_hint gagne ; rabats-toi sur repair-ds4.sh."
