#!/bin/bash
# Script d'installation des services hexapod sur Raspberry Pi 5
# Usage: sudo ./deploy/install.sh
#
# Ce script :
# 1. Compile le programme C++ (si nécessaire)
# 2. Installe la règle udev pour /dev/servo2040
# 3. Installe les services systemd
# 4. Active le démarrage automatique

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

echo "══════════════════════════════════════════"
echo "  Installation Hexapod Controller"
echo "══════════════════════════════════════════"
echo "Répertoire projet : $PROJECT_DIR"
echo ""

# ── Vérifications ──

if [[ $EUID -ne 0 ]]; then
    echo "ERREUR : Ce script doit être lancé avec sudo"
    echo "  sudo ./deploy/install.sh"
    exit 1
fi

REAL_USER="${SUDO_USER:-will}"
echo "Utilisateur : $REAL_USER"

# ── 1. Compilation ──

echo ""
echo "[1/4] Compilation du programme C++..."
if [[ ! -f "$PROJECT_DIR/build/hexapod" ]]; then
    sudo -u "$REAL_USER" cmake -B "$PROJECT_DIR/build" \
        -DCMAKE_BUILD_TYPE=Release "$PROJECT_DIR"
    sudo -u "$REAL_USER" cmake --build "$PROJECT_DIR/build" -j$(nproc)
    echo "  Compilation terminée"
else
    echo "  Binaire déjà compilé — skip (relancer cmake pour recompiler)"
fi

# Vérifier
if [[ ! -x "$PROJECT_DIR/build/hexapod" ]]; then
    echo "ERREUR : Compilation échouée, binaire introuvable"
    exit 1
fi

# ── 2. Règle udev ──

echo ""
echo "[2/4] Installation de la règle udev..."
cp "$SCRIPT_DIR/99-servo2040.rules" /etc/udev/rules.d/
udevadm control --reload-rules
udevadm trigger
echo "  /etc/udev/rules.d/99-servo2040.rules installé"
echo "  Symlink /dev/servo2040 sera créé au branchement du Servo2040"

# ── 3. Services systemd ──

echo ""
echo "[3/4] Installation des services systemd..."
cp "$SCRIPT_DIR/hexapod.service" /etc/systemd/system/
cp "$SCRIPT_DIR/hexapod-gui.service" /etc/systemd/system/
systemctl daemon-reload
echo "  hexapod.service installé"
echo "  hexapod-gui.service installé"

# ── 4. Activation ──

echo ""
echo "[4/4] Activation des services..."
systemctl enable hexapod.service
echo "  hexapod.service activé (démarrage auto)"

# hexapod-gui.service reste present pour usage CLI optionnel, MAIS desactive
# du demarrage auto et du respawn on-failure — la GUI est lancee a la demande
# via le lanceur desktop. Sinon le bouton EXIT ne ferme jamais vraiment la
# GUI (systemd la respawn immediatement).
systemctl disable hexapod-gui.service 2>/dev/null || true
systemctl stop hexapod-gui.service 2>/dev/null || true
echo "  hexapod-gui.service desactive (lancement manuel uniquement)"

# ── 5. Lanceur desktop ──

echo ""
echo "[5/6] Installation du lanceur sur le bureau..."
DESKTOP_SRC="$SCRIPT_DIR/hexapod-gui.desktop"
USER_DESKTOP="/home/$REAL_USER/Desktop"
APPS_DIR="/home/$REAL_USER/.local/share/applications"

if [[ -f "$DESKTOP_SRC" ]]; then
    # Sur le bureau
    mkdir -p "$USER_DESKTOP"
    install -m 755 -o "$REAL_USER" -g "$REAL_USER" "$DESKTOP_SRC" "$USER_DESKTOP/"
    # Rendre le fichier trusted pour GNOME/KDE (certains DE demandent).
    if command -v gio >/dev/null 2>&1; then
        sudo -u "$REAL_USER" gio set "$USER_DESKTOP/hexapod-gui.desktop" \
            metadata::trusted true 2>/dev/null || true
    fi
    # Dans le menu applications
    mkdir -p "$APPS_DIR"
    install -m 644 -o "$REAL_USER" -g "$REAL_USER" "$DESKTOP_SRC" "$APPS_DIR/"
    if command -v update-desktop-database >/dev/null 2>&1; then
        sudo -u "$REAL_USER" update-desktop-database "$APPS_DIR" 2>/dev/null || true
    fi
    echo "  Lanceur deploye sur ~/Desktop et dans le menu Applications"
else
    echo "  AVERTISSEMENT : $DESKTOP_SRC absent — lanceur non installe"
