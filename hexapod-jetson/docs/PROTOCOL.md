# Protocole du déport vidéo / pilotage à distance

_Créé à l'étape 2 du PLAN_DEPORT_VIDEO — version de protocole : **1**._

Le contrat des trois implémentations : serveur (`gui/stream_server.py`),
client web (`appli-web/`), client Android (`appli-android/`, étape 7).

## Versionnage

`protocol_version` (entier) est annoncé dans chaque événement `/events`. Le
client web est servi par la Jetson et ne peut pas dériver ; seul l'APK Android
peut être en retard — il doit vérifier ce numéro et refuser de piloter s'il ne
le connaît pas.

## Surfaces HTTP

Port local **8080** (le moteur C++ est sur 8888, le webhook de deploy sur
8001). À l'étape 3, `tailscale serve` exposera ce port en HTTPS sur
`hexapod.<tailnet>.ts.net`.

### GET /

Fichiers statiques servis depuis `appli-web/` (`/` → `index.html`). Aucun
build : la Jetson sert le checkout git.

### GET /stream

`multipart/x-mixed-replace; boundary=hexapodframe`, parties `image/jpeg`
(q75, ≤ 640×360 ratio préservé), ~20 images/s.

Caméra arrêtée : la connexion reste ouverte sans données, les images arrivent
quand la caméra démarre (un client connecté en avance n'a pas à recharger).

### WS /video — flux H.264 (PLAN_H264 étape 2)

WebSocket **descendant, binaire**. Chaque frame WS est une access unit H.264
**Annex-B complète** (640×360, 20 i/s, profil High, ~2 Mbit/s, encodeur
partagé — cf. `gui/camera.py` ; les clients lisent le profil réel dans le
SPS, ne pas coder ces valeurs en dur). Le serveur garantit un flux
décodable dès la première frame reçue : elle commence par SPS/PPS + image
clé. L'attente de cette première frame peut durer jusqu'à 2 s (l'intervalle
d'images clés).

Client trop lent (file de 40 access units pleine, soit un intervalle
d'images clés de retard) : le serveur jette tout et reprend à l'image clé
suivante — un gel bref plutôt qu'une latence qui grandit. Concaténer les
frames reçues donne un `.h264` brut lisible tel quel (ffplay).

Le client n'envoie **rien** après le handshake (le serveur ne lit pas).
Pas de limite de connexions. Caméra arrêtée : la connexion reste ouverte
sans données, comme /stream. Décodage : `MediaCodec` (Android, étape 3),
`WebCodecs` (web, étape 4 — contexte sécurisé requis : en HTTP LAN direct
le client web reste en MJPEG) — MJPEG `/stream` reste le repli et l'outil
de diagnostic.

### GET /events

Server-Sent Events, un événement JSON toutes les 100 ms (10 Hz) :

```json
{
  "protocol_version": 1,
  "telemetry": {
    "v": 7.4, "i": 1.2,
    "mode": "standard", "gait": "tripod", "torque": true,
    "touch": [false, false, false, false, false, false]
  },
  "detections": [
    {"cls": "person", "score": 0.91, "x": 0.31, "y": 0.12, "w": 0.2, "h": 0.6}
  ]
}
```

- `telemetry` = `{}` tant que le moteur C++ n'a rien diffusé (GUI déconnectée
  du TCP 8888). Ordre `touch` : L1, L2, L3, R1, R2, R3.
- `detections` : coordonnées **normalisées [0,1]** relatives à l'image source
  (`x`,`y` = coin haut-gauche) — indépendantes de la résolution affichée.
  `[]` quand la détection est arrêtée (> 1 s sans mise à jour).

### WS /input — pilotage (étape 5)

WebSocket montant. **Un seul pilote à la fois** : une 2e connexion reçoit
`409` (le client réessaie, le slot se libère à la déconnexion) ; un client
silencieux > 10 s est fermé (fantôme) ; `503` si le moteur C++ est
injoignable.

Frames texte JSON à ~50 Hz, **état complet, jamais des deltas** (un paquet
perdu est corrigé par le suivant, et la fraîcheur des frames sert de
battement au failsafe) :

```json
{"seq": 123, "axes": [0.0, -1.0, 0.0, 0.0],
 "buttons": [[0, 0.0], [1, 1.0], "..."]}
```

- `axes` : 4 floats [-1, 1] aux index du standard mapping W3C
  (0/1 = stick gauche x/y, 2/3 = stick droit x/y, haut = négatif) ;
- `buttons` : paires `[pressed 0|1, value 0..1]` aux index standard ;
  l'index 17 (clic touchpad DS4, non-standard Chrome) est relayé s'il
  existe → beep ;
- `seq` : entier croissant (diagnostic, non interprété côté serveur).

Côté Jetson : le pont (`gui/net_pilot.py`) convertit ces états en fronts
evdev (`gui/gamepad_net.py`, table statique index → codes, valeurs aux
plages hid-playstation) et les injecte dans le `GamepadThread` existant —
mapping, deadzones, homme-mort et actions **identiques au pilotage local**.
Il parle au moteur par un **socket TCP dédié** (le pilote web est un client
distinct pour le failsafe étape 1) et envoie `beat` tant que les frames sont
fraîches (< 300 ms). Après un trou de frames > 600 ms (coupure watchdog
probable), la déduplication est réinitialisée : l'état complet est ré-émis
et le robot repart sans que l'utilisateur bouge le stick.

### POST /command — action ponctuelle du menu

Corps `{"cmd": "sit"}`. La commande part sur le **socket du pilote** (même
identité que les mouvements aux yeux du failsafe). Seules les commandes d'une
liste blanche sont acceptées (`COMMANDES_AUTORISEES`, `gui/stream_server.py`) :
`400` sinon, `409` si aucun pilote n'est connecté.

### GET / POST /mapping — remappage des touches (étape 7)

Le menu de l'appli modifie **la configuration du robot**
(`controller/gamepad_mapping.json`), celle qu'utilise aussi la manette branchée
sur la Jetson : une seule config, un remappage vaut pour les deux pilotages.
Les deux mappings sont rechargés à chaud, sans couper la session du pilote
(couper équivaudrait à une déconnexion, donc à un `walkclear` en pleine marche).

`GET /mapping` → `{"touches": [...]}`, une entrée par action :

```json
{"action": "sit", "touche": "BTN_EAST", "libelle": "Rond",
 "libelle_action": "Sit (assis)", "verrouille": false}
```

`POST /mapping` avec `{"action": "sit", "index": 1}` (`index` = standard
mapping W3C, comme `/input`) :

- `200 {"ok": true, "touches": [...]}` — la liste à jour évite un second appel ;
- `409 {"ok": false, "raison": "..."}` — refus à AFFICHER, pas une panne.

Règles appliquées côté robot (`gui/gamepad_remap.py`, source unique) :

- **Options (`BTN_START`) est intouchable** : c'est la seule touche qui ouvre
  le menu, la donner à autre chose enfermerait l'utilisateur dehors ;
- assigner une touche déjà prise **échange** les deux actions, plutôt que d'en
  laisser une sans touche ;
- les sticks (`axes`) ne se remappent pas ici : leur rôle est structurel.
