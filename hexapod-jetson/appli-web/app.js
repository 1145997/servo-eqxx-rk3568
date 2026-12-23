// Client web hexapod (PLAN_DEPORT_VIDEO étape 4) — JS natif, aucun build.
//
// - vidéo : H.264 par WS /video + WebCodecs → canvas (PLAN_H264 étape 4),
//   repli <img src="/stream"> (MJPEG) si WebCodecs est absent — navigateur
//   sans support, ou contexte non sécurisé (VideoDecoder n'existe qu'en
//   HTTPS/localhost : en HTTP LAN direct, c'est toujours le MJPEG) ;
// - incrustations : boîtes YOLO reçues par /events (coordonnées normalisées
//   [0,1], cf. docs/PROTOCOL.md), dessinées sur un canvas calé sur le
//   rectangle réellement affiché de la vidéo (object-fit: contain) ;
// - HUD : tension/courant (seuils CLAUDE.md), mode, gait, torque ;
// - santé : l'âge du dernier événement SSE sert de signal réseau — au-delà
//   de 5 s on relance aussi le <img> (même origine, même lien radio) ;
// - PWA : service worker + Wake Lock + plein écran/paysage.

"use strict";

const $ = (id) => document.getElementById(id);
const video = $("video"), video264 = $("video264"),
      overlay = $("overlay"), banner = $("banner");

// État partagé, déclaré AVANT tout code exécuté au chargement :
// applySettings() (appelée dès l'initialisation) redessine l'overlay, qui
// lit `detections` — une déclaration plus bas = ReferenceError (TDZ) qui
// tuerait tout le script (constaté : page entière morte au chargement).
let detections = [];        // dernières boîtes reçues (normalisées)
let lastEventMs = 0;        // date du dernier événement SSE (santé réseau)
let wakeLock = null;        // sentinelle Wake Lock (null = non acquis)
let padDiag = "aucune";     // état manette affiché dans le diagnostic
// État vidéo H.264 (PLAN_H264 étape 4) — lui aussi lu dès applySettings()
// (via drawOverlay → videoRect), donc déclaré ICI et pas dans sa section.
let mode264 = "VideoDecoder" in window;
let raisonMjpeg = mode264 ? "" :
  (window.isSecureContext ? "WebCodecs indisponible" : "contexte non sécurisé");
let ws264 = null, decoder264 = null, retry264 = null, config264 = null;
let attendCle = true;      // jeter les AU jusqu'à une image clé
let framesDecodees = 0;    // depuis la création du décodeur courant
let lastFrameMs = 0;       // santé vidéo (équivalent du naturalWidth MJPEG)
const rendus = [];         // horodatages des frames affichées (stats console)
// Reconnexion bornée : 30 s d'essais automatiques (couvre une coupure ou une
// transition ethernet↔wifi), puis on ARRÊTE tout et on affiche un bouton
// « Reconnecter » — pas de boucle infinie pour rien.
const RETRY_WINDOW_MS = 30000;
const pageLoadMs = Date.now();
let manualRetryMs = 0;      // dernier clic sur « Reconnecter »
let reconnectHalted = false;

// ── Réglages persistés ──────────────────────────────────────────

const DEFAULT_SETTINGS = { dets: true, hud: true };
let settings = { ...DEFAULT_SETTINGS };
try {
  settings = { ...DEFAULT_SETTINGS, ...JSON.parse(localStorage.getItem("hexapod-settings") || "{}") };
} catch (e) { /* localStorage corrompu → défauts */ }

function applySettings() {
  $("opt-dets").checked = settings.dets;
  $("opt-hud").checked = settings.hud;
  $("hud").hidden = !settings.hud;
  drawOverlay();
}
function saveSettings() {
  localStorage.setItem("hexapod-settings", JSON.stringify(settings));
}

$("opt-dets").addEventListener("change", (e) => { settings.dets = e.target.checked; saveSettings(); applySettings(); });
$("opt-hud").addEventListener("change", (e) => { settings.hud = e.target.checked; saveSettings(); applySettings(); });
$("btn-settings").addEventListener("click", () => { $("settings").hidden = false; });
$("btn-close").addEventListener("click", () => { $("settings").hidden = true; });
applySettings();   // état initial : cases cochées + visibilité conformes aux réglages

