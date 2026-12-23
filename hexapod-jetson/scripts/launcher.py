#!/usr/bin/env python3
"""Lanceur à distance du système hexapod (mode terrain, sans écran).

Service always-on minuscule et INDÉPENDANT de la GUI (comme hexapod-deploy) :
la Jetson démarre sans rien lancer, et ce service permet de démarrer/arrêter
la GUI headless (caméra + flux + pont manette) depuis le navigateur, protégé
par mot de passe.

Surfaces (port 8081 sur TOUTES les interfaces, + exposé en HTTPS par
`tailscale serve --bg --set-path /launch 8081`). L'écoute LAN permet le mode
terrain SANS données mobiles : sur le hotspot du téléphone, Tailscale ne sait
faire que du relais DERP (limite Android en mode partage de connexion —
constaté §9/étape 6), donc sans internet il ne reste que l'accès direct
`http://<ip-jetson>:8081/`. Protégé par le mot de passe + le WPA2 du réseau :

    GET  /        la page (état + mot de passe + Démarrer/Arrêter)
    GET  /status  {"running": bool}
    POST /start   {"password": "..."} → GUI headless (offscreen + autocam)
    POST /stop    {"password": "..."} → SIGINT à la GUI (fermeture propre)

Le proxy Tailscale RETIRE le préfixe /launch avant de transmettre (même
amputation que le Funnel du webhook — cf. commit « chemin amputé ») : le
serveur ne voit que /, /status, /start, /stop, et la page calcule sa base
depuis location.pathname pour marcher avec ou sans préfixe.

Mot de passe : `HEXAPOD_LAUNCH_PASSWORD`, lu de l'environnement
(`EnvironmentFile=` systemd sur ~/.config/hexapod-launcher.env, perms 600).
Le service refuse de démarrer sans. Mauvais mot de passe → réponse retardée
d'une seconde (anti-bruteforce suffisant pour un service tailnet-only).
"""

import hmac
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST, PORT = "0.0.0.0", 8081   # LAN inclus — cf. docstring (terrain sans data)
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUI_LOG = "/tmp/gui-headless.log"
PASSWORD = os.environ.get("HEXAPOD_LAUNCH_PASSWORD", "")

# ── Bascule réseau maison / terrain ──
# TERRAIN = le robot devient LUI-MÊME le point d'accès (SSID Hexapod, adresse
# fixe 10.42.0.1), le téléphone s'y connecte. C'est l'inverse de la première
# version, où le robot rejoignait le hotspot du téléphone.
#
# Pourquoi ce renversement (mesuré 2026-08-23, cf. PLAN_DEPORT_VIDEO §6) : en
# client, cette carte n'émet qu'à 13 dBm — son domaine réglementaire est
# verrouillé sur `country 00` et le pilote Realtek refuse tout changement — et
# sa sélection de débit s'effondre à un seul flux spatial pour se faire
# entendre d'un point d'accès lointain. En AP, c'est elle qui tient le média :
# 8,3 Mbit/s soutenus, 7,4 ms de latence moyenne, 23,6 ms de pointe, contre
# 12 ms / 124 ms via le hotspot du téléphone. Et l'adresse devient fixe.
#
# Limite connue : le mode AP ne marche qu'en 2,4 GHz. Tous les canaux 5 GHz
# sont marqués `no IR` par le domaine verrouillé du pilote — interdiction
# d'initier une émission, ce que fait justement un AP. Le 5 GHz reste
# disponible en CLIENT (mode maison).
#
# Le mode TERRAIN gèle aussi l'autoconnexion des profils maison : en bord de
# portée NetworkManager oscillait (la box faiblarde retombe, sa priorité la
# fait reprendre, elle retombe…). nmcli passe par sudo -n (règle NOPASSWD
# deploy/hexapod-launcher.sudoers : le service n'est pas une session locale,
# polkit exigerait une authentification sinon).
#
# Corollaire à connaître : en AP le robot n'est JAMAIS orphelin, donc le
# veilleur de retour maison (plus bas) ne se déclenche pas. On revient au
# mode maison depuis le lanceur, joignable sur 10.42.0.1:8081.
HOME_PROFILES = ["Box-Maison", "Routeur-24"]
FIELD_PROFILE = "hexapod-ap"
# Adresse du robot en mode terrain : fixe, imposée par `ipv4.method shared`
# de NetworkManager. Le fichier reste pour compatibilité (la page l'affiche).
FIELD_IP_FILE = os.path.expanduser("~/.config/hexapod-field-ip")


def _nmcli(*args):
    return subprocess.run(["sudo", "-n", "/usr/bin/nmcli", *args],
                          capture_output=True, text=True, timeout=30)


