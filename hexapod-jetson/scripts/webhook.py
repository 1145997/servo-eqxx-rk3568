#!/usr/bin/env python3
"""Service de deploiement : garde le code de la Jetson synchrone avec GitHub.

_Derniere mise a jour : 2026-08-21_

Un seul travail — appliquer sur la Jetson ce qui est pousse sur `main` — avec
DEUX declencheurs :

1. **Scrutation (actif aujourd'hui).** Un thread appelle `deploy.sh` toutes les
   POLL_INTERVAL_S secondes. Aucune route entrante requise, donc ca marche
   partout : a la maison, et sur le hotspot du telephone ou le robot est
   derriere le NAT de l'operateur.

2. **Webhook GitHub (en reserve).** Port du mecanisme de fit-tracker : GitHub
   signe le corps en HMAC-SHA256, Tailscale Funnel expose publiquement ce seul
   chemin, on valide la signature avant de lancer le deploiement.

   ⚠️ **Inutilisable en l'etat (constate le 2026-08-21)** : le serveur
   autoritaire de `ts.net` ne publie AUCUN enregistrement d'adresse pour
   `hexapod.<tailnet>.ts.net` (`NOERROR`, 0 reponse, pas de wildcard), donc
   GitHub echoue en 502 « failed to connect to host » alors que le Funnel
   repond depuis l'exterieur. Le code est teste et pret : si Tailscale publie
   un jour l'enregistrement, il suffit de rallumer le Funnel et de reactiver
   le hook cote GitHub pour avoir le deploiement instantane.

**Service systemd independant de la GUI** : chez fit-tracker le webhook vit
dans le serveur FastAPI, qui tourne en permanence. Ici la GUI n'est lancee
qu'a la connexion d'une manette — le deploiement ne doit pas en dependre.

Secret partage : `GITHUB_WEBHOOK_SECRET`, lu de l'environnement
(`EnvironmentFile=` systemd sur `~/.config/hexapod-webhook.env`, perms 600).
Le service refuse de demarrer sans, plutot que d'accepter n'importe quoi.

Authentification (2026-08-23) : le depot est PRIVE, donc `git pull` a besoin
d'identifiants. Ils passaient par le CLI GitHub (`credential.helper = gh auth
git-credential`), dont le jeton a expire — le deploiement s'est arrete net,
sans aucun rapport avec le code (erreur « could not read Username »).
Remplace par une CLE DE DEPLOIEMENT SSH en lecture seule : cle
`~/.ssh/hexapod_deploy`, alias `github-hexapod` dans ~/.ssh/config, remote
`github-hexapod:Will11L/Hexapod.git`. Une cle de deploiement n'expire pas,
ce qui est ce qu'il faut pour une machine sans surveillance. L'empreinte de
github.com est pre-enregistree dans ~/.ssh/known_hosts, sinon le service
resterait bloque sur une question a laquelle personne ne peut repondre.
"""

import hashlib
import hmac
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "127.0.0.1"
PORT = 8001
HOOK_PATH = "/webhook/deploy"
BRANCH_REF = "refs/heads/main"

# ⚠️ Tailscale Funnel lance avec `--set-path=/webhook/deploy` **retire ce
# prefixe** avant de relayer : le service voit arriver "/" et non le chemin
# complet (constate le 2026-08-21, journal `"GET / HTTP/1.1" 404`). On accepte
# donc les deux ecritures, pour que le service reponde aussi bien en direct
# qu'a travers le Funnel.
#
# Sans consequence sur la securite : le chemin ne protege rien ici, c'est la
# signature HMAC qui fait foi. Le filtrage par chemin reste utile en amont —
# Tailscale rejette lui-meme tout ce qui n'est pas sous ce prefixe, donc le
# bruit de l'internet public n'atteint jamais Python.
ACCEPTED_PATHS = {HOOK_PATH, HOOK_PATH + "/", "/"}

# Le endpoint est public via Funnel : on borne la lecture pour qu'un corps
# gonfle ne puisse pas faire tousser le service. Un payload push GitHub
# depasse rarement 100 Ko.
MAX_BODY = 2 * 1024 * 1024