fi

# ── 6. Watcher manette -> lance la GUI a la connexion ──

echo ""
echo "[6/6] Watcher manette (lance la GUI quand une manette se connecte)..."
AUTOSTART_SRC="$SCRIPT_DIR/hexapod-gamepad-autolaunch.desktop"
AUTOSTART_DIR="/home/$REAL_USER/.config/autostart"
if [[ -f "$AUTOSTART_SRC" ]]; then
    install -d -o "$REAL_USER" -g "$REAL_USER" "$AUTOSTART_DIR"
    install -m 644 -o "$REAL_USER" -g "$REAL_USER" "$AUTOSTART_SRC" "$AUTOSTART_DIR/"
    chmod +x "$SCRIPT_DIR/gamepad-autolaunch.py"
    echo "  Watcher actif au prochain login (~/.config/autostart)"
    echo "  Reglage 'A la connexion' (GUI / pilotage seul / rien) : onglet Manette"
    echo "  ou page Parametres du menu manette (appui Options sur la manette)"
else
    echo "  AVERTISSEMENT : $AUTOSTART_SRC absent — watcher non installe"
fi

# ── 7. Webhook de déploiement (push GitHub -> git pull) ──

echo ""
echo "[7/7] Webhook de déploiement automatique..."
WEBHOOK_ENV="/home/$REAL_USER/.config/hexapod-webhook.env"

if [[ ! -f "$WEBHOOK_ENV" ]]; then
    echo "  $WEBHOOK_ENV absent — service NON installé"
    echo "  Créer le secret d'abord :"
    echo "    umask 177 && printf 'GITHUB_WEBHOOK_SECRET=%s\\n' \\"
    echo "      \"\$(python3 -c 'import secrets; print(secrets.token_hex(32))')\" \\"
    echo "      > $WEBHOOK_ENV"
else
    # Règle sudoers : deploy.sh tourne sous $REAL_USER et doit pouvoir
    # redémarrer le moteur après recompilation. Validée avant installation —
    # un sudoers cassé rend la machine inutilisable en sudo.
    SUDOERS_TMP="$(mktemp)"
    sed "s/^will /$REAL_USER /" "$SCRIPT_DIR/hexapod-deploy.sudoers" > "$SUDOERS_TMP"
    if visudo -c -f "$SUDOERS_TMP" >/dev/null 2>&1; then
        install -m 440 -o root -g root "$SUDOERS_TMP" /etc/sudoers.d/hexapod-deploy
        echo "  /etc/sudoers.d/hexapod-deploy installé (restart hexapod sans mot de passe)"
    else
        echo "  ERREUR : règle sudoers invalide — non installée"
    fi
    rm -f "$SUDOERS_TMP"

    cp "$SCRIPT_DIR/hexapod-deploy.service" /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable hexapod-deploy.service
    systemctl restart hexapod-deploy.service
    echo "  hexapod-deploy.service actif"
    echo "  Déclencheur : scrutation de origin/main toutes les 30 s"
    echo "  (le webhook GitHub reste codé mais inutilisable — cf. PLAN_DEPORT_VIDEO.md)"
fi

# ── 8. Lanceur a distance (mode terrain) ──

if [ -f "$SCRIPT_DIR/hexapod-launcher.service" ]; then
    echo ""
    echo "[8/8] Lanceur a distance (hexapod-launcher.service)..."
    if [ ! -f /home/will/.config/hexapod-launcher.env ]; then
        echo "  ATTENTION : /home/will/.config/hexapod-launcher.env absent."
        echo "  Creer le fichier (perms 600) avec :"
        echo "      HEXAPOD_LAUNCH_PASSWORD=<mot de passe>"
        echo "  puis : sudo systemctl restart hexapod-launcher"
    fi
    if [ -f "$SCRIPT_DIR/hexapod-launcher.sudoers" ]; then
        SUDOERS_TMP="$(mktemp)"
        cp "$SCRIPT_DIR/hexapod-launcher.sudoers" "$SUDOERS_TMP"
        if visudo -c -f "$SUDOERS_TMP" >/dev/null 2>&1; then
            install -m 440 -o root -g root "$SUDOERS_TMP" /etc/sudoers.d/hexapod-launcher
            echo "  /etc/sudoers.d/hexapod-launcher installé (bascule wifi nmcli)"
        else
            echo "  ERREUR : règle sudoers launcher invalide — non installée"
        fi
        rm -f "$SUDOERS_TMP"
    fi
    cp "$SCRIPT_DIR/hexapod-launcher.service" /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable hexapod-launcher.service
    systemctl restart hexapod-launcher.service || true
    echo "  hexapod-launcher.service installe (127.0.0.1:8081)"
    echo "  Exposition HTTPS (une fois, en tant que will) :"
    echo "      tailscale serve --bg --set-path /launch 8081"