def wifi_ip() -> str:
    """IP v4 courante de l'interface wifi ('' si aucune)."""
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "IP4.ADDRESS", "device", "show",
                              "wlP1p1s0"], capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            if ":" in line and "/" in line:
                return line.split(":", 1)[1].split("/")[0]
    except Exception:
        pass
    return ""


def field_ip() -> str:
    """IP de la Jetson sur le hotspot : la courante si on y est, sinon la
    dernière mémorisée (pour proposer le lien depuis la page maison)."""
    if active_wifi() == FIELD_PROFILE:
        ip = wifi_ip()
        if ip:
            try:
                with open(FIELD_IP_FILE, "w") as f:
                    f.write(ip)
            except OSError:
                pass
            return ip
    try:
        with open(FIELD_IP_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""


def active_wifi() -> str:
    try:
        out = subprocess.run(
            ["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show", "--active"],
            capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            parts = line.split(":")
            if len(parts) >= 2 and "wireless" in parts[1]:
                return parts[0]
    except Exception:
        pass
    return "?"


# Résultat de la dernière bascule : la réponse HTTP part AVANT que la bascule
# ne s'exécute (elle coupe le réseau qui porte la requête), donc le client ne
# peut pas l'apprendre autrement. Publié dans /status et périmé au bout de
# NET_MSG_TTL_S pour ne pas laisser un vieux message traîner à l'écran.
LAST_NET = {"msg": "", "at": 0.0, "busy": False}
NET_MSG_TTL_S = 120.0


def _net_msg(msg: str, busy: bool = False):
    LAST_NET.update(msg=msg, at=time.monotonic(), busy=busy)
    log(msg)


def net_msg() -> str:
    if LAST_NET["msg"] and time.monotonic() - LAST_NET["at"] < NET_MSG_TTL_S:
        return LAST_NET["msg"]
    return ""


# ── Retour maison automatique ──
# Le mode TERRAIN gèle les profils maison (anti-oscillation en bord de
# portée). Revers constaté : couper le hotspot SANS repasser en mode MAISON
# laisse la Jetson sans aucun réseau candidat — injoignable, sauf écran et
# souris branchés sur place. Ce veilleur détecte l'orphelinage (profils
# gelés + plus aucun wifi actif pendant AUTO_HOME_S) et refait un mode
# MAISON tout seul. 120 s : assez long pour ignorer les micro-coupures du
# hotspot sur le terrain, assez court pour retrouver le robot vite quand on
# a simplement oublié de rebasculer.
AUTO_HOME_S = 120.0


def _home_frozen() -> bool:
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "NAME,AUTOCONNECT",
                              "connection", "show"],
                             capture_output=True, text=True, timeout=5).stdout
        return f"{HOME_PROFILES[0]}:no" in out
    except Exception:
        return False


def _auto_home_tick(state: dict) -> bool:
    """Un pas du veilleur. state["depuis"] = début de l'orphelinage (None si
    connecté). Retourne True si le retour maison a été déclenché."""
    if not _home_frozen() or active_wifi() != "?":
        state["depuis"] = None
        return False
    if state["depuis"] is None:
        state["depuis"] = time.monotonic()
        return False
    if time.monotonic() - state["depuis"] >= AUTO_HOME_S:
        _net_msg("hotspot perdu : retour maison automatique…", busy=True)
        set_net_mode("maison")
        state["depuis"] = None
        return True
    return False


def auto_home_watchdog():
    state = {"depuis": None}
    while True:
        time.sleep(15)
        try:
            _auto_home_tick(state)
        except Exception as e:
            log(f"veilleur retour maison : {e}")


def set_net_mode(mode: str):
    """Exécuté dans un thread : la bascule coupe le réseau qui porte la
    requête HTTP en cours, la réponse doit partir AVANT."""
    _net_msg(f"bascule {mode} en cours…", busy=True)
    # Le mode doit SURVIVRE au boot : sur le terrain on allume la Jetson sans
    # écran ni SSH, le point d'accès doit se lever tout seul (constaté
    # 2026-08-24 : autoconnect=no partout après une bascule → au reboot,
    # aucun wifi du tout, robot injoignable dehors). D'où l'autoconnect du
    # profil AP géré ICI, comme le gel des profils maison — le bouton du
    # lanceur choisit le mode, le boot le reproduit. Priorité 20 > 10
    # (box) : déterministe si les deux étaient armés par accident.
    if mode == "terrain":
        up = _nmcli("connection", "up", FIELD_PROFILE)
        if up.returncode != 0:
            err = (up.stderr.strip().splitlines() or ["échec"])[-1]
            err = err.replace("Error: Connection activation failed: ", "")
            # Le point d'accès a refusé de démarrer (profil sans mot de passe,
            # PMF réactivé…). On reste sur le réseau maison, rien n'est cassé.
            _net_msg(f"terrain impossible : {err[:90]}")
            return
        _nmcli("connection", "modify", FIELD_PROFILE,
               "connection.autoconnect", "yes",
               "connection.autoconnect-priority", "20")
        for p in HOME_PROFILES:
            _nmcli("connection", "modify", p, "connection.autoconnect", "no")
        _net_msg("mode TERRAIN actif : point d'accès Hexapod, 10.42.0.1")
    else:
        _nmcli("connection", "modify", FIELD_PROFILE,
               "connection.autoconnect", "no")
        for p in HOME_PROFILES:
            _nmcli("connection", "modify", p, "connection.autoconnect", "yes")
        up = _nmcli("connection", "up", HOME_PROFILES[0])
        if up.returncode != 0:
            _net_msg("profils maison réactivés (box hors de portée pour l'instant)")
        else:
            _net_msg("mode MAISON actif")