# Periode de scrutation. deploy.sh sort en silence quand rien n'a bouge, donc
# le cout reel est un `git fetch` (quelques Ko, ~200 ms) toutes les 30 s.
POLL_INTERVAL_S = 30

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEPLOY_SH = PROJECT_DIR / "scripts" / "deploy.sh"

SECRET = os.environ.get("GITHUB_WEBHOOK_SECRET", "").encode()


def log(msg: str) -> None:
    print(msg, flush=True)


def run_deploy() -> None:
    """Lance deploy.sh detache. Le flock du script protege des lancements
    concurrents (scrutateur et webhook peuvent tomber en meme temps)."""
    subprocess.Popen(
        ["bash", str(DEPLOY_SH)],
        cwd=str(PROJECT_DIR),
        start_new_session=True,
    )


def poll_loop() -> None:
    """Declencheur par scrutation — le chemin actif tant que le Funnel n'est
    pas joignable par GitHub (cf. l'avertissement en tete de module)."""
    while True:
        time.sleep(POLL_INTERVAL_S)
        try:
            run_deploy()
        except OSError as exc:
            # Un echec de lancement ne doit jamais tuer le scrutateur : sans
            # lui, plus aucun deploiement n'arrive sur la Jetson.
            log(f"scrutation : lancement de deploy.sh impossible ({exc})")


def signature_ok(body: bytes, header: str) -> bool:
    """Compare la signature GitHub au HMAC-SHA256 attendu, en temps constant."""
    if not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(SECRET, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)


class Handler(BaseHTTPRequestHandler):
    server_version = "hexapod-deploy"
    sys_version = ""

    def _reply(self, code: int, text: str) -> None:
        payload = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):  # noqa: N802 (nom impose par BaseHTTPRequestHandler)
        if self.path not in ACCEPTED_PATHS:
            self._reply(404, "not found")
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._reply(400, "bad content-length")
            return
        if length <= 0 or length > MAX_BODY:
            self._reply(400, "bad content-length")
            return

        body = self.rfile.read(length)

        if not signature_ok(body, self.headers.get("X-Hub-Signature-256", "")):
            log("signature invalide — rejete")
            self._reply(403, "bad signature")
            return

        event = self.headers.get("X-GitHub-Event", "")
        if event == "ping":
            log("ping recu — configuration OK")
            self._reply(200, "pong")
            return
        if event != "push":
            self._reply(200, f"ignored event {event}")
            return

        try:
            ref = json.loads(body).get("ref", "")
        except (ValueError, AttributeError):
            self._reply(400, "bad json")
            return

        if ref != BRANCH_REF:
            log(f"push sur {ref} — ignore (seul {BRANCH_REF} deploie)")
            self._reply(200, "ignored branch")
            return

        # Reponse immediate : GitHub coupe au bout de 10 s, et un deploiement
        # (git pull + rebuild C++) depasse largement ce delai.
        run_deploy()
        log("push sur main — deploy.sh lance")
        self._reply(200, "deploy launched")

    def do_GET(self):  # noqa: N802
        # Utile pour verifier que le Funnel route bien jusqu'ici.
        if self.path in ACCEPTED_PATHS:
            self._reply(200, "hexapod deploy webhook alive")
        else:
            self._reply(404, "not found")

    def log_message(self, fmt, *args):
        # Par defaut BaseHTTPRequestHandler ecrit sur stderr sans horodatage
        # utile ; le journal systemd horodate deja.
        log(f"{self.address_string()} {fmt % args}")


def main() -> int:
    if not SECRET:
        log("ERREUR : GITHUB_WEBHOOK_SECRET absent de l'environnement.")
        log("  Attendu dans ~/.config/hexapod-webhook.env (perms 600),")
        log("  charge par EnvironmentFile= dans hexapod-deploy.service.")
        return 1
    if not DEPLOY_SH.is_file():
        log(f"ERREUR : {DEPLOY_SH} introuvable")
        return 1

    threading.Thread(target=poll_loop, daemon=True).start()
    log(f"scrutation de origin/main toutes les {POLL_INTERVAL_S} s")

    server = ThreadingHTTPServer((HOST, PORT), Handler)
    log(f"webhook a l'ecoute sur http://{HOST}:{PORT}{HOOK_PATH}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