fi

# ── Profil point d'acces (mode TERRAIN) ──
# Le robot devient le point d'acces : SSID Hexapod, adresse fixe 10.42.0.1
# (ipv4.method shared = DHCP + NAT par NetworkManager). Cree SANS mot de
# passe : c'est a l'utilisateur de le poser, il n'a rien a faire dans un
# depot git.
#
# Trois reglages non evidents, chacun paye d'un echec :
#   band bg / channel 11 : le mode AP ne marche QU'EN 2,4 GHz sur cette carte
#     (tous les canaux 5 GHz sont marques "no IR" par son domaine verrouille).
#   pmf 1 (disable)      : sans ca, NetworkManager negocie du WPA3/SAE que le
#     pilote Realtek ne gere pas en AP -> "802.1X supplicant took too long".
#   proto rsn + ccmp     : WPA2 strict, meme raison.
if ! nmcli -t -f NAME connection show 2>/dev/null | grep -qx "hexapod-ap"; then
    if nmcli connection add type wifi ifname wlP1p1s0 mode ap con-name hexapod-ap             ssid Hexapod autoconnect no ipv4.method shared             802-11-wireless.band bg 802-11-wireless.channel 11 >/dev/null 2>&1; then
        nmcli connection modify hexapod-ap wifi-sec.key-mgmt wpa-psk             wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp             wifi-sec.pmf 1 >/dev/null 2>&1
        echo "  profil hexapod-ap cree (mode TERRAIN). Poser le mot de passe :"
        echo "      sudo nmcli --ask connection modify hexapod-ap wifi-sec.psk"
    else
        echo "  ATTENTION : creation du profil hexapod-ap impossible"
    fi
fi

# ── Economie d'energie wifi : DESACTIVEE sur les profils du robot ──
# Avec `powersave on` (defaut NetworkManager), la carte dort entre les balises
# et le point d'acces met les paquets de cote : le flux video arrive par
# rafales. Mesure 2026-08-23 sur le hotspot, telephone -> Jetson :
#     powersave on  : latence moyenne 63 ms, pointe 322 ms, gigue 101 ms,
#                     et 3,8 Mbit/s recus sur 6,1 emis (image figee ~0,5 s
#                     toutes les 2 s, constate a l'oeil) ;
#     powersave off : moyenne 12 ms, pointe 124 ms, gigue 21 ms, 6,0 Mbit/s.
# Le reglage vit dans le profil NetworkManager (donc perdu a la recreation
# d'un profil ou a un reflash) : on le pose ici.
for PROF in "Box-Maison" "Routeur-24" "Hotspot-Tel"; do
    if nmcli connection modify "$PROF" wifi.powersave 2 2>/dev/null; then
        echo "  wifi $PROF : economie d'energie desactivee"
    fi
done

# ── Résumé ──

echo ""
echo "══════════════════════════════════════════"
echo "  Installation terminée !"
echo "══════════════════════════════════════════"
echo ""
echo "Commandes utiles :"
echo ""
echo "  # Démarrer/arrêter le moteur C++ :"
echo "  sudo systemctl start hexapod"
echo "  sudo systemctl stop hexapod"
echo "  sudo systemctl status hexapod"
echo ""
echo "  # Lancer la GUI : double-clic sur 'Hexapod GUI' du bureau,"
echo "  # ou manuellement :"
echo "  python3 $PROJECT_DIR/gui/app.py --port 8888"
echo ""
echo "  # Voir les logs en direct :"
echo "  journalctl -u hexapod -f"
echo "  journalctl -u hexapod-gui -f"
echo ""
echo "  # Redémarrer après modification du code :"
echo "  cd $PROJECT_DIR && cmake --build build -j\$(nproc)"
echo "  sudo systemctl restart hexapod"
echo ""
echo "  # Désinstaller :"
echo "  sudo systemctl disable hexapod hexapod-gui"
echo "  sudo rm /etc/systemd/system/hexapod*.service"
echo "  sudo rm /etc/udev/rules.d/99-servo2040.rules"
echo "  sudo systemctl daemon-reload && sudo udevadm control --reload-rules"
echo ""
echo "Le programme démarrera automatiquement quand le Servo2040"
echo "sera branché en USB (symlink /dev/servo2040)."
echo "Sans Servo2040, il tourne en mode simulation."