def log(*args):
    print("[launcher]", *args, flush=True)


def gui_running() -> bool:
    """Le critère qui compte : le serveur de flux répond (GUI vivante,
    visible OU headless)."""
    try:
        socket.create_connection(("127.0.0.1", 8080), timeout=0.5).close()
        return True
    except OSError:
        return False


def gui_pids():
    out = subprocess.run(["pgrep", "-f", "gui/app.py"],
                         capture_output=True, text=True)
    return [int(p) for p in out.stdout.split()]


def start_gui():
    env = dict(os.environ,
               HEXAPOD_GUI_NO_GL="1",       # pas de vue 3D (inutile sans écran)
               HEXAPOD_GUI_AUTOCAM="1",     # caméra démarrée sans clic
               QT_QPA_PLATFORM="offscreen")  # aucun écran requis
    with open(GUI_LOG, "ab") as logf:
        subprocess.Popen([sys.executable, os.path.join(PROJECT_DIR, "gui", "app.py")],
                         cwd=PROJECT_DIR, env=env,
                         stdout=logf, stderr=logf, start_new_session=True)
    log("GUI headless lancée")


def stop_gui():
    # SIGINT = le handler propre de gui/app.py : cleanup TCP (torque_off,
    # posclear), démontage caméra, fermeture. Arrête aussi une GUI visible
    # oubliée à l'écran — c'est voulu (reprise de main à distance).
    for pid in gui_pids():
        try:
            os.kill(pid, signal.SIGINT)
            log(f"SIGINT -> GUI pid {pid}")
        except ProcessLookupError:
            pass


PAGE = """<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Hexapod — Système</title>
<style>
  body { margin:0; min-height:100vh; display:flex; align-items:center;
         justify-content:center; background:#0a1129; color:#d6e4ff;
         font-family:system-ui,sans-serif; }
  .card { background:#060c18; border:1px solid #00d4ff; border-radius:10px;
          padding:24px; min-width:280px; display:flex; flex-direction:column;
          gap:14px; }
  h1 { margin:0; font-size:15px; color:#00d4ff; text-transform:uppercase;
       letter-spacing:2px; }
  #etat { font-size:14px; }
  #etat.on { color:#4eff8f; } #etat.off { color:#7a8bb5; }
  input, button { font-size:14px; padding:9px; border-radius:6px;
                  border:1px solid #00d4ff; background:#0a1129; color:#d6e4ff; }
  button { color:#00d4ff; text-transform:uppercase; letter-spacing:1px;
           cursor:pointer; }
  button:disabled { opacity:.35; }
  /* Mode reseau courant : bouton plein (comme les boutons selectionnes de la GUI) */
  button.actif { background:#00d4ff; color:#060c18; }
  #msg { font-size:12px; color:#ffd166; min-height:1em; }
  a { color:#00d4ff; }
</style></head><body>
<div class="card">
  <h1>Hexapod — Système</h1>
  <div id="etat">état : …</div>
  <input id="mdp" type="password" placeholder="mot de passe" autocomplete="current-password">
  <button id="btn-start">Démarrer</button>
  <button id="btn-stop">Arrêter</button>
  <div id="reseau">réseau : …</div>
  <div style="display:flex;gap:8px">
    <button id="btn-terrain" style="flex:1">Mode terrain</button>
    <button id="btn-maison" style="flex:1">Mode maison</button>
  </div>
  <div id="msg"></div>
  <div id="bascule" hidden></div>
  <div id="lien" hidden><a href="/">→ Ouvrir le pilotage</a></div>
</div>
<script>
  // Base tolérante au préfixe /launch (retiré par le proxy Tailscale)
  const base = location.pathname.replace(/\\/$/, "");
  const $ = (id) => document.getElementById(id);
  let running = false;
  async function refresh() {
    try {
      const r = await fetch(base + "/status");
      const j = await r.json();
      running = j.running;
      $("reseau").textContent = "réseau : " + (j.wifi || "?");
      const terrain = j.wifi === j.field_profile;
      $("reseau").style.color = terrain ? "#ffd166" : "#7a8bb5";
      // Le mode COURANT est celui dont le bouton est plein — l'autre est
      // celui sur lequel appuyer pour changer.
      $("btn-terrain").classList.toggle("actif", terrain);
      $("btn-maison").classList.toggle("actif", !terrain && j.wifi !== "?");
      // Adresse de l'autre monde, cliquable : après une bascule la Jetson
      // quitte le réseau qui porte cette page (aucune redirection possible
      // depuis un serveur devenu injoignable ici) — il faut rejoindre le
      // réseau d'en face, ce lien évite de retaper l'adresse.
      $("bascule").innerHTML = terrain
        ? 'à la maison : <a href="https://hexapod.<tailnet>.ts.net/launch">page Tailscale</a>'
        : (j.ip ? `sur le hotspot : <a href="http://${j.ip}:8081/">http://${j.ip}:8081</a>` : "");
      $("bascule").hidden = false;
      // Résultat REEL de la dernière bascule (le POST répond avant de savoir :
      // il doit partir avant que le réseau ne soit coupé sous ses pieds).
      if (j.net) $("msg").textContent = j.net;
    } catch (e) { running = false; }
    $("etat").textContent = "état : " + (running ? "EN MARCHE" : "arrêté");
    $("etat").className = running ? "on" : "off";
    $("btn-start").disabled = running;
    $("btn-stop").disabled = !running;
    $("lien").hidden = !running;
  }
  async function action(what, extra) {
    $("msg").textContent = "…";
    const r = await fetch(base + "/" + what, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.assign({ password: $("mdp").value }, extra || {})),
    });
    const j = await r.json().catch(() => ({}));
    $("msg").textContent = r.ok ? (j.message || "ok") : (j.error || "erreur " + r.status);
    refresh();
  }
  $("btn-start").addEventListener("click", () => action("start"));
  $("btn-stop").addEventListener("click", () => action("stop"));
  $("btn-terrain").addEventListener("click", () => action("net", { mode: "terrain" }));
  $("btn-maison").addEventListener("click", () => action("net", { mode: "maison" }));
  refresh();
  setInterval(refresh, 2000);
</script>
</body></html>
"""


