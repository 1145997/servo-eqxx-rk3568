# Plan — passage du flux vidéo MJPEG au H.264

_Ouvert le 2026-08-23. Point de retour : `git checkout avant-h264` (f768a42)._

## Pourquoi

Le flux actuel est du **MJPEG 640×360 @20 i/s qualité 75, soit ~6,1 Mbit/s** :
chaque image est réencodée entière, sans exploiter la ressemblance avec la
précédente. C'est énorme pour cette résolution, et ça place le lien radio au
bord de la saturation en permanence — d'où la fragilité constatée pendant deux
jours de mesures.

Décision utilisateur : **ne pas baisser le nombre d'images/s** (le compromis
« 12 i/s en qualité 60 » a été écarté) et **ne pas acheter de matériel** tant
qu'une voie logicielle existe. Le H.264 divise le débit par 5 à 10 à qualité
égale : ~0,6 à 1 Mbit/s au lieu de 6.

## Faits vérifiés sur la machine (2026-08-23)

- **Pas de NVENC sur l'Orin Nano** : `gst-inspect` ne connaît ni
  `nvv4l2h264enc` ni `nvv4l2h265enc`. Seul `nvjpegenc` (JPEG matériel) existe.
  → l'encodage H.264 sera **logiciel** (`x264enc`, présent et vérifié).
- 6 cœurs, charge ~2,7 avec GUI + caméra + flux. x264 `ultrafast` +
  `zerolatency` à 640×360@20 i/s coûte quelques pourcents d'un cœur.
- Mesures de référence à l'état `avant-h264`, wifi maison, client unique :
  19,8 i/s, écart médian 49 ms, 95e centile 59 ms, max 385 ms,
  46 accrocs > 150 ms par minute.

## Le point d'architecture qui change tout

Aujourd'hui **chaque client `/stream` encode ses propres JPEG** (~11 % d'un
cœur par client). Avec H.264 c'est impossible : le codec est **à état**, une
image dépend des précédentes. Il faut donc **UN encodeur partagé** dans le
pipeline caméra, et N clients qui reçoivent le même train de NAL.

Corollaire : un client qui arrive en cours de route doit recevoir **SPS/PPS +
une image clé** avant de pouvoir décoder. Deux options : mémoriser les
derniers SPS/PPS/IDR et les envoyer en tête de connexion, ou forcer une image
clé à chaque connexion (`force-key-unit` sur `x264enc`).

## Transport — décision à prendre

| Option | Serveur | Appli Android | Client web |
|---|---|---|---|
| **NAL Annex-B sur WebSocket** | simple | `MediaCodec` direct | `WebCodecs` (Chrome) |
| fMP4 sur HTTP (MSE) | empaquetage à écrire | ExoPlayer | MSE, très répandu |
| RTP/RTSP | lourd | lecteur tiers | mal supporté |
| WebRTC | grosse dépendance | natif | natif |

**Recommandation** : NAL Annex-B sur WebSocket. C'est le plus proche de la
philosophie du projet (protocole écrit à la main, zéro dépendance ajoutée),
et le décodage Android par `MediaCodec` est direct. Garder **MJPEG en repli**
(le client web et le diagnostic en dépendent).

## Étapes, chacune vérifiable

1. **Encodeur partagé** dans `gui/camera.py` : branche `x264enc
   tune=zerolatency speed-preset=ultrafast key-int-max=40 bitrate≈1000` en
   parallèle de la sortie RGB existante, exposant les NAL.
   _Vérifier_ : débit mesuré en boucle locale < 1,5 Mbit/s à 20 i/s.
   _Fait (2026-08-23)_ : **1017 kbit/s à 20,2 i/s** sur 60 s de scène réelle
   (`scripts/mesure_h264_local.py`, deux runs concordants à 1 kbit/s près),
   branche RGB intacte à 30 i/s, IDR toutes les 40 images, flux Constrained
   Baseline 640×360 décodé sans erreur (decodebin). Le pic 1 s (~1,95 Mbit/s)
   est le transitoire de démarrage (t=1 s, convergence de la régulation) —
   en régime établi le débit tient ~1,02 Mbit/s. Consommateurs :
   `CameraController.add_h264_listener(cb)` — une access unit Annex-B par
   appel, SPS/PPS répétés devant chaque IDR, un abonné tardif attend sa
   première `keyframe=True` (≤ 2 s) et décode à partir de là.
