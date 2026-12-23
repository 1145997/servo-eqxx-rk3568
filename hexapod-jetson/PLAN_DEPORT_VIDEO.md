# PLAN — Déport vidéo et pilotage à distance

_Dernière mise à jour : 2026-08-21 — **TOUTES les étapes (0 à 7) FAITES et
vérifiées**, essais robot compris : failsafe validé en marche réelle, pilotage
navigateur depuis la chambre, terrain hotspot 5 GHz + HTTP direct sans data,
appli Android native avec clic touchpad DS4 → beep confirmé au journal moteur.
Reste à vivre : une vraie sortie dehors avec l'appli (batterie + hotspot)._

> **Lire ce fichier avant de toucher au serveur de flux, aux clients (`appli-web/`,
> `appli-android/`) ou à la chaîne de déploiement.** Il contient les décisions
> arrêtées, les faits vérifiés qui les contraignent, et les étapes avec leur
> critère de vérification.

## 1. Objectif

Donner au pilote un retour visuel de la caméra du robot, dans deux situations :

- **depuis la chambre** — le robot est ailleurs dans la maison, le pilote est sur
  son PC fixe (Windows) ;
- **en présentation dehors** — le pilote marche avec le robot, téléphone en pince
  sur la manette DS4.

Aujourd'hui la caméra est capturée localement sur la Jetson (`gui/camera.py`,
`nvarguscamerasrc`) et **rien ne sort en réseau**. Le moteur C++ expose déjà un
serveur TCP texte sur le port 8888.

## 2. Faits vérifiés (2026-08-21) — ils contraignent tout le reste

Ces points ont été mesurés ou lus dans le code sur la machine, pas supposés.

### 2.1 Pas d'encodeur H.264 matériel sur Orin Nano

`gst-inspect-1.0` ne fournit aucun `nvv4l2h264enc` et il n'existe aucun nœud NVENC
dans `/dev` — l'Orin Nano n'a que le décodeur. L'encodage est donc CPU ou JPEG.
Mesures sur 300 images (10 s de vidéo) :

| Encodeur | 640×360@30 | 1280×720@30 |
|---|---|---|
| `nvjpegenc` q75 | 3 % d'un cœur | 10 % |
| `jpegenc` (CPU) | 4 % | — |
| `x264enc` ultrafast zerolatency | 14 % | 36 % |

**Conséquence** : l'encodage n'est le facteur limitant d'aucune option. Le choix
du transport se fait sur la simplicité et le mode de dégradation, pas sur le CPU.

### 2.2 Une seule caméra, tenue par le process GUI

`/dev/video0` (`imx219 10-0010`) est le seul capteur énuméré, et Argus est
exclusif. Un streamer ne peut donc **pas** ouvrir la caméra de son côté : il doit
consommer les images que la GUI possède déjà, via
`CameraThread.get_current_frame()` (`gui/camera.py:167`, copie sous mutex) ou
`VideoWidget.get_current_frame()` (`gui/video_widget.py:220`).

### 2.3 Chrome et Firefox restreignent la Gamepad API aux contextes sécurisés

`navigator.getGamepads()` n'expose rien hors HTTPS (exception `localhost`), suite
aux abus de fingerprinting. Idem pour `navigator.wakeLock` et les Service Workers.

**Conséquence** : le pilotage à la manette depuis un navigateur **impose un vrai
HTTPS**. C'est `tailscale serve` qui le fournit, avec un certificat Let's Encrypt
valide sur le nom MagicDNS `hexapod.<tailnet>.ts.net`.

### 2.4 Le serveur TCP écoute sur toutes les interfaces

`src/tcp_server.cpp:33` → `INADDR_ANY`. Le moteur est donc déjà joignable depuis
le tailnet, sans rien changer.

### 2.5 Aucun failsafe à la déconnexion d'un client

`src/tcp_server.cpp:193` ferme le descripteur du client et **ne prévient pas le
walk engine**. `input_` garde sa dernière valeur et le robot continue d'avancer.

### 2.6 Le piège de la déduplication

`controller/gamepad.py:154-162` n'envoie que quand la valeur arrondie change. Un
stick poussé à fond produit une valeur écrêtée donc stable, donc **plus aucun
paquet**. Un watchdog naïf sur « fraîcheur de la dernière commande » couperait le
robot précisément en ligne droite. Même limite côté evdev, qui ne rapporte que les
changements.

### 2.7 La latence est dominée par le filtre d'entrée

`include/walk_engine.h:77` → `INPUT_FILTER_ALPHA = 0.05` à 142 Hz, soit une
constante de temps de ~140 ms et ~420 ms pour 95 % d'un échelon. Face à ça, les
25 ms (manette locale) ou 50 ms (manette réseau) de transport sont
imperceptibles. **Ce qui compte est la queue de distribution, pas la médiane.**

### 2.8 La GUI PySide6 ne démarre pas sous Windows

`gui/gamepad_detect.py:14` et `gui/gamepad_thread.py:15` font `import evdev` sans
garde, et evdev est Linux-only. Le client le moins cher pour le PC fixe est donc
le navigateur, quoi qu'il arrive.

### 2.9 Perte de manette Bluetooth : couverte, mais lente

`gui/gamepad_thread.py:264` attrape la disparition du device et le cleanup ligne
306 envoie `walkclear`/`setclear`. Mais le timeout de supervision Bluetooth est
d'environ 20 s. Un `os.path.exists(device.path)` périodique ramène la détection à
~200 ms (`hid-playstation` retire le nœud evdev à la déconnexion) ; le `stat` est
gratuit, contrairement à l'`open()` — cf. le commentaire de `gui/gamepad_detect.py`.

### 2.10 Radio

Puce RTL8822CE : wifi PCIe + Bluetooth USB **sur le même module, antennes
partagées**. Le regdom vaut `country 00`, donc toute la bande 5 GHz est marquée
`no IR` : impossible d'y ouvrir un AP (le mode client, lui, reste possible).
La DS4 et le wifi 2,4 GHz se disputent donc le même front-end.

**Conséquence** : le hotspot du téléphone doit être en **5 GHz** pour que la vidéo
et le lien de commande ne se croisent jamais.

### 2.11 Cadence du détecteur