// ── Télémétrie + détections (SSE /events) ───────────────────────

let es = null;
function connectSSE() {
  es = new EventSource("/events");
  es.onmessage = (e) => {
    lastEventMs = Date.now();
    let payload;
    try { payload = JSON.parse(e.data); } catch (err) { return; }
    detections = payload.detections || [];
    updateHud(payload.telemetry || {});
    drawOverlay();
  };
  es.onerror = () => { $("conn").classList.remove("ok"); };
}
connectSSE();

// Le moteur diffuse les noms réseau des gaits (walk1..walkwave) : on affiche
// le nom lisible. Correspondance = tables de phases du firmware (CLAUDE.md).
const GAIT_LABELS = { walk1: "tripod", walk2: "ripple", walk3: "wave",
                      walk15: "amble", walk25: "ripple-ext", walkwave: "seq" };

// Seuils CLAUDE.md : tension warning 6,4 V / arrêt 6,0 V ; courant 8 A / 10 A.
function updateHud(t) {
  const v = $("hud-v"), i = $("hud-i");
  if (typeof t.v === "number") {
    v.textContent = t.v.toFixed(2) + " V";
    v.className = "val mono " + (t.v <= 6.0 ? "crit" : t.v <= 6.4 ? "warn" : "ok");
  }
  if (typeof t.i === "number") {
    i.textContent = t.i.toFixed(2) + " A";
    i.className = "val mono " + (t.i >= 10 ? "crit" : t.i >= 8 ? "warn" : "");
  }
  if (t.mode) $("hud-mode").textContent = t.mode;
  if (t.gait) $("hud-gait").textContent = GAIT_LABELS[t.gait] || t.gait;
  $("hud-torque").classList.toggle("off", !t.torque);
}

// ── Canvas d'incrustation ───────────────────────────────────────

// Rectangle réellement occupé par la vidéo dans le stage (object-fit:
// contain → letterbox). Avant la première frame, les dimensions natives
// valent 0 : on suppose le 640×360 du flux (docs/PROTOCOL.md).
function videoRect() {
  const el = mode264 ? video264 : video;
  const sw = el.clientWidth, sh = el.clientHeight;
  const nw = (mode264 ? video264.width : video.naturalWidth) || 640;
  const nh = (mode264 ? video264.height : video.naturalHeight) || 360;
  const scale = Math.min(sw / nw, sh / nh);
  const w = nw * scale, h = nh * scale;
  return { x: (sw - w) / 2, y: (sh - h) / 2, w, h };
}

function drawOverlay() {
  const r = videoRect();
  const dpr = window.devicePixelRatio || 1;
  overlay.style.left = r.x + "px";
  overlay.style.top = r.y + "px";
  overlay.style.width = r.w + "px";
  overlay.style.height = r.h + "px";
  overlay.width = Math.round(r.w * dpr);
  overlay.height = Math.round(r.h * dpr);

  const ctx = overlay.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, r.w, r.h);
  if (!settings.dets) return;

  // Même style que la vue locale (gui/video_widget.py _draw_detections) :
  // boîte verte + étiquette "classe score%" sur fond noir translucide.
  ctx.font = "12px ui-monospace, monospace";
  ctx.textBaseline = "top";
  ctx.lineWidth = 2;
  ctx.strokeStyle = "#4eff8f";
  for (const d of detections) {
    const x = d.x * r.w, y = d.y * r.h, w = d.w * r.w, h = d.h * r.h;
    ctx.strokeRect(x, y, w, h);
    const label = `${d.cls} ${Math.round(d.score * 100)}%`;
    const tw = ctx.measureText(label).width + 8;
    const ty = y >= 16 ? y - 16 : y;   // au-dessus, rabattue dedans au bord
    ctx.fillStyle = "rgba(0, 0, 0, .67)";
    ctx.fillRect(x, ty, tw, 16);
    ctx.fillStyle = "#4eff8f";
    ctx.fillText(label, x + 4, ty + 2);
  }
}

new ResizeObserver(drawOverlay).observe($("stage"));
video.addEventListener("load", drawOverlay);   // naturalWidth connu → rect exact

