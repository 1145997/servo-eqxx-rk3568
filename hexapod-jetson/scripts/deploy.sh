#!/bin/bash
# Deploiement declenche par scripts/webhook.py sur push main.
#
# _Derniere mise a jour : 2026-08-21_
#
# Contrairement au deploy.sh de fit-tracker, celui-ci ne redemarre PAS
# aveuglement : il agit selon ce qui a change, et le redemarrage du moteur C++
# est conditionne a l'etat physique du robot (cf. scripts/can_restart.py).
#
#   appli-web/        fichiers statiques    -> rien a faire
#   gui/              GUI + serveur de flux -> jamais automatique (tue la camera)
#   src/ include/     moteur C++            -> rebuild, puis restart SI le robot
#                                              est au repos, sinon on marque un
#                                              restart en attente
#
# Sortie : journal systemd de hexapod-deploy (stdout herite du service parent).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
PENDING_FLAG="$PROJECT_DIR/.deploy-restart-pending"
LOCK_FILE="/tmp/hexapod-deploy.lock"

cd "$PROJECT_DIR"

log() { echo "[deploy $(date '+%H:%M:%S')] $*"; }

# Deux pushes rapproches ne doivent pas se marcher dessus (git index, build).
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    # Silencieux : le scrutateur passe toutes les 30 s, il ne doit pas remplir
    # le journal quand un deploiement est simplement en cours.
    exit 0
fi

# ── 1. Recuperation du code ──

BEFORE="$(git rev-parse HEAD)"

# --ff-only : si l'historique local a diverge (commit fait sur la Jetson), on
# s'arrete franchement plutot que de fabriquer un merge dans le dos.
if ! git pull --ff-only --quiet origin main; then
    log "ERREUR : git pull --ff-only a echoue (historique local diverge ?)"
    log "  a regler a la main en SSH — aucun deploiement effectue"
    exit 1
fi

AFTER="$(git rev-parse HEAD)"
if [[ "$BEFORE" == "$AFTER" ]]; then
    # Rien de neuf : on se tait. Ce script est appele toutes les 30 s par le
    # scrutateur, un log ici noierait le journal.
    exit 0
fi
log "mise a jour ${BEFORE:0:8} -> ${AFTER:0:8}"

CHANGED="$(git diff --name-only "$BEFORE" "$AFTER")"
log "fichiers modifies :"
echo "$CHANGED" | sed 's/^/    /'

# ── 2. Client web : rien a faire ──

if grep -qE '^appli-web/' <<<"$CHANGED"; then
    log "appli-web/ mis a jour — actif au prochain rechargement de la page"
fi

# ── 3. GUI et serveur de flux : jamais de restart automatique ──

if grep -qE '^gui/' <<<"$CHANGED"; then
    log "gui/ mis a jour — redemarrage MANUEL requis (un restart couperait"
    log "  le flux camera, potentiellement en pleine demo)"
fi

# ── 4. Moteur C++ : rebuild, puis restart conditionnel ──

if grep -qE '^(src/|include/|CMakeLists\.txt)' <<<"$CHANGED"; then
    log "moteur C++ modifie — compilation"
    cmake --build build -j"$(nproc)"
    log "compilation terminee"

    if python3 "$SCRIPT_DIR/can_restart.py"; then
        sudo -n /usr/bin/systemctl restart hexapod.service
        rm -f "$PENDING_FLAG"
        log "hexapod.service redemarre"
        systemctl status hexapod.service --no-pager -n 5 || true
    else
        date -Iseconds > "$PENDING_FLAG"
        log "binaire a jour mais NON active : le robot est en service."
        log "  Applique quand il est au repos :  sudo systemctl restart hexapod"
    fi
fi

# ── 5a. Lanceur : redemarrage automatique ──
# Service SEPARE de celui qui execute ce script : on peut le redemarrer sans
# se tuer soi-meme. Il ne tient aucun etat (juste le mot de passe en env) et
# ne coupe rien du robot — le redemarrage est indolore.

if grep -qE '^scripts/launcher\.py' <<<"$CHANGED"; then
    if sudo -n /usr/bin/systemctl restart hexapod-launcher.service 2>/dev/null; then
        log "hexapod-launcher redemarre (scripts/launcher.py modifie)"
    else
        log "scripts/launcher.py modifie mais redemarrage refuse :"
        log "  regle sudoers absente ?  sudo systemctl restart hexapod-launcher"
    fi
fi

# ── 5b. Le webhook lui-meme : redemarrage manuel, volontairement ──

if grep -qE '^scripts/(webhook|deploy|can_restart)' <<<"$CHANGED"; then
    log "scripts/ mis a jour — redemarrage MANUEL du webhook requis :"
    log "  sudo systemctl restart hexapod-deploy"
    # On ne le fait pas d'ici : ce script tourne dans le cgroup de
    # hexapod-deploy.service (start_new_session ne fait sortir que de la
    # session, pas du cgroup), donc `systemctl restart` nous tuerait au
    # milieu du deploiement. Le cas est assez rare pour ne pas justifier
    # de contournement.
fi

log "deploiement termine"