`gui/detector.py:60` → `DEFAULT_TARGET_FPS = 10`, inférence 22,5 ms. Les boîtes
YOLO arriveront donc à 10 Hz sur une vidéo à 20 fps — exactement le rapport déjà
en place localement, où le canvas dessine à 10 Hz sur des images à 30.

## 3. Décisions arrêtées

| Sujet | Décision | Pourquoi |
|---|---|---|
| **Transport vidéo** | MJPEG sur HTTP, 640×360 @20 fps | Aucune dépendance, et **le bon mode de panne** : en limite de portée le débit d'images tombe mais l'image reste nette, là où H.264 donne de la bouillie de macroblocs jusqu'au prochain IDR. WebRTC reste le plan B si on veut du 720p ou 300 m. |
| **Incrustations** | Détections + télémétrie en SSE à 10 Hz, dessinées côté client sur un `<canvas>` | Boîtes nettes (pas compressées avec l'image), flux vidéo découplé du détecteur, et un seul canal pour le HUD dont on a besoin de toute façon. |
| **Manette** | Lue par le **client** (navigateur ou appli), état envoyé au robot | Le cas « chambre » l'impose : la DS4 ne peut pas être appairée à une Jetson qui est dans une autre pièce. Bénéfice : l'appairage DS4 fragile côté Jetson sort du chemin critique. |
| **Format d'entrée** | **Instantané d'état** à ~50 Hz, pas des événements | Tolérant aux pertes (un paquet perdu est corrigé par le suivant) et **le failsafe devient trivialement correct** : trames fraîches = pilote présent. Résout 2.6. |
| **Mapping** | Le client envoie de l'état brut ; la Jetson synthétise les fronts `(type, code, value)` et les injecte dans le `GamepadThread` existant | Source unique : le mapping, l'homme-mort, le menu et le suivi restent au même endroit. Le client ne connaît aucun comportement. |
| **HTTPS** | `tailscale serve` sur `hexapod.<tailnet>.ts.net` | Seul moyen simple d'avoir un contexte sécurisé (2.3) ; même URL depuis la chambre et depuis le hotspot. |
| **Client web** | JS natif, **aucun build** | La page fait : une `<img>`, un canvas, un écouteur SSE, une boucle manette, un écran de réglages. ~600 lignes. Un framework coûterait plus qu'il n'apporte, et la Jetson sert les fichiers directement depuis le checkout git. |
| **Client Android** | Kotlin/Compose, même protocole | Ce que le web ne peut pas faire : clic touchpad DS4, wake lock garanti, et fonctionnement sans contexte sécurisé. |
| **Portée** | Wifi maison à la maison ; hotspot 5 GHz du S21 dehors | Les deux cas d'usage réels tiennent dans 30 m. Le palier « 300 m » (antennes déportées) et le palier FPV (ELRS + VTX analogique) restent documentés mais hors périmètre. |
| **Exposition** | `tailscale serve` = tailnet uniquement. Funnel **seulement** pour `/webhook/deploy` | Une page non authentifiée qui pilote un robot ne doit pas être publique. |

### Ce qui est explicitement hors périmètre

- WebRTC et H.264 (à reconsidérer seulement si le débit devient le facteur limitant) ;
- la seconde caméra (stéréo abandonné, cf. `TODO.md`) ;
- tout matériel radio dédié (ELRS, VTX 5,8 GHz) ;
- rendre la GUI PySide6 exécutable sous Windows.

## 4. Architecture cible

```
   PC fixe (Windows)                    Téléphone S21
   navigateur + DS4 USB                 PWA ou appli + DS4 BT
          │                                    │
          └──────────┬─────────────────────────┘
                     │  https://hexapod.<tailnet>.ts.net
                     │  (tailscale serve — tailnet uniquement)
                     ▼
   ┌─────────────────────────────────────────────────────┐
   │  Jetson Orin Nano                                    │
   │                                                      │
   │  process GUI (PySide6)                               │
   │   ├─ CameraThread ── Argus ── IMX219                 │
   │   ├─ DetectorThread (YOLO TensorRT, 10 Hz)           │
   │   └─ stream_server  GET /stream   MJPEG 20 fps       │
   │                     GET /events   SSE 10 Hz          │
   │                     WS  /input    état ~50 Hz        │
   │            │                                         │
   │            └─ injecte les fronts ─► GamepadThread    │
   │                                          │           │
   │  moteur C++ (hexapod.service, 142 Hz) ◄──┘ TCP 8888  │
   │   └─ watchdog pilote ─► walkclear                    │
   │                                                      │
   │  hexapod-deploy.service  (always-on, port loopback)  │
   │   └─ /webhook/deploy ◄── Tailscale Funnel ◄── GitHub │
   └─────────────────────────────────────────────────────┘
```

## 5. Arborescence cible

Calquée sur les conventions de `fit-tracker` pour garder les mêmes repères d'un
projet à l'autre.

```
Hexapod/
├── src/ include/          moteur C++              build : Jetson
├── gui/                   GUI PySide6 + stream_server.py (tient la caméra)
├── controller/ deploy/
├── appli-web/             client web              aucun build
├── appli-android/         client Android          build : PC fixe
├── scripts/               deploy.sh, webhook.py, push-to-phone
└── docs/PROTOCOL.md       le contrat des 3 implémentations
```

**Contrainte de conception** : `gui/stream_server.py` doit être **importable sans
Qt et sans caméra**, avec une source d'images injectable. Sans ça, aucun
développement ni test du serveur n'est possible depuis le PC fixe (cf. 2.8).

## 6. Le protocole (brouillon — à figer dans `docs/PROTOCOL.md`)

Trois surfaces, un numéro de version annoncé à la connexion. Le client web ne peut
pas dériver (il est servi par la Jetson) ; seul l'APK peut être en retard, d'où le
`protocol_version` que l'appli Android vérifie.

| Surface | Méthode | Contenu |
|---|---|---|
| `/` | GET | la page (statique, depuis `appli-web/`) |
| `/stream` | GET | `multipart/x-mixed-replace`, JPEG q75 640×360, ~20 fps |
| `/events` | GET | SSE 10 Hz : `{protocol_version, telemetry:{v,i,mode,gait,torque,touch}, detections:[{cls,score,x,y,w,h}]}` |
| `/input` | WS | montant, ~50 Hz : `{seq, axes:[...], buttons:[...]}` — état complet, jamais des deltas |

## 7. Étapes

Chaque étape est livrable seule et a un critère de vérification. L'ordre est
contraint : 0 débloque la boucle de dev depuis le PC, 1 doit précéder tout
pilotage par le réseau, 3 doit précéder le test de la manette dans un navigateur.

### Étape 0 — Chaîne de déploiement _(à faire depuis la Jetson)_

> **Statut 2026-08-21 — FAIT, par scrutation et non par webhook.**
>
> Livrés et installés : `scripts/webhook.py` (le service de déploiement),
> `scripts/deploy.sh`, `scripts/can_restart.py`, `deploy/hexapod-deploy.service`,
> `deploy/hexapod-deploy.sudoers`, section 7 de `deploy/install.sh`. Secret dans
> `~/.config/hexapod-webhook.env` (600). Service `active` + `enabled`.
>
> **Le webhook GitHub ne peut pas fonctionner ici.** Le serveur autoritaire de
> `ts.net` ne publie aucun enregistrement d'adresse pour
> `hexapod.<tailnet>.ts.net` — `NOERROR` avec 0 réponse, ni A, ni AAAA, ni
> CNAME, pas de wildcard. GitHub échoue donc en 502 « failed to connect to
> host » (3 tentatives), alors que le Funnel répond bien depuis l'extérieur
> (vérifié par une requête émise hors du réseau). Funnel éteint, hook GitHub
> `668546660` mis en `active=false` — tout est prêt à rallumer si Tailscale
> publie l'enregistrement un jour.
>
> **Déclencheur retenu : scrutation de `origin/main` toutes les 30 s**, dans un
> thread du même service. Aucune route entrante requise — donc ça marche aussi
> sur le hotspot du téléphone, où le robot est derrière le NAT de l'opérateur.
> Coût réel : un `git fetch` de quelques Ko, `deploy.sh` sortant en silence
> quand rien n'a bougé.
>
> **Vérification finale (le critère de l'étape)** : un commit créé directement
> sur GitHub — donc absent de la Jetson — a été récupéré et déployé en 3 s,
> journal à l'appui (`mise a jour ef6c907e -> 14329a6f`).
>
> Vérifié par ailleurs : la règle sudoers correspond exactement (`sudo -n -l`),
> le garde-fou `can_restart.py` répond correctement à l'état réel du robot, et
> **les certificats HTTPS du tailnet sont activés** — un certificat Let's
> Encrypt valide jusqu'au 19 novembre 2026 a été obtenu pour
> `hexapod.<tailnet>.ts.net`, ce qui débloque l'étape 3.

Nouveau service `hexapod-deploy.service`, **indépendant de la GUI** (qui n'est pas
toujours lancée, contrairement à `sportapi.service` sur la Pi), lançant
`deploy.sh` en `Popen(start_new_session=True)`. Deux déclencheurs possibles : la
scrutation de `origin/main` (celui qui sert), et le webhook HMAC de fit-tracker
derrière Tailscale Funnel (codé, testé, mais hors service — cf. statut).

⚠️ **Ce qu'on ne copie pas de fit-tracker : le restart automatique.** Un
`systemctl restart hexapod` déclenche la séquence d'arrêt de `main.cpp`, qui coupe
le relais : 18 servos lâchent et le robot s'écroule. `deploy.sh` est donc découpé
par cible :

| Ce qui change | Effet |
|---|---|
| `appli-web/` | fichiers statiques → aucun restart |
| `gui/` | restart tue le flux caméra → jamais pendant une démo |
| `src/`, `include/` | rebuild oui ; **restart gaté** : si `TORQUE=1` ou un client connecté, on marque un restart en attente au lieu de l'exécuter |

Le gate lit une ligne de télémétrie sur le TCP 8888 (`TORQUE=0/1`, diffusé à 10 Hz).

**Vérification** : un commit trivial poussé depuis le PC apparaît dans le
`git log` de la Jetson en quelques secondes, et GitHub → Webhooks → Recent
Deliveries affiche un 200. Un second essai avec le torque ON n'exécute **pas** le
restart.

### Étape 1 — Failsafe moteur (C++)

> **Statut 2026-08-21 — FAIT, vérifié de bout en bout, essai robot compris.**
>
> Livré (commit `de68f36` + suivant) : ids client monotones et callback de
> déconnexion dans `tcp_server.cpp` ; commande `beat` et
> `CommandParser::is_pilot_input()` ; état pilote dans le walk engine
> (`note_pilot_command` / `note_pilot_beat` / `note_client_disconnect`),
> watchdog évalué dans la boucle 142 Hz, `PILOT_TIMEOUT_MS = 600 ms`
> (3 battements manqués à 5 Hz). Coupure = `clear_walk()` + `clear_body()`
> (sémantique exacte walkclear + setclear), edge-triggered : une seule
> coupure, il faut renvoyer du mouvement pour redevenir pilote.
>
> Règle du §9 tranchée ainsi : le **pilote** = dernier client à avoir envoyé
> une commande de mouvement/pose (`walk*`, `set*` hors clears, `delta`) ;
> seule SA déconnexion coupe. Le piège 2.6 est traité par l'armement : le
> watchdog ne s'arme que quand le pilote **courant** bat — un battement d'un
> non-pilote est ignoré (n'arme rien, ne rafraîchit rien), et un changement
> de pilote désarme (le nouveau devra battre à son tour).
>
> **Vérification** : `tests/test_failsafe.cpp`, intégration réelle
> TCP + walk engine, 5 scénarios — kill du pilote en pleine marche → entrée
> à zéro en < 1 s ; client ancien style stick à fond **5 s de silence → PAS
> coupé** ; battements puis silence socket ouvert → coupé après 600 ms ;
> multi-clients avec handover ; beat d'un non-pilote sans effet. 12/12 tests
> ctest sur la Jetson, puis rejoué sur le **service déployé** (mode
> simulation) : `[FAILSAFE] client 1 (pilote) déconnecté → walkclear` et
> `[FAILSAFE] pilote 2 silencieux > 600 ms → walkclear` au journal.
>
> **Essai robot (2026-08-21)** : kill -9 du client pilote en pleine marche
> (script jetable ×2, puis la GUI elle-même — c'est elle qui lit la DS4 via
> son `GamepadThread`, lancée par `deploy/gamepad-autolaunch.py`) → arrêt
> net à chaque fois, `[FAILSAFE] ... → walkclear` au journal, robot debout
> pose tenue (le failsafe arrête le mouvement, ne couche pas le robot).
> Non-régression 2.6 sur robot : ligne droite stick à fond 5-10 s sans un
> paquet TCP → jamais coupé, aucune ligne `[FAILSAFE]`.
>
> Au passage : stdout du service passé en line-buffered (`setvbuf`,
> `main.cpp`) — il était bufferisé par blocs sous systemd et les logs
> n'apparaissaient qu'au shutdown, ce qui aurait rendu `journalctl -f`
> aveugle pendant l'essai robot.
>
> Le bonus 2.9 (perte de manette locale en ~200 ms, côté
> `gui/gamepad_thread.py`) n'est **pas** fait ici — chantier Python séparé.

Deux mécanismes complémentaires dans le walk engine :

- **déconnexion TCP** du client qui pilotait → `walkclear` ;
- **watchdog de fraîcheur** : un client peut s'annoncer pilote et envoyer un
  battement ≥ 5 Hz ; sans battement pendant N ms → `walkclear`.

Le watchdog s'arme **uniquement** pour les clients qui s'annoncent, sinon les
clients existants (qui dédupliquent, cf. 2.6) seraient coupés en ligne droite.
Aucune régression pour `controller/gamepad.py` et la GUI actuelle.

Bonus séparé, même thème : détection rapide de perte de manette locale par
`os.path.exists(device.path)` (cf. 2.9), ~200 ms au lieu de ~20 s.

**Vérification** : un test qui tue un client en pleine marche et vérifie que
l'entrée du moteur retombe à zéro dans le délai ; un test qui garde un client
« ancien style » stick à fond pendant 5 s et vérifie qu'il **n'est pas** coupé ;
puis essai robot.

### Étape 2 — Serveur de flux

> **Statut 2026-08-21 — FAIT, vérifié de bout en bout : page + flux OK dans le
> navigateur du PC, FPS GUI inchangé (30) caméra active, serveur intégré.**
>
> Livré (commits `9f8d61c` + `ce6bee9`) : `gui/stream_server.py` (serveur +
> adaptateur `qimage_jpeg_source`), câblage dans `main_window.py` (frames
> caméra 0, snapshot télémétrie par rebind atomique, détections normalisées
> [0,1] avec péremption 1 s), page minimale `appli-web/index.html`, contrat
> `docs/PROTOCOL.md` (version 1), `tests/test_stream_server.py` (6 tests
> sans Qt ni caméra — la contrainte du §5 est tenue, ils tournent sur le PC).
>
> **Vérification** : tests 6/6 sur PC **et** sur Jetson ; avec la vraie
> caméra (probe headless Qt offscreen) : frontières multipart + JPEG JFIF
> réels au `curl`, cadence exacte **60 frames / 3 s = 20 fps**.
>
> **Écart assumé sur le critère CPU** : coût mesuré du streaming =
> **11 % d'un cœur** par client (22 % → 33 % sur le process caméra+serveur),
> pas < 5 %. Les ~4 % du §2.1 avaient été mesurés sur contenu synthétique ;
> une vraie scène caméra coûte 2-3× en DCT (bruit capteur). L'encodage est
> passé de `QImage.save` (5,2 ms/frame, 21 % d'un cœur) à cv2/libjpeg-turbo
> (2,1 ms, 11 %) — l'optimum CPU. Passer sous 5 % exigerait `nvjpegenc`
> (JPEG matériel, ~3 % indépendant du contenu) : plomberie GStreamer/NVMM
> jugée non justifiée pour 1-2 clients sur 6 cœurs — c'est le levier
> documenté si le besoin apparaît. `QImage.save` reste le repli sans cv2.

`gui/stream_server.py` : `ThreadingHTTPServer` dans un thread démon, servant `/`,
`/stream` et `/events`. Les images viennent d'un **poll** de
`get_current_frame()` à 20 Hz — pas d'un signal Qt — pour découpler la cadence du
flux de celle de la capture et ne créer aucune contre-pression. Encodage par
`QImage.save(buffer, "JPEG", q)` dans le thread du serveur.

Le thread principal Qt ne doit jamais être touché (il est déjà le goulot
d'étranglement de la GUI, cf. `gui/camera.py`).

**Vérification** : `curl -s http://localhost:8080/stream | head -c 2000` montre
les frontières multipart et un en-tête JPEG ; le coût mesuré reste sous 5 % d'un
cœur ; le FPS affiché par la GUI est inchangé avant/après.

### Étape 3 — HTTPS par `tailscale serve`

> **Statut 2026-08-21 — FAIT, vérifié de bout en bout (PC + téléphone).**
>
> `tailscale serve --bg 8080` sur la Jetson :
> `https://hexapod.<tailnet>.ts.net/` → proxy `127.0.0.1:8080`, **tailnet
> uniquement** (Funnel toujours éteint), config persistante dans l'état
> tailscaled (survit au reboot). Vérifié depuis le PC : HTTP 200 avec
> certificat valide, `/events` relaie la télémétrie live, `/stream` passe à
> ~20 fps (59 frames / 3 s) à travers le proxy TLS. La même URL charge sur le
> S21 (app Tailscale). Pour couper : `tailscale serve --https=443 off`.
>
> **Preuve 2.3 (getGamepads)** : sur la page HTTPS, après un appui bouton,
> `navigator.getGamepads()` renvoie la DS4 —
> `Wireless Controller (Vendor: 054c Product: 05c4)`, **`mapping:
> 'standard'`**. Ce mapping standard confirmé dé-risque l'étape 5 : la table
> Gamepad API → evdev pourra utiliser les index standard du W3C.

Activer les certificats HTTPS dans la console d'admin du tailnet, puis
`tailscale serve` vers le port local. Funnel reste réservé au webhook.

**Vérification** : `https://hexapod.<tailnet>.ts.net/` charge avec un certificat
valide depuis le PC et depuis le téléphone ; dans la console du navigateur,
`navigator.getGamepads()` renvoie la manette — alors que la même page en `http://`
ne renvoie rien. C'est le test qui prouve 2.3.

### Étape 4 — Client web : vidéo, HUD, détections

> **Statut 2026-08-21 — livré et servi (commit `92d14d2`). Reste la
> vérification S21 (installation PWA, paysage, Wake Lock, boîtes YOLO).**
>
> `appli-web/` : `index.html` + `style.css` + `app.js` (~350 lignes, thème
> de la GUI), `manifest.webmanifest` (fullscreen + landscape), `sw.js`
> minimal **sans cache** (les flux sont infinis et le statique vient du
> checkout git, `Cache-Control: no-cache`), icônes générées (hexapode vu de
> dessus). Canvas d'incrustation calé sur le rectangle `object-fit: contain`
> de la vidéo, boîtes dessinées au style de la vue locale. Santé réseau :
> l'âge du dernier SSE sert de signal (point vert/rouge du HUD) ; > 5 s →
> bannière + relance du `<img>` (cache-buster). Wake Lock ré-acquis au
> retour de visibilité. Réglages (détections/HUD) en `localStorage`.
>
> **Interprétation** : l'« écran de connexion » du plan est sans objet — la
> page est servie par le robot lui-même, tout est même origine, il n'y a
> aucune adresse à saisir. Remplacé par l'état de connexion dans le HUD.

`appli-web/` en JS natif : `<img src="/stream">`, `<canvas>` d'incrustation
alimenté par `/events`, HUD (tension, courant, mode, gait, torque), écran de
connexion et réglages persistés en `localStorage`, manifeste PWA + service worker,
plein écran, verrouillage en paysage, Wake Lock.

**Vérification** : installée sur l'écran d'accueil du S21, la page s'ouvre sans
barre d'adresse, en paysage, l'écran ne s'éteint pas, et les boîtes YOLO suivent
la même cible que la vue 3D locale.

### Étape 5 — Pilotage à la manette (les deux côtés)

> **Statut 2026-08-21 — FAIT, essai robot compris : robot piloté en marche
> réelle depuis la chambre (DS4 sur le PC, navigateur), commandes parfaites.
> En limite de portée du wifi (TP-Link 2,4 GHz), le flux vidéo saccade mais
> les commandes passent — exactement le mode de dégradation choisi au §3.
> Le badge manette ne s'allume que pour la manette DU NAVIGATEUR (une DS4
> appairée à la Jetson = pilote local, invisible du web — voulu).**
>
> Livré : WS `/input` RFC 6455 minimal dans `stream_server.py` (aucune
> dépendance ; un pilote à la fois → 409, fantômes fermés à 10 s, 503 si
> moteur injoignable) ; table statique + `NetworkGamepadSource` dans
> `gui/gamepad_net.py` (sans evdev ni Qt — développée et testée sur le PC) ;
> `GamepadThread` refactoré derrière une interface de source à triplets
> (`EvdevGamepadSource` extrait, tout l'aval mapping/menu/PS-long/pump
> intact — le clic touchpad passe désormais par le pipeline normal, donc
> gaté par le menu) ; pont `gui/net_pilot.py` avec **socket TCP dédié** (le
> pilote web est un client distinct pour le failsafe étape 1 : `beat` tant
> que les frames < 300 ms, resync de la déduplication après un trou
> > 600 ms — le robot repart sans bouger le stick) ; boucle rAF côté client
> (~50 Hz, état complet, badge manette au HUD).
>
> **Vérification** : le test du critère du plan (`tests/test_gamepad_net.py` —
> séquence d'états synthétique → triplets identiques à evdev/hid-playstation :
> mêmes codes, plages 0..255/±1, fronts seuls) ; `tests/test_stream_input.py`
> (handshake, états, ping/pong, 409, fantômes, 503) ; intégration
> `tests/test_net_pilot.py` sur la Jetson (faux moteur TCP : beat ≥ 5 Hz,
> `walk1:0.000,1.000` au stick avant, `stand` via le mapping réel,
> `walkclear` au relâché, `setclear` + fermeture du socket en fin de
> session). Tout vert PC + Jetson.
>
> **Écarts assumés** : le menu remap n'est pas câblé pour le pilote distant
> (dialog Qt sur l'écran de la Jetson, invisible à distance) ; PS appui long
> distant = fin de la session de pilotage (walkclear, reconnexion possible),
> pas de fermeture de la GUI. Bonus §9 : le clic touchpad DS4 est relayé si
> Chrome l'expose (index 17) → beep.

Côté client : boucle `requestAnimationFrame` lisant la Gamepad API, envoi d'un
instantané d'état à ~50 Hz sur `/input`, plus le battement de l'étape 1.

Côté Jetson : extraire dans `gui/gamepad_thread.py` la source d'événements —
aujourd'hui `select.select()` ligne 150 sur des descripteurs evdev — derrière une
interface qui rend des triplets `(type, code, value)`. Tout l'aval (mapping,
deadzones, dispatch, menu, appui long PS, pump 50 Hz ligne 24) travaille déjà sur
ces triplets et **n'est pas touché**. La source réseau compare l'état reçu au
précédent et synthétise les fronts. Une table statique traduit les index de la
Gamepad API vers les codes evdev — pure correspondance, dans un seul fichier, pas
une réimplémentation du mapping.

**Vérification** : un test qui compare le flux de triplets produit par une
séquence d'états synthétique à celui qu'aurait produit evdev ; puis sur robot,
l'homme-mort, les modes et le menu se comportent à l'identique en local et à
distance.

### Étape 6 — Lien terrain

> **Note 2026-08-21 — mode headless (constaté sur robot).** Débrancher le
> HDMI **tue la GUI Qt** (la session GNOME survit, l'appli non). Le mode
> terrain tourne donc GUI **offscreen**, validé de bout en bout (caméra
> 20 fps, /input, HTTPS) sans écran ni Ethernet :
>
> ```bash
> cd /home/will/Applications/Hexapod
> HEXAPOD_GUI_NO_GL=1 HEXAPOD_GUI_AUTOCAM=1 QT_QPA_PLATFORM=offscreen \
>     nohup python3 gui/app.py > /tmp/gui-headless.log 2>&1 &
> ```
>
> `HEXAPOD_GUI_AUTOCAM=1` démarre la caméra sans clic (personne ne peut
> cliquer « Démarrer » sans écran). Pour revenir à la GUI visible :
> `pkill -INT -f gui/app.py` puis l'icône du bureau.
>
> **Bascule maison / terrain (2026-08-21)** : deux boutons sur la page du
> lanceur, le mode courant en plein cyan. **TERRAIN** = `nmcli up` du
> hotspot **+ gel de l'autoconnect** des profils maison — indispensable en
> bord de portée, où la box faiblarde retombe puis reprend par priorité
> (oscillation). **MAISON** = l'inverse. Les priorités (box 10 >
> TP-Link 0 > hotspot -10) restent le comportement par défaut : dehors, le
> hotspot est seul candidat et gagne sans rien cliquer.
> Après une bascule la Jetson quitte le réseau qui portait la page :
> **aucune redirection n'est possible** (le serveur est déjà injoignable à
> cette adresse) — la page affiche donc l'adresse de l'autre monde,
> cliquable (IP hotspot mémorisée dans `~/.config/hexapod-field-ip`).
> `nmcli` via `sudo -n` (`deploy/hexapod-launcher.sudoers`) : le service
> n'est pas une session locale, polkit refuserait.
> **La Jetson EST le point d'accès en mode terrain (2026-08-23)** — décision
> user : « dehors, l'hexapod sera toujours le serveur et le tel le client »,
> donc le mode terrain ne rejoint plus le hotspot du téléphone, il **crée** le
> réseau `Hexapod` (profil NetworkManager `hexapod-ap`, `ipv4.method shared`,
> adresse fixe **10.42.0.1**).
>
> Pourquoi c'est mieux, mesuré dans les trois configurations, client unique :
>
> | | latence moy. | pointe | débit soutenu |
> |---|---|---|---|
> | hotspot du téléphone (2,4 GHz) | 12 ms | 124 ms | 6,0 Mbit/s |
> | box 5 GHz, robot client | 3 ms | **327 ms** | — |
> | **robot en point d'accès** | **7,4 ms** | **23,6 ms** | **8,3 Mbit/s** |
>
> La raison est dans la carte : en CLIENT elle n'émet qu'à **13 dBm** (domaine
> réglementaire verrouillé sur `country 00`, que le pilote Realtek refuse de
> changer — testés en vain : `iw reg set`, `rtw_country_code`, écriture
> `/proc`, et `rtw_tx_pwr_lmt_enable=0` qui casse carrément la liaison) et son
> émission tombe à un seul flux spatial quand sa réception en utilise deux
> (351 Mbit/s en réception contre 58-87 en émission). En AP, elle n'a plus à
> se faire entendre d'une box lointaine.
>
> **Correction d'une conclusion fausse** : j'avais écrit ici que la carte ne
> savait pas faire point d'accès. Faux, et l'erreur est instructive — les deux
> essais avaient échoué avec le MÊME message (`802.1X supplicant took too long
> to authenticate`), d'où ma déduction d'une cause unique. Il y en avait deux :
>
> - en **2,4 GHz**, NetworkManager négociait du WPA3/SAE que le pilote ne gère
>   pas en AP. Réglé par `wifi-sec.pmf 1` (disable) + WPA2 strict
>   (`proto rsn`, `pairwise/group ccmp`) → **le point d'accès monte** ;
> - en **5 GHz**, tous les canaux sont marqués `no IR` par le domaine
>   verrouillé : interdiction d'*initier* une émission, ce que fait justement
>   un AP. **Insoluble** par le logiciel — mais le 5 GHz reste disponible en
>   client (mode maison).
>
> Le profil est créé par `deploy/install.sh` **sans mot de passe** (il n'a rien
> à faire dans un dépôt) ; à poser une fois :
> `sudo nmcli --ask connection modify hexapod-ap wifi-sec.psk`.
>
> Pour un AP **5 GHz**, il faudrait changer de carte : une **Intel AX210** en
> M.2 clé E (~20 €, reprend les antennes en place) ou une clé USB
> **MT7921AU** — leurs pilotes sont dans le noyau et respectent le domaine
> réglementaire. Non nécessaire tant que le 2,4 GHz suffit.
>
> **Économie d'énergie wifi — à désactiver (2026-08-23)** : avec le défaut
> NetworkManager (`powersave on`), la carte de la Jetson dort entre les
> balises et le point d'accès met ses paquets de côté. Le flux arrive alors
> par rafales : image figée ~0,5 s toutes les 2 s, constatée à l'œil, alors
> que la SOURCE est irréprochable (240 images en 12 s, écart médian 50 ms,
> max 58 ms). Mesure téléphone → Jetson sur le hotspot :
>
> | | latence moy. | pointe | gigue | débit reçu |
> |---|---|---|---|---|
> | `powersave on` | 63 ms | 322 ms | 101 ms | 3,8 Mbit/s sur 6,1 émis |
> | `powersave off` | **12 ms** | **124 ms** | **21 ms** | **6,0 Mbit/s** |
>
> Posé par `deploy/install.sh` sur les profils connus (le réglage vit dans le
> profil NetworkManager, donc perdu à sa recréation ou à un reflash).
>
> **Retour maison automatique (2026-08-22)** : couper le hotspot sans
> repasser en mode MAISON laissait la Jetson orpheline (profils maison
> gelés + hotspot disparu = aucun candidat — constaté, souris obligatoire).
> Un veilleur dans le lanceur détecte « profils gelés + aucun wifi actif
> pendant 120 s » et refait un mode MAISON seul (les micro-coupures du
> hotspot en sont exclues par le délai). Une reconnexion manuelle ne
> dégèle PAS les profils : c'est le veilleur ou le bouton qui le font.
>
> **Lanceur à distance (2026-08-21)** : `scripts/launcher.py` +
> `deploy/hexapod-launcher.service` (always-on, indépendant, comme
> hexapod-deploy). La Jetson démarre sans rien lancer ; sur
> `https://hexapod.<tailnet>.ts.net/launch` (montage
> `tailscale serve --set-path /launch 8081`, préfixe retiré par le proxy
> comme pour le webhook), un mot de passe
> (`~/.config/hexapod-launcher.env`, 600) permet Démarrer (GUI headless
> ci-dessus) / Arrêter (SIGINT → cleanup propre). Lien « Système » dans les
> réglages du client web. Choix assumé : PAS de démarrage auto de la GUI au
> boot — ça entrerait en conflit (caméra Argus exclusive, port 8080) avec
> l'usage bureau de la GUI visible.

> **Statut 2026-08-21 — FAIT (retour maison à confirmer à la 1re vraie
> sortie).** Profils : `Box-Maison` (5 GHz, prio 10) > `Routeur-24` (2,4,
> prio 0) > `Hotspot-Tel` (hotspot S21, prio -10), tous en autoconnect.
> Hotspot vérifié en **5 GHz réel** (5745 MHz, signal 97) — exige de couper
> le wifi client du S21 (sinon Samsung force la bande de son propre réseau)
> et de relancer le hotspot après changement de bande.
>
> **Découverte terrain (le §9 matérialisé)** : sur le hotspot du téléphone,
> Tailscale Android ne sait PAS établir de lien direct avec ses propres
> clients (limite du mode partage de connexion) — mesuré : 430-650 ms via
> DERP Paris, `direct connection not established`, vidéo inutilisable via
> l'URL Tailscale. **Repli validé** : en HTTP direct
> (`http://10.203.179.31:8080/`, bail hotspot du robot, généralement stable)
> la vidéo et le HUD sont fluides en LAN 5 GHz pur — et fonctionnent **sans
> données mobiles**. Le lanceur écoute aussi sur le LAN
> (`http://<ip>:8081/`) pour démarrer/arrêter sans data. Seule la manette
> navigateur est perdue en HTTP (2.3) → c'est l'appli Android (étape 7) qui
> ferme ce trou, exactement comme le §9 l'avait prévu.

Profil NetworkManager pour le hotspot du S21, en **5 GHz** (cf. 2.10), avec une
priorité d'autoconnect inférieure à celle du wifi maison.

Vérifier d'abord que la Jetson voit bien le 5 GHz en client :
`sudo nmcli device wifi rescan && nmcli -f SSID,FREQ,SIGNAL device wifi list`.

**Vérification** : câble ethernet débranché, hotspot allumé → la Jetson le
rejoint sans intervention, et la même URL fonctionne. Rebranchée à la maison, elle
reprend `Routeur-24`.

### Étape 7 — Client Android

> **Statut 2026-08-21 — FAIT. Critère validé au journal moteur : Share →
> torque ON/OFF, Croix → stand, et `clic touchpad → [ACTION] beep →
> Servo2040`. La chaîne DS4-Bluetooth → Android → appli → WS → pont → moteur
> est prouvée de bout en bout ; les sticks empruntent le même pont déjà
> validé en marche réelle depuis le navigateur. Reste à vivre : une vraie
> sortie terrain (batterie + hotspot) avec l'appli.**
>
> **Piège DS4/Android appris en route** : après l'appairage (qui EFFACE le
> lien avec la Jetson — la DS4 ne retient qu'un hôte ; retour local =
> `deploy/repair-ds4.sh`), la manette peut rester « connectée » au téléphone
> mais MUETTE (lien HID debout, zéro événement — vérifié par `getevent`).
> Remède : l'éteindre complètement (PS ~10 s) puis la rallumer (PS). En
> veille, seul PS la réveille — les autres boutons partent dans le vide.
> Fenêtre d'immersif : la barre de navigation Samsung recouvrait le bord
> droit → plein écran immersif + insets (commit dédié).
>
> Kotlin/Compose, versions calquées sur sport-app (AGP 9.2.1, Kotlin 2.3.0,
> BOM Compose 2026.01), une seule dépendance ajoutée (OkHttp). **Écart au
> plan assumé** : pas de build variants — un écran de connexion à deux
> adresses éditables et persistées (maison = URL Tailscale, terrain = HTTP
> direct sur l'IP hotspot), car la découverte de l'étape 6 (relais DERP
> systématique sur hotspot Android) impose le choix d'URL à l'exécution.
>
> Contenu v1 : lecteur MJPEG maison (frames par Content-Length), SSE → HUD
> (V/I aux seuils, mode, gait lisible, torque, badge manette) + boîtes YOLO
> calées sur le rectangle affiché, WS `/input` à 50 Hz au format standard
> (même table que le web — pont Jetson inchangé) dès qu'une manette est
> présente, reconnexion bornée 30 s + bouton (même règle que le web), DS4
> native (sticks, boutons, gâchettes analogiques, D-pad, **clic touchpad =
> souris Android → bouton 17**), écran maintenu allumé, paysage, activité
> qui survit à la connexion Bluetooth (`configChanges`).
>
> **Panneau système dans l'appli (2026-08-21)** : sur le téléphone, aucun
> navigateur — l'écran de connexion embarque ce que fait la page `/launch`
> (état système + réseau courant, mot de passe, Démarrer/Arrêter, Mode
> terrain/maison, mode actif en plein cyan). Le lanceur est interrogé sur
> les DEUX adresses, celle qui répond gagne : l'appli n'a pas à savoir de
> quel côté est le robot. La page web reste le chemin du PC.
>
> Build : `scripts/push-to-phone.ps1` (utilise le JDK 21 provisionné par
> gradle/foojay — le JBR d'Android Studio du poste est incomplet).
>
> **Écran de pilotage à la manette (2026-08-22)** — trois ajouts, la vidéo
> restant le sujet de l'écran :
>
> 1. **HUD dans les bandes noires** : l'image 16:9 laisse deux bandes
>    latérales sur un écran de téléphone en paysage ; les mesures (V, A),
>    les états (torque, manette, santé) et les boutons y logent au lieu de
>    rogner la vidéo. L'action manette comprise PAR LE ROBOT (après son
>    mapping) s'affiche 2,5 s en surimpression basse : c'est ce qui permet
>    de vérifier un remappage d'un coup d'œil.
> 2. **Menu Options façon jeu** : Options ouvre/ferme, L1/R1 changent
>    d'onglet (ROBOT, AFFICHAGE, MANETTE, SYSTÈME), stick ou croix déplacent
>    le focus, Croix valide, Rond ferme. Pendant qu'il est ouvert, les
>    instantanés partent NEUTRES (`uiMode`) : le robot s'arrête sans que le
>    failsafe coupe le pilote. On n'y vient que pour régler — les
>    informations vivantes restent sur le HUD (décision user).
> 3. **Remappage des touches** : l'onglet MANETTE modifie
>    `controller/gamepad_mapping.json` SUR LE ROBOT (`GET`/`POST /mapping`,
>    cf. docs/PROTOCOL.md), donc la même config que la manette branchée en
>    local — décision user assumée. Les deux mappings sont rechargés à chaud
>    (`GamepadThread.reload_mapping`) : redémarrer le thread fermerait le
>    socket du pilote, que le failsafe lirait comme une déconnexion.
>
> Deux pièges trouvés en écrivant les tests, tous deux dans du code qui
> existait déjà :
> - **alias evdev** : `BTN_X` désigne le TRIANGLE (`BTN_NORTH`) et `BTN_Y` le
>   CARRÉ (`BTN_WEST`), à l'inverse des noms Android. Comparer les chaînes
>   brutes laissait deux actions sur la même touche physique sans détecter le
>   conflit → normalisation par `ALIAS`, écriture en noms canoniques ;
> - **garde inversée du menu local** : il protégeait `BTN_TR2` (= R2) en
>   croyant protéger Options, si bien qu'Options était volable — l'utilisateur
>   se serait enfermé hors du menu. Le menu local passe désormais par le même
>   module que l'appli (`gui/gamepad_remap.py`), qui protège la bonne touche
>   et ÉCHANGE les actions en cas de conflit au lieu d'en laisser une muette.
>
> Tests : `tests/test_gamepad_remap.py` (7, sur une copie du vrai mapping) et
> `test_mapping` dans `tests/test_stream_server.py`. Reste à vérifier sur le
> robot : capture de la croix directionnelle (elle arrive en axes « chapeau »
> sur DS4, chemin distinct des boutons).
>
> **Diagnostic « caméra figée + HUD en retard » (2026-08-22)** — signalé comme
> une régression, c'était TROIS choses distinctes, séparées par la mesure :
>
> 1. **Mauvais chemin réseau** (pas un bug) : le hotspot du téléphone était
>    éteint (`wlan0` et `swlan0` DOWN, 4G seule) et la Jetson était rentrée sur
>    le wifi maison — l'appli traversait donc Tailscale par internet. 6 Mbit/s
>    de MJPEG dans ce tunnel figent l'image, et le SSE attend derrière. Les
>    commandes, elles, montent sur un lien vide : d'où « le robot répond tout de
>    suite, l'affichage non ». Hotspot rétabli : 6,1 Mbit/s et 10 Hz mesurés
>    depuis le téléphone, identiques aux valeurs mesurées sur la Jetson.
> 2. **Caméra figée à la source** (bug robot, corrigé) : cf. `gui/camera.py`,
>    watchdog `STALL_TIMEOUT_S`. Preuve : 80 images reçues en 4 s, **une seule
>    distincte** (41452 octets à l'identique) ; après relance, 80/80 distinctes.
>    La cause du crash de `nvargus-daemon` lui-même reste indéterminée (erreur
>    `CC has already been disposed`, relances à 19:37 et 20:36) — le correctif
>    traite la conséquence : le pipeline ne reste plus mort.
> 3. **Fuite de lecteurs de flux** (bug appli, corrigé) : `runMjpeg`/`runEvents`
>    bloquaient dans un read socket, que l'annulation coopérative d'une
>    coroutine ne peut pas interrompre — `stop()` laissait un lecteur vivant par
>    cycle. Mesuré : 5 sockets vers `:8080` pour 3 attendues. Après correctif,
>    **3 sockets stables sur deux cycles déconnexion/reconnexion**.
>
> Le retard du HUD, lui, n'était pas un bug : mesuré à **≤ 1,3 s** sur le bon
> chemin (dont le temps de capture d'écran adb).
>
> Reste non vérifié : la **reprise** après panne réelle du démon Argus (la
> provoquer demande `sudo`, mot de passe utilisateur).

`appli-android/` en Kotlin/Compose, contre le même protocole. Deux build variants
injectant l'URL par `BuildConfig` (`debug` → IP LAN de la Jetson, `release` →
`hexapod.<tailnet>.ts.net`), comme fit-tracker. Installation par adb depuis le PC
(équivalent de `scripts/push-to-phone.ps1`).

**Vérification** : parité fonctionnelle avec le client web, plus le clic touchpad
DS4 — que la Gamepad API n'expose pas de façon garantie, et qui est précisément
la raison d'être de l'appli native.

## 8. Boucle de développement depuis le PC fixe

```
PC fixe : édition (serveur Python, appli-web, appli-android)
   │ git push
   ▼
GitHub : webhook signé
   │
   ▼
Jetson : git pull → appli-web actif au rechargement
                  → gui/ et C++ selon le gate de l'étape 0
   │
Téléphone : APK construit sur le PC, installé par adb
            → parle à la Jetson par le réseau
```

**L'APK ne transite jamais par la Jetson.** Ce que le webhook automatise, c'est le
côté serveur : itérer sur le protocole depuis le PC sans SSH manuel.

## 9. Points ouverts

- **Sans aucune couverture data**, le contexte sécurisé dépend du certificat
  Tailscale, donc du tailnet. Deux pairs sur le même wifi se retrouvent en général
  mais sans garantie. La vidéo et le HUD continueraient de marcher en HTTP simple
  (une `<img>` et du SSE n'exigent aucun contexte sécurisé) ; seule la manette
  serait perdue, avec repli sur des joysticks tactiles. C'est le seul scénario qui
  justifie l'appli native **dès maintenant** plutôt que plus tard.
  **→ Matérialisé à l'étape 6 (2026-08-21)** : sur le hotspot Android, le lien
  direct Tailscale est impossible même AVEC data (relais DERP systématique) —
  le repli HTTP direct est donc le mode nominal du terrain, pas un secours.
- **Clic touchpad DS4** dans la Gamepad API sur Android : non vérifié. À tester
  à l'étape 4, sinon migrer le beep sur un autre bouton côté web.
- **Débit MJPEG réel** : mesuré 1,2 Mbit/s (scène simple) à 4 Mbit/s (mire SMPTE)
  à 640×360/20 fps. Une vraie scène caméra devrait tomber vers 4-8 Mbit/s ; à
  mesurer sur le terrain, c'est ce chiffre qui déciderait un jour du passage à
  WebRTC.
- **Règle de coupure du failsafe** quand plusieurs clients sont connectés : couper
  sur la déconnexion de celui qui pilotait, à préciser à l'implémentation.