// ── Vidéo H.264 : WS /video + WebCodecs → canvas (PLAN_H264 étape 4) ──
//
// Une access unit Annex-B par frame WS binaire, la première de chaque
// connexion commence par SPS/PPS + image clé (docs/PROTOCOL.md) : pas de
// description avcC, VideoDecoder lit tout en bande, et la chaîne codec
// exacte (avc1.PPCCNN) se lit dans les 3 octets du SPS. Chaque frame est
// dessinée dès décodée — aucun pacing, la réactivité prime (piège n°1).
// Sur erreur AVANT la première frame décodée : codec/config en cause →
// repli MJPEG définitif. Après : accident de flux → reconnexion, la tête
// de la nouvelle connexion refait un départ propre.
// (L'état mode264/ws264/… vit dans le bloc d'état partagé en tête de
// fichier : il est lu dès applySettings(), avant cette section.)

function contientIdr(au) {
  for (let i = 0; i + 3 < au.length; ) {
    if (au[i] === 0 && au[i + 1] === 0 && au[i + 2] === 1) {
      if ((au[i + 3] & 0x1f) === 5) return true;
      i += 3;
    } else i++;
  }
  return false;
}

function codecDepuisSps(au) {
  for (let i = 0; i + 6 < au.length; ) {
    if (au[i] === 0 && au[i + 1] === 0 && au[i + 2] === 1) {
      if ((au[i + 3] & 0x1f) === 7) {
        const hex = (b) => b.toString(16).padStart(2, "0");
        return "avc1." + hex(au[i + 4]) + hex(au[i + 5]) + hex(au[i + 6]);
      }
      i += 3;
    } else i++;
  }
  return null;
}

function creerDecodeur(au) {
  const codec = codecDepuisSps(au);
  if (!codec) return false;              // pas de SPS dans cette AU
  config264 = { codec, optimizeForLatency: true };
  framesDecodees = 0;
  decoder264 = new VideoDecoder({
    output: (frame) => {
      if (video264.width !== frame.displayWidth ||
          video264.height !== frame.displayHeight) {
        video264.width = frame.displayWidth;
        video264.height = frame.displayHeight;
        drawOverlay();
      }
      video264.getContext("2d").drawImage(frame, 0, 0);
      frame.close();
      framesDecodees++;
      lastFrameMs = Date.now();
      stats264();
    },
    error: (e) => {
      if (framesDecodees === 0) fallbackMjpeg("décodeur : " + e.message);
      else if (ws264) ws264.close();
    },
  });
  decoder264.configure(config264);       // codec refusé → callback error
  return true;
}

function fermerDecodeur() {
  if (decoder264) {
    try { decoder264.close(); } catch (e) { /* déjà fermé */ }
    decoder264 = null;
  }
}

function startVideo264() {
  if (!mode264 || ws264 || retry264) return;
  attendCle = true;
  const proto = location.protocol === "https:" ? "wss://" : "ws://";
  const s = new WebSocket(proto + location.host + "/video");
  s.binaryType = "arraybuffer";
  ws264 = s;
  s.onmessage = (e) => {
    const au = new Uint8Array(e.data);
    if (!decoder264 && !creerDecodeur(au)) return;
    if (decoder264.decodeQueueSize > 40) {
      // Décodeur qui ne suit pas (garde-fou, jamais vu) : même règle que
      // partout — on jette TOUT et on repart d'une image clé, jamais un
      // trou partiel dans un codec à état.
      decoder264.reset();
      decoder264.configure(config264);
      attendCle = true;
    }
    const cle = contientIdr(au);
    if (attendCle) {
      if (!cle) return;
      attendCle = false;
    }
    decoder264.decode(new EncodedVideoChunk({
      type: cle ? "key" : "delta",
      timestamp: performance.now() * 1000,   // µs monotone (pas de pacing)
      data: au,
    }));
  };
  s.onclose = () => {
    if (ws264 !== s) return;               // fermeture déjà traitée (repli)
    ws264 = null;
    fermerDecodeur();
    if (mode264 && !reconnectHalted) {
      retry264 = setTimeout(() => { retry264 = null; startVideo264(); }, 2000);
    }
  };
  s.onerror = () => { try { s.close(); } catch (e) { /* déjà fermé */ } };
}

