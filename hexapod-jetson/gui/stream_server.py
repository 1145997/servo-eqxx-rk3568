"""Serveur de flux HTTP — déport vidéo (PLAN_DEPORT_VIDEO étape 2).

Surfaces (contrat détaillé dans docs/PROTOCOL.md) :
    GET /        page statique servie depuis appli-web/ (client web, étape 4)
    GET /stream  vidéo MJPEG multipart/x-mixed-replace, ~20 fps, JPEG q75
    WS  /video   descendant : access units H.264 Annex-B (PLAN_H264 étape 2)
    GET /events  SSE à 10 Hz : {protocol_version, telemetry, detections}
    WS  /input   montant ~50 Hz : instantanés d'état manette (étape 5)
    POST /command  une commande robot (mode, gait…) — menu de l'appli

Contraintes de conception (plan §5) :
  - importable SANS Qt et SANS caméra : les sources sont des callables
    injectés, le développement et les tests tournent sur le PC (cf. 2.8) ;
  - les images viennent d'un POLL de get_current_frame() au rythme du flux
    (pas d'un signal Qt) : aucune contre-pression sur la capture, et le
    scaling + l'encodage JPEG ont lieu dans le thread du client HTTP,
    jamais dans le thread principal Qt (déjà le goulot de la GUI).

Chaque client /stream encode ses propres JPEG. Coût mesuré (Jetson, scène
caméra réelle) : ~11 % d'un cœur par client à 640×360@20 fps avec cv2 —
au-dessus des ~4 % du plan §2.1, mesurés eux sur contenu synthétique (une
vraie scène coûte 2-3× en DCT, bruit capteur oblige). libjpeg-turbo étant
l'optimum CPU, le levier suivant serait nvjpegenc (JPEG matériel, ~3 %
indépendant du contenu) : à câbler seulement si le multi-client ou la
pression CPU le justifient un jour.

Le H.264 de /video, lui, est encodé UNE seule fois dans le pipeline caméra
(codec à état — cf. PLAN_H264.md et gui/camera.py) : ici on ne fait que
relayer les access units reçues du dispatch caméra, un client de plus ne
coûte que son envoi réseau.
"""

import base64
import hashlib
import json
import socket
import struct
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

PROTOCOL_VERSION = 1
DEFAULT_PORT = 8080          # 8888 = moteur C++, 8001 = webhook deploy
STREAM_FPS = 20.0
EVENTS_HZ = 10.0
JPEG_QUALITY = 75
# Taille max du flux (décision plan §3 : 640×360). La capture caméra est déjà
# en 640×360 (cf. camera.py DEFAULT_*) : le rescale ne joue que si la source
# est plus grande (ex : webcam OpenCV en 640×480).
STREAM_MAX_W = 640
STREAM_MAX_H = 360
# Tampon d'envoi VOLONTAIREMENT petit (~2-3 images). Par défaut le noyau
# l'auto-dimensionne à plusieurs centaines de kilo-octets : sur un lien plus
# lent que le flux, il se remplit d'images PÉRIMÉES et le client affiche une
# image vieille de plusieurs secondes (constaté sur un lien 4G : 6,1 Mbit/s
# émis, 3,8 reçus, « 3 images/s avec 5 s de retard »). Le tampon borné suffit
# à garantir la fraîcheur : l'écriture bloquante fait la contre-pression, et
# AUCUNE image n'est jetée.
#
# NE PAS y ajouter de saut d'images « quand la socket est pleine » : essayé le
# 2026-08-23, mesuré catastrophique sur un lien wifi sain, où les acquittements
# arrivent par rafales et rendent la socket momentanément pleine sans que rien
# n'aille mal. Trois mesures de 60 s sur le même lien :
#     64 Ko + saut : 16,6 i/s, 95e centile 326 ms   <- le « petit gel régulier »
#     1 Mo sans saut : 20,0 i/s, 95e centile  61 ms
#     64 Ko sans saut : 18,5 i/s, 95e centile  64 ms  <- retenu
# Le saut jetait 17 % des images et multipliait par cinq le 95e centile.
STREAM_SNDBUF = 64 * 1024
BOUNDARY = "hexapodframe"

# WS /video : access units en attente par client avant resynchronisation.
# 40 AU = un intervalle d'images clés (2 s à 20 i/s, cf. camera.py) ≈ 250 Ko
# à 1 Mbit/s : on absorbe un évanouissement radio d'un GOP entier, au-delà
# le client est resynchronisé (gel bref) plutôt que mis en retard croissant.
VIDEO_QUEUE_AU = 40