2. **Route `/video`** (WebSocket) dans `gui/stream_server.py` : envoi des NAL,
   SPS/PPS + image clé en tête de connexion. MJPEG conservé sur `/stream`.
   _Vérifier_ : un client Python reconstitue un `.h264` lisible par ffplay.
   _Fait (2026-08-23)_ : capture PC→robot (`scripts/capture_video_ws.py`) :
   **20,0 i/s à 1002 kbit/s**, première access unit en 0,46 s (AUD + SPS/PPS
   + IDR), fichier reconstitué identifié Constrained Baseline 640×360@20 et
   décodé sans erreur (gst-discoverer + decodebin — pas de ffmpeg sur nos
   machines, preuve équivalente à ffplay). Client trop lent (un GOP = 40 AU
   de retard) : resynchronisé à l'image clé suivante — gel bref plutôt que
   latence croissante (`_VideoFeed`, testé dans `tests/test_stream_server.py`).
   Contrat : `docs/PROTOCOL.md` § WS /video.
3. **Décodeur Android** : `MediaCodec` asynchrone vers une `SurfaceView`,
   remplaçant le lecteur MJPEG de `HexapodClient`.
   _Vérifier_ : image à l'écran, i/s et latence mesurées.
   _Fait (2026-08-23)_ : image à l'écran sur le S21+ (lien AP terrain) ;
   logcat `HexaVideo` sur 60 s : **20,0 i/s stables, écart médian ~49 ms,
   p95 ~80 ms, max 121 ms — zéro accroc > 150 ms**, là où le MJPEG
   `avant-h264` en comptait 46/min avec un max à 385 ms (mesuré lui sur
   wifi maison — le face-à-face rigoureux sur liens identiques est
   l'étape 5). Rendu immédiat sans pacing (+ `KEY_LOW_LATENCY` si supporté) :
   la chaîne n'ajoute que le temps de décodage matériel. Cycle
   quitter/reprendre validé sans crash ni fuite ; `runMjpeg` conservé pour
   le repli (étape 6) mais plus lancé — jamais deux flux sur la radio.
4. **Client web** : `WebCodecs` si disponible, repli MJPEG sinon.
   _Fait (2026-08-24)_ : `VideoDecoder` n'existe qu'en **contexte sécurisé**
   (HTTPS Tailscale, localhost) — en HTTP LAN direct la page reste donc en
   MJPEG, ce qui EST le repli voulu. Vérifié en Chrome headless : HTTP
   direct → « MJPEG (contexte non sécurisé) » ; via tunnel localhost →
   **H.264 WebCodecs à 20,0 i/s** (médiane 39-63 ms, p95 ~70 ms, max
   ≤ 97 ms sur 35 s, stats `[video]` en console — mêmes métriques que le
   logcat Android). Chaîne codec lue dans le SPS (avc1.PPCCNN), départ sur
   image clé, erreur avant 1re frame décodée → repli MJPEG définitif,
   après → reconnexion. Le `<img>` du HTML n'a plus de `src` : jamais deux
   flux à la fois. Le mode et sa raison s'affichent dans le diagnostic
   (menu réglages).
5. **Mesures comparatives** sur les mêmes liens qu'avant (wifi maison et robot
   en point d'accès), face aux chiffres de l'étiquette `avant-h264`.
   _Fait (2026-08-24)_ : outillage `scripts/mesure_mjpeg.py` (l'outil des
   relevés d'origine, reconstruit) et `scripts/capture_video_ws.py`, métriques
   communes dans `scripts/mesure_commun.py`. Relevés de 120 s, scène
   nocturne :

   | Lien | Flux | i/s | méd. | p95 | max | accr./min | kbit/s |
   |---|---|---|---|---|---|---|---|
   | maison (réf. `avant-h264`) | MJPEG | 19,8 | 49 | 59 | 385 | 46 | ~6100 |
   | maison, même soir | MJPEG | 19,9 | 50 | 55 | 217 | 1,5 | 6179 |
   | maison, même soir | H.264 | 20,0 | 41 | 70 | 136 | **0** | **1002** |
   | AP terrain (S21+, logcat) | H.264 | 20,0 | ~50 | ~85 | 208 | 0,5 | ~1000 |

   Lecture : à conditions identiques (même soir, même lien), le H.264 tient
   la même cadence avec un max plus bas, zéro accroc et **6,2× moins de
   débit**. Son p95 est un peu au-dessus du MJPEG (70 vs 55 ms) : tailles
   d'images variables (IDR ~3× les deltas) contre un MJPEG uniforme cadencé
   serveur — imperceptible à 50 ms de période. La radio du soir était calme
   (le MJPEG du jour ne fait que 1,5 accroc/min, loin des 46 de la
   référence) : le vrai gain est la **marge** — 1 Mbit/s sur un lien qui en
   tient ~8, au lieu de 6,1 en permanence au bord de la saturation.
6. **Réglage de repli** : pouvoir revenir au MJPEG depuis le menu de l'appli,
   au cas où le H.264 poserait problème sur le terrain.
   _Fait (2026-08-24)_ : bascule « Flux vidéo MJPEG (repli) » dans le menu
   AFFICHAGE, persistée (SharedPreferences `video_mjpeg`), appliquée à
   chaud : le chemin en cours se termine à sa prochaine itération et
   `videoLoop` lance l'autre — jamais les deux flux à la fois sur la radio.
   Vérifié sur le S21+ (débit wlan0 mesuré) : H.264 ~1,1 Mbit/s ↔ MJPEG
   ~6,3 Mbit/s dans les deux sens, décodeur relancé au retour, et le repli
   survit à un redémarrage complet de l'appli.

## Bilan (chantier terminé le 2026-08-24)

Les six étapes sont livrées et vérifiées. Même vidéo 640×360 à 20 i/s pour
**6× moins de débit radio** (1 Mbit/s au lieu de 6,1), zéro accroc > 150 ms
sur les mesures maison et terrain, un seul encodeur partagé pour tous les
clients, et le MJPEG conservé partout en repli (menu Android, repli
automatique du client web hors contexte sécurisé, /stream intact pour le
diagnostic). Outillage de mesure pérenne : `scripts/mesure_mjpeg.py`,
`scripts/capture_video_ws.py`, `scripts/mesure_h264_local.py`
(métriques communes `scripts/mesure_commun.py`).

_Réglage qualité (2026-08-24, après retour terrain « image pixelisée »)_ :
préréglage `veryfast` (le dé-blocage et le CABAC reviennent → profil High)
et **2000 kbit/s** — toujours 3× sous le MJPEG, ~25 % du lien AP. Piège
rencontré : veryfast réactive le **scenecut** de x264, qui sur scène bruitée
déclenchait une IDR toutes les 4 images (budget ruiné) → coupé
(`option-string=scenecut=0`). Et le flag keyframe servi aux clients est
désormais déduit du **contenu** de l'AU (NAL IDR présent) : le flag
GStreamer ressortait décalé d'une AU derrière h264parse, cassant la
garantie de tête de connexion. Coût mesuré : +0,4 cœur GUI (164 % contre
125 %), 66 % de marge système. Chaîne revalidée de bout en bout : tête
SPS/PPS+IDR, clé toutes les 40 images, MediaCodec, WebCodecs et decodebin
à 20,0 i/s.

## Pièges connus d'avance

- **Latence** : pas d'images B, `zerolatency`, et envoi de chaque NAL dès
  qu'il est produit — sinon on gagne du débit et on perd la réactivité, ce qui
  serait un mauvais échange pour du pilotage.
- **Client tardif** : sans SPS/PPS + IDR, l'image reste noire. C'est le bug
  classique de cette migration.
- **`MediaCodec`** veut des NAL en Annex-B avec les délimiteurs, et ses
  callbacks tournent hors thread UI.
- Le flux MJPEG sert aussi au **diagnostic** (toutes les mesures de ces deux
  jours le parsent) : ne pas le supprimer.