function stopVideo264() {
  if (retry264) { clearTimeout(retry264); retry264 = null; }
  if (ws264) {
    const s = ws264;
    ws264 = null;                          // onclose ne réarmera pas
    try { s.close(); } catch (e) { /* déjà fermé */ }
  }
  fermerDecodeur();
}

function fallbackMjpeg(raison) {
  console.warn("[video] repli MJPEG : " + raison);
  raisonMjpeg = raison;
  mode264 = false;
  stopVideo264();
  video264.hidden = true;
  video.hidden = false;
  kickStream();
}

// Mêmes métriques que les relevés avant-h264 et que l'appli Android
// (logcat HexaVideo) : cadence + écarts inter-frames toutes les ~5 s.
function stats264() {
  const now = performance.now();
  rendus.push(now);
  if (rendus.length < 2 || now - rendus[0] < 5000) return;
  const ecarts = rendus.slice(1).map((t, i) => t - rendus[i]).sort((a, b) => a - b);
  const fen = (now - rendus[0]) / 1000;
  console.log(`[video] ${((rendus.length - 1) / fen).toFixed(1)} i/s, ecarts ms ` +
    `mediane=${Math.round(ecarts[ecarts.length >> 1])} ` +
    `p95=${Math.round(ecarts[Math.floor((ecarts.length - 1) * 0.95)])} ` +
    `max=${Math.round(ecarts[ecarts.length - 1])}`);
  rendus.length = 0;
  rendus.push(now);
}

// ── Santé réseau + relance du flux ──────────────────────────────

let lastKickMs = 0;
function kickStream() {
  lastKickMs = Date.now();
  if (mode264) {
    // Équivalent H.264 du rechargement du <img> : refermer le WS ; sa
    // fermeture réarme la reconnexion (tête SPS/PPS + image clé garantie).
    if (ws264) stopVideo264();
    if (!retry264) startVideo264();
    return;
  }
  // Recharger le <img> relance la connexion MJPEG (cache-buster requis,
  // sinon le navigateur peut réutiliser la connexion moribonde).
  video.src = "/stream?ts=" + Date.now();
}
video.addEventListener("error", () => {
  banner.hidden = false;
  setTimeout(kickStream, 2000);
});
video.addEventListener("load", () => { banner.hidden = true; });

// Choix du flux au chargement (le <img> du HTML n'a pas de src : c'est ici
// que tout démarre, H.264 si WebCodecs existe, MJPEG sinon).
if (mode264) {
  console.info("[video] H.264 (WebCodecs)");
  video264.hidden = false;
  startVideo264();
} else {
  console.info("[video] MJPEG (" + raisonMjpeg + ")");
  video.hidden = false;
  kickStream();
}

// Vidéo vivante : frame H.264 décodée récemment, ou <img> MJPEG dimensionné.
const videoAlive = () =>
  mode264 ? Date.now() - lastFrameMs < 3000 : video.naturalWidth > 0;

setInterval(() => {
  const now = Date.now();
  const age = lastEventMs ? now - lastEventMs : Infinity;
  $("conn").classList.toggle("ok", age < 3000);

  // Fenêtre d'essais : depuis le dernier moment vivant (dernier événement
  // SSE, chargement de page, ou clic « Reconnecter »).
  const retryBase = Math.max(lastEventMs, manualRetryMs, pageLoadMs);
  reconnectHalted = age > 5000 && now - retryBase > RETRY_WINDOW_MS;
  $("btn-reconnect").hidden = !reconnectHalted;

  if (reconnectHalted) {
    // Plus de tentatives : on coupe aussi les retries internes du SSE
    // (EventSource réessaie tout seul sinon) et le WS vidéo. Le bouton
    // « Reconnecter » relancera tout.
    banner.hidden = false;
    $("banner-text").textContent = "FLUX INTERROMPU";
    if (es) { es.close(); es = null; }
    stopVideo264();
  } else if (age > 5000 && now - lastKickMs > 5000) {
    // SSE muet = lien réseau ou serveur en panne : le flux vidéo partage le
    // même chemin, on le relance aussi (EventSource se reconnecte seul).
    banner.hidden = false;
    $("banner-text").textContent = "FLUX INTERROMPU — reconnexion…";
    kickStream();
  } else if (age < 3000 && videoAlive()) {
    banner.hidden = true;
  }
  const dims = mode264
    ? `H.264 ${video264.width || "?"}×${video264.height || "?"}`
    : `MJPEG${raisonMjpeg ? " (" + raisonMjpeg + ")" : ""} ` +
      `${video.naturalWidth || "?"}×${video.naturalHeight || "?"}`;
  $("diag").textContent =
    `SSE : ${age === Infinity ? "jamais reçu" : Math.round(age / 100) / 10 + " s"}` +
    ` | wake lock : ${wakeLock ? "actif" : "—"}` +
    ` | manette : ${padDiag}` +
    ` | ${dims}`;
}, 1000);