# WS /input (étape 5) : un client silencieux plus de INPUT_IDLE_S est fermé —
# récupère les connexions fantômes (téléphone endormi) qui bloqueraient le
# slot pilote unique. Un client actif envoie ~50 frames/s, très loin du seuil.
INPUT_IDLE_S = 10.0
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"   # RFC 6455

WEB_ROOT = Path(__file__).resolve().parent.parent / "appli-web"

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


def qimage_jpeg_source(get_frame: Callable, quality: int = JPEG_QUALITY,
                       max_w: int = STREAM_MAX_W,
                       max_h: int = STREAM_MAX_H) -> Callable[[], Optional[bytes]]:
    """Adapte un getter de QImage (CameraController.get_current_frame) en
    source de JPEG pour StreamServer.

    Import Qt PARESSEUX (à la création de l'adaptateur, pas du module) : le
    module reste importable sans PySide6. La closure est appelée depuis le
    thread du client HTTP → copie de frame, scaling et encodage hors Qt.

    Encodeur : cv2 (libjpeg-turbo, SIMD) quand disponible — mesuré sur la
    Jetson 2,1 ms/frame contre 5,2 ms pour QImage.save, soit ~2,5× (le plan
    exigeait < 5 % d'un cœur, QImage.save en coûtait ~21 % sur scène réelle).
    Repli QImage.save si cv2/numpy manquent (poste de dev).
    """
    from PySide6.QtCore import QBuffer, QIODevice, Qt
    try:
        import cv2
        from .detector import qimage_to_rgb   # conversion partagée (source unique)
    except ImportError:
        cv2 = None

    def source() -> Optional[bytes]:
        frame = get_frame()
        if frame is None or frame.isNull():
            return None
        if frame.width() > max_w or frame.height() > max_h:
            frame = frame.scaled(
                max_w, max_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
        if cv2 is not None:
            rgb = qimage_to_rgb(frame)
            ok, enc = cv2.imencode(
                ".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
                [cv2.IMWRITE_JPEG_QUALITY, quality])
            return enc.tobytes() if ok else None
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        frame.save(buf, "JPEG", quality)
        return bytes(buf.data())

    return source


# Commandes que le menu de l'appli peut envoyer. Liste BLANCHE : cette route
# relaie des commandes au moteur, elle ne doit pas devenir un passe-plat
# arbitraire (elle n'est pas authentifiée, comme /input).
COMMANDES_AUTORISEES = frozenset({
    "standard", "race", "offroad", "custom", "quad", "block",
    "walk1", "walk2", "walk3", "walk15", "walk25", "walkwave",
    "stand", "sit", "home", "torque", "bounce", "jump", "beep",
    "level", "crab", "keep", "walkclear", "setclear",
})


class _VideoFeed:
    """File d'access units H.264 pour UN client /video.

    Invariant : ne jamais produire une séquence indécodable. Le flux commence
    à une image clé (elle embarque SPS/PPS, cf. camera.py config-interval=-1),
    et si le client ne suit pas (file pleine : lien plus lent que le flux), on
    jette TOUT et on repart à la clé suivante. Jeter sélectivement de l'encodé
    casserait le décodeur (codec à état), et laisser grossir la file
    recréerait les secondes de retard du tampon MJPEG (cf. STREAM_SNDBUF).

    push() vient du thread GStreamer (dispatch caméra) et ne bloque jamais ;
    pop() est appelé par le thread HTTP du client.
    """

    def __init__(self, max_au: int = VIDEO_QUEUE_AU):
        self._max = max_au
        self._file: deque = deque()
        self._cond = threading.Condition()
        self._attend_cle = True

    def push(self, data: bytes, keyframe: bool):
        with self._cond:
            if len(self._file) >= self._max:
                self._file.clear()
                self._attend_cle = True
            if self._attend_cle:
                if not keyframe:
                    return
                self._attend_cle = False
            self._file.append(data)
            self._cond.notify()

    def pop(self, timeout: float) -> Optional[bytes]:
        with self._cond:
            if not self._file:
                self._cond.wait(timeout)
            return self._file.popleft() if self._file else None


class _HttpServer(ThreadingHTTPServer):
    daemon_threads = True      # les handlers /stream et /events sont infinis
    allow_reuse_address = True
    stream_server: "StreamServer" = None


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "HexapodStream/1"

    def log_message(self, fmt, *args):
        pass  # une ligne par requête polluerait la console de la GUI

    @property
    def _srv(self) -> "StreamServer":
        return self.server.stream_server

    def _send_json(self, obj, code: int = 200):
        corps = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(corps)))
        self.end_headers()
        self.wfile.write(corps)

    def _lire_json(self) -> dict:
        n = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(n) or b"{}")

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/camera":
            if self._srv.camera_restart is None:
                self.send_error(404)
                return
            self._send_json({"message": self._srv.camera_restart()})
            return
        if path == "/mapping":
            self._remapper()
            return
        if path != "/command":
            self.send_error(404)
            return
        srv = self._srv
        if srv.input_command is None:
            self.send_error(404)
            return
        try:
            cmd = self._lire_json().get("cmd", "")
        except (ValueError, OSError):
            self.send_error(400)
            return
        if cmd not in COMMANDES_AUTORISEES:
            self.send_error(400, "commande refusée")
            return
        ok = srv.input_command(cmd)
        self.send_response(200 if ok else 409)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/stream":
            self._serve_stream()
        elif path == "/video":
            self._serve_video()
        elif path == "/events":
            self._serve_events()
        elif path == "/input":
            self._serve_input()
        elif path == "/mapping":
            if self._srv.mapping_source is None:
                self.send_error(404)
                return
            self._send_json({"touches": self._srv.mapping_source()})
        else:
            self._serve_static(path)

    # ── Remappage ──

    def _remapper(self):
        """POST /mapping {action, index} — index du standard gamepad W3C.

        Réponse 200 {"ok": true} ou 409 {"ok": false, "raison": "..."} : le
        refus est une information à AFFICHER (« Options est réservé au menu »),
        pas une erreur de protocole, d'où un corps JSON et non un send_error.
        """
        srv = self._srv
        if srv.mapping_set is None or srv.mapping_source is None:
            self.send_error(404)
            return
        try:
            corps = self._lire_json()
            action = str(corps.get("action", ""))
            index = int(corps.get("index", -1))
        except (ValueError, TypeError, OSError):
            self.send_error(400)
            return
        raison = srv.mapping_set(action, index)
        if raison:
            self._send_json({"ok": False, "raison": raison}, 409)
        else:
            self._send_json({"ok": True, "touches": srv.mapping_source()})

    # ── MJPEG ──

    def _serve_stream(self):
        self.send_response(200)
        self.send_header("Content-Type",
                         f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        try:
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF,
                                       STREAM_SNDBUF)
        except OSError:
            pass   # tampon non réglable : comportement par défaut

        period = 1.0 / STREAM_FPS
        next_t = time.monotonic()
        try:
            while self._srv.running:
                jpeg = self._srv.jpeg_source()
                if jpeg:
                    self.wfile.write(
                        b"--" + BOUNDARY.encode() + b"\r\n"
                        b"Content-Type: image/jpeg\r\n" +
                        f"Content-Length: {len(jpeg)}\r\n\r\n".encode())
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
                # Pas de frame (caméra arrêtée) : la connexion reste ouverte,
                # les images partiront quand la caméra démarrera.
                next_t += period
                delay = next_t - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_t = time.monotonic()  # en retard : on ne rattrape pas
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass  # client parti — fin normale d'un flux infini

    # ── SSE ──

    def _serve_events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        period = 1.0 / EVENTS_HZ
        next_t = time.monotonic()
        try:
            self.wfile.write(b"retry: 2000\n\n")  # délai de reconnexion client
            while self._srv.running:
                payload = {
                    "protocol_version": PROTOCOL_VERSION,
                    "telemetry": self._srv.telemetry_source(),
                    "detections": self._srv.detections_source(),
                    "action": self._srv.action_source(),
                }
                self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
                self.wfile.flush()
                next_t += period
                delay = next_t - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_t = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    # ── WS /input (étape 5) — WebSocket RFC 6455 minimal, réception seule ──
    #
    # Implémentation maison volontaire : on ne reçoit que de petites frames
    # texte masquées (~200 o à 50 Hz) et on n'émet que pong/close — une
    # dépendance websockets ne vaudrait pas son coût de déploiement. Un seul
    # pilote à la fois : une 2e connexion reçoit 409 (le client réessaie, le
    # slot se libère à la déconnexion ou après INPUT_IDLE_S de silence).

    def _serve_input(self):
        srv = self._srv
        if srv.input_state is None:
            self.send_error(404)
            return
        key = self.headers.get("Sec-WebSocket-Key")
        if "websocket" not in self.headers.get("Upgrade", "").lower() or not key:
            self.send_error(400, "WebSocket attendu")
            return

        with srv._input_lock:
            if srv._input_busy:
                self.send_error(409, "Pilotage déjà pris")
                return
            srv._input_busy = True

        opened = False
        try:
            if srv.input_open is not None and not srv.input_open():
                self.send_error(503, "Moteur injoignable")
                return
            opened = True

            self._ws_accept101(key)

            self.connection.settimeout(srv.input_idle_s)
            while srv.running:
                frame = self._ws_read_frame()
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == 8:            # close
                    self._ws_send(8, payload[:2])
                    break
                if opcode == 9:            # ping → pong
                    self._ws_send(10, payload)
                    continue
                if opcode != 1:            # binaire/continuation : ignoré
                    continue
                try:
                    state = json.loads(payload)
                except ValueError:
                    continue               # frame corrompue : la suivante corrige
                if srv.input_state(state) is False:
                    break                  # le pont demande la fin de session
        except (socket.timeout, BrokenPipeError, ConnectionResetError, OSError):
            pass                           # client parti ou fantôme récupéré
        finally:
            self.close_connection = True
            with srv._input_lock:
                srv._input_busy = False
            if opened and srv.input_closed is not None:
                srv.input_closed()

    def _ws_read_frame(self):
        """Lit une frame client. Retourne (opcode, payload démasqué) ou None."""
        hdr = self.rfile.read(2)
        if len(hdr) < 2:
            return None
        opcode = hdr[0] & 0x0F
        length = hdr[1] & 0x7F
        masked = bool(hdr[1] & 0x80)
        if length == 126:
            length = struct.unpack(">H", self.rfile.read(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self.rfile.read(8))[0]
        if length > 4096:
            return None                    # aberrant pour un instantané d'état
        mask = self.rfile.read(4) if masked else b""
        payload = self.rfile.read(length)
        if len(payload) < length:
            return None
        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return opcode, payload

    def _ws_send(self, opcode: int, payload: bytes = b""):
        """Émet une petite frame serveur (non masquée, ≤ 125 octets)."""
        self.connection.sendall(bytes([0x80 | opcode, len(payload)]) + payload)

    def _ws_accept101(self, key: str):
        """Répond 101 Switching Protocols à un Upgrade WebSocket."""
        accept = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode()).digest()).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()

    # ── WS /video (PLAN_H264 étape 2) — flux H.264, émission seule ──
    #
    # Chaque frame binaire WS = une access unit Annex-B complète. _VideoFeed
    # garantit un flux décodable dès la première frame (SPS/PPS + image clé
    # en tête, resynchronisation si le client décroche). On ne lit RIEN en
    # retour : nos clients (appli Android, script de mesure, WebCodecs)
    # n'envoient rien après le handshake — une déconnexion se voit à
    # l'écriture. Pas de limite de connexions : l'encodeur est partagé, un
    # client de plus ne coûte que son envoi réseau.

    def _serve_video(self):
        srv = self._srv
        if srv.h264_subscribe is None:
            self.send_error(404)
            return
        key = self.headers.get("Sec-WebSocket-Key")
        if "websocket" not in self.headers.get("Upgrade", "").lower() or not key:
            self.send_error(400, "WebSocket attendu")
            return
        self._ws_accept101(key)

        # Même tampon d'envoi borné que /stream, même raison (fraîcheur), et
        # TCP_NODELAY : chaque access unit part dès qu'elle existe (piège n°1
        # du plan — la réactivité prime sur le débit).
        try:
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF,
                                       STREAM_SNDBUF)
            self.connection.setsockopt(socket.IPPROTO_TCP,
                                       socket.TCP_NODELAY, 1)
        except OSError:
            pass

        feed = _VideoFeed()
        srv.h264_subscribe(feed.push)
        try:
            while srv.running:
                au = feed.pop(timeout=1.0)
                if au is not None:
                    self._ws_send_binary(au)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                        # client parti — fin normale du flux
        finally:
            if srv.h264_unsubscribe is not None:
                srv.h264_unsubscribe(feed.push)
            self.close_connection = True

    def _ws_send_binary(self, payload: bytes):
        """Émet une frame binaire serveur, longueurs étendues RFC 6455
        comprises (_ws_send ne gère que les frames de contrôle ≤ 125 octets,
        une access unit vidéo fait plusieurs dizaines de Ko)."""
        n = len(payload)
        if n < 126:
            hdr = bytes([0x82, n])
        elif n < 65536:
            hdr = struct.pack(">BBH", 0x82, 126, n)
        else:
            hdr = struct.pack(">BBQ", 0x82, 127, n)
        self.connection.sendall(hdr + payload)

    # ── Statique (appli-web/) ──

    def _serve_static(self, path: str):
        if path == "/":
            path = "/index.html"
        root = self._srv.web_root.resolve()
        target = (root / path.lstrip("/")).resolve()
        # Garde anti-traversée : la cible résolue doit rester sous appli-web/.
        # (le path n'est pas %-décodé : "%2e%2e" reste un nom littéral → 404)
        if root not in target.parents:
            self.send_error(404)
            return
        if not target.is_file():
            self.send_error(404)
            return
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type",
                         _CONTENT_TYPES.get(target.suffix.lower(),
                                            "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)


class StreamServer:
    """ThreadingHTTPServer dans un thread démon. start() / stop().

    jpeg_source        () -> bytes JPEG encodés | None (pas de frame)
    h264_subscribe     (cb) : abonne cb(data, keyframe) au train de NAL H.264
    h264_unsubscribe   (cb) : désabonne — câblés sur CameraController.
                       add/remove_h264_listener ; /video répond 404 sans eux
    telemetry_source   () -> dict {v,i,mode,gait,torque,touch} ({} si rien)
    action_source      () -> dict {nom, seq} : dernière action manette
    detections_source  () -> liste [{cls,score,x,y,w,h}] normalisée [0,1]

    WS /input (étape 5) — pilote réseau, un seul à la fois :
    input_command      (str) -> bool : commande robot du menu (False = refusée)
    input_open         () -> bool : nouvelle session (False = refusée, 503)
    input_state        (dict) -> bool|None : un instantané reçu (False = fin)
    input_closed       () : session terminée (toujours appelée après open OK)
    /input répond 404 tant que input_state n'est pas fourni.

    camera_restart     () -> str : relance la caméra (POST /camera), message

    Remappage des touches (GET/POST /mapping) :
    mapping_source     () -> [{action, touche, libelle, libelle_action, verrouille}]
    mapping_set        (action, index) -> "" si assigné, sinon la raison

    Les sources et callbacks sont appelés depuis les threads HTTP : ils
    doivent être thread-safe (copie sous mutex, ou rebind atomique).
    """

    def __init__(self,
                 jpeg_source: Optional[Callable[[], Optional[bytes]]] = None,
                 h264_subscribe: Optional[
                     Callable[[Callable[[bytes, bool], None]], None]] = None,
                 h264_unsubscribe: Optional[
                     Callable[[Callable[[bytes, bool], None]], None]] = None,
                 telemetry_source: Optional[Callable[[], dict]] = None,
                 detections_source: Optional[Callable[[], list]] = None,
                 action_source: Optional[Callable[[], dict]] = None,
                 input_open: Optional[Callable[[], bool]] = None,
                 input_command: Optional[Callable[[str], bool]] = None,
                 input_state: Optional[Callable[[dict], Optional[bool]]] = None,
                 input_closed: Optional[Callable[[], None]] = None,
                 camera_restart: Optional[Callable[[], str]] = None,
                 mapping_source: Optional[Callable[[], list]] = None,
                 mapping_set: Optional[Callable[[str, int], str]] = None,
                 input_idle_s: float = INPUT_IDLE_S,
                 port: int = DEFAULT_PORT,
                 web_root: Path = WEB_ROOT):
        self.jpeg_source = jpeg_source or (lambda: None)
        self.h264_subscribe = h264_subscribe
        self.h264_unsubscribe = h264_unsubscribe
        self.telemetry_source = telemetry_source or (lambda: {})
        self.detections_source = detections_source or (lambda: [])
        self.action_source = action_source or (lambda: {})
        self.input_open = input_open
        self.input_command = input_command
        self.input_state = input_state
        self.input_closed = input_closed
        self.camera_restart = camera_restart
        self.mapping_source = mapping_source
        self.mapping_set = mapping_set
        self.input_idle_s = input_idle_s
        self._input_busy = False
        self._input_lock = threading.Lock()
        self.web_root = Path(web_root)
        self.running = True
        # Bind immédiat : un port occupé lève OSError ici, à gérer par l'appelant
        # (la GUI doit survivre à un serveur de flux indisponible).
        self._httpd = _HttpServer(("0.0.0.0", port), _Handler)
        self._httpd.stream_server = self
        self._thread: Optional[threading.Thread] = None

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    def start(self):
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="stream-server", daemon=True)
        self._thread.start()

    def stop(self):
        self.running = False   # termine les boucles /stream et /events
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