class _Handler(BaseHTTPRequestHandler):
    server_version = "HexapodLauncher/1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, code: int, obj: dict):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/":
            data = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)
        elif path == "/status":
            self._json(200, {"running": gui_running(), "wifi": active_wifi(),
                             "field_profile": FIELD_PROFILE, "ip": field_ip(),
                             "net": net_msg(), "net_busy": LAST_NET["busy"]})
        else:
            self.send_error(404)

    def do_POST(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        if path not in ("/start", "/stop", "/net"):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, OSError):
            self._json(400, {"error": "requête invalide"})
            return
        given = str(body.get("password", ""))
        if not hmac.compare_digest(given, PASSWORD):
            time.sleep(1.0)   # freine le bruteforce (service tailnet-only)
            self._json(403, {"error": "mot de passe incorrect"})
            return
        if path == "/net":
            mode = str(body.get("mode", ""))
            if mode not in ("terrain", "maison"):
                self._json(400, {"error": "mode invalide"})
                return
            # Répondre AVANT d'exécuter : la bascule coupe le réseau qui porte
            # cette requête. Le résultat se lit sur la ligne « réseau » de la
            # page (et au journal du service).
            threading.Thread(target=set_net_mode, args=(mode,), daemon=True).start()
            # Volontairement neutre : à cet instant on ignore si la bascule
            # réussira (hotspot éteint, box hors de portée…). Le résultat réel
            # arrive par /status → champ "net".
            self._json(200, {"message": f"bascule {mode.upper()} demandée…"})
            return

        if path == "/start":
            if gui_running():
                self._json(200, {"message": "déjà en marche"})
                return
            start_gui()
            # Laisser le temps au serveur de flux d'ouvrir son port : la page
            # affiche l'état réel via /status de toute façon.
            self._json(200, {"message": "démarrage lancé (~10 s)"})
        else:
            stop_gui()
            self._json(200, {"message": "arrêt demandé"})


def main():
    if not PASSWORD:
        log("ERREUR : HEXAPOD_LAUNCH_PASSWORD absent de l'environnement.")
        log("  Attendu dans ~/.config/hexapod-launcher.env (perms 600),")
        log("  chargé par EnvironmentFile= dans hexapod-launcher.service.")
        sys.exit(1)
    threading.Thread(target=auto_home_watchdog, daemon=True,
                     name="auto-home").start()
    httpd = ThreadingHTTPServer((HOST, PORT), _Handler)
    httpd.daemon_threads = True
    log(f"écoute sur {HOST}:{PORT} (exposé via tailscale serve /launch)")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