$("btn-reconnect").addEventListener("click", () => {
  manualRetryMs = Date.now();     // rouvre une fenêtre de 30 s d'essais
  reconnectHalted = false;
  $("btn-reconnect").hidden = true;
  $("banner-text").textContent = "FLUX INTERROMPU — reconnexion…";
  if (!es) connectSSE();
  kickStream();
});

// ── Manette → WS /input (PLAN_DEPORT_VIDEO étape 5) ─────────────
//
// Boucle requestAnimationFrame : getGamepads() est un instantané, on
// échantillonne et on envoie l'ÉTAT COMPLET à ~50 Hz — jamais des deltas
// (un paquet perdu est corrigé par le suivant), et la fraîcheur des frames
// sert de battement au failsafe côté Jetson. Le mapping, les deadzones et
// l'homme-mort restent sur la Jetson (GamepadThread) : cette page ne
// connaît aucun comportement, elle relaie l'état brut.

let ws = null, wsReady = false, wsRetry = null;
let seq = 0, lastPadSend = 0;

function wsConnect() {
  if (ws || wsRetry) return;
  const proto = location.protocol === "https:" ? "wss://" : "ws://";
  ws = new WebSocket(proto + location.host + "/input");
  ws.onopen = () => { wsReady = true; };
  ws.onclose = () => {
    // 409 = pilotage déjà pris ailleurs, 503 = moteur injoignable, ou perte
    // réseau : dans tous les cas on retente, le slot se libère tout seul.
    ws = null; wsReady = false;
    wsRetry = setTimeout(() => { wsRetry = null; }, 2000);
  };
  ws.onerror = () => { try { if (ws) ws.close(); } catch (e) { /* déjà fermé */ } };
}

function activeGamepad() {
  for (const g of navigator.getGamepads()) {
    if (g && g.connected) return g;
  }
  return null;
}

function padLoop(ts) {
  requestAnimationFrame(padLoop);
  const gp = activeGamepad();
  const piloting = !!(gp && wsReady);
  $("hud-pad").classList.toggle("off", !piloting);
  padDiag = gp ? (wsReady ? "pilote" : "détectée, WS…") : "aucune";
  if (!gp) return;                      // frames taries → failsafe Jetson
  if (!ws && !wsRetry && !reconnectHalted) wsConnect();
  if (!wsReady || ts - lastPadSend < 20) return;   // ~50 Hz max
  lastPadSend = ts;
  ws.send(JSON.stringify({
    seq: seq++,
    axes: gp.axes.slice(0, 4).map((a) => +a.toFixed(3)),
    buttons: gp.buttons.map((b) => [b.pressed ? 1 : 0, +b.value.toFixed(3)]),
  }));
}
requestAnimationFrame(padLoop);

// ── Wake Lock (l'écran ne s'éteint pas pendant le pilotage) ─────

async function acquireWakeLock() {
  if (!("wakeLock" in navigator)) return;   // exige HTTPS (cf. plan 2.3)
  try {
    wakeLock = await navigator.wakeLock.request("screen");
    wakeLock.addEventListener("release", () => { wakeLock = null; });
  } catch (e) { wakeLock = null; }
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") acquireWakeLock();
});
acquireWakeLock();

// ── Plein écran + verrouillage paysage ──────────────────────────

$("btn-fullscreen").addEventListener("click", async () => {
  $("settings").hidden = true;
  try {
    await document.documentElement.requestFullscreen();
    // lock() n'est permis qu'en plein écran ; indisponible sur desktop → try.
    await screen.orientation.lock("landscape");
  } catch (e) { /* desktop ou refus : tant pis, le plein écran suffit */ }
});

// ── Service worker (installabilité PWA) ─────────────────────────

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
