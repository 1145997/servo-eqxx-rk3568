# Hexapod Jetson

**Un hexapode 6 pattes / 18 servomoteurs entièrement piloté par un logiciel maison : moteur de marche C++ temps réel, supervision graphique, et téléopération vidéo à faible latence depuis un téléphone — jusqu'en pleine nature, sans autre réseau que le robot lui-même.**

NVIDIA Jetson Orin Nano ↔ carte servo RP2040 (protocole binaire retrouvé par rétro-ingénierie), GUI PySide6 avec vue 3D, application Android Kotlin/Compose et client web. Fonctionnel, mesuré, piloté sur le terrain.

![Hexapod](yellow2.png)

> [!NOTE]
> **Ce dépôt est un instantané public d'un dépôt de travail privé.** Le code est
> publié intégralement ; l'historique des commits reste privé (il contient des
> références aux sources décompilées de l'application d'origine et des
> identifiants personnels). Les sources décompilées et le firmware constructeur
> ne sont **pas** redistribués, et les identifiants réseau (SSID, tailnet) sont
> anonymisés dans cet instantané. Ce n'est pas un projet créé d'un bloc : c'est
> une photo d'un projet qui vit ailleurs.

---

## Ce que ça fait

Le robot est un kit mécanique [MakeYourPet](https://github.com/MakeYourPet/hexapod) ; tout le logiciel de contrôle, du calcul de la marche au pilotage à distance, a été réécrit de zéro.

| Domaine | Contenu |
|---|---|
| **Locomotion** | Moteur de marche C++ à **142 Hz** : cinématique inverse 3-DOF par patte, **7 allures** (tripod, ripple, wave, amble…), 6 modes de déplacement, oscillation de corps, transitions de pose lissées |
| **Matériel** | Liaison USB série vers la carte Servo2040 (RP2040) en **protocole binaire** rétro-conçu ; capteurs de contact, courant, tension ; relais d'alimentation |
| **Supervision** | GUI PySide6 : vue 3D OpenGL temps réel du robot, test/calibration des 18 servos, télémétrie, journal |
| **Vision** | Détection d'objets YOLOv8n compilée TensorRT sur le GPU de la Jetson, mode « suivi » avec homme-mort |
| **Téléopération** | Vidéo H.264 à 20 i/s (~2 Mbit/s), télémétrie SSE, manette lue côté client à 50 Hz — depuis un navigateur ou l'application Android |
| **Terrain** | Le robot devient son propre point d'accès wifi : téléphone → robot, zéro infrastructure ; démarrage/arrêt du logiciel depuis l'appli |

---

## Le point technique central : un moteur de marche reconstruit par rétro-ingénierie

Le kit d'origine se pilote par une application Android fermée. Plutôt que de
vivre avec, l'application a été **décompilée et analysée au niveau bytecode**
(jadx) : formules de cinématique inverse, tables de phases des allures,
constantes de calibration, machine d'états des modes — puis le firmware de la
carte servo a été disséqué pour retrouver son protocole binaire (SET/GET,
valeurs 14 bits en 2 × 7 bits). L'analyse complète est publiée ici :
[`ANALYSE_APP_CHICASERVER.md`](ANALYSE_APP_CHICASERVER.md) et
[`ANALYSE_FIRMWARE_SERVO2040.md`](ANALYSE_FIRMWARE_SERVO2040.md).

Le tout a ensuite été **réimplémenté en C++** : une boucle unique à 142 Hz qui
calcule la cinématique inverse des 6 pattes, envoie les 18 consignes PWM et
interroge les capteurs en alternance — un seul thread pour toute l'IO série,
après avoir constaté qu'un thread capteurs séparé créait des trous de 150 ms
dans le flux servo. Chaque convention (signes de la FK/IK, miroir
gauche/droite, remap des axes d'Euler) a été **validée sur le robot physique**,
et les écarts au comportement d'origine sont documentés comme tels.

Le détail qui a le plus servi : les sorties de pose (se relever, sortir du mode
« bloc ») sont faites en **record + replay** — la trajectoire d'angles jouée à
l'entrée est enregistrée tick par tick, puis rejouée à l'envers. Une sortie est
ainsi exactement aussi fluide que son entrée, sans réglage manuel.

![Câblage Servo2040](wiring-diagram-servo2040.png)

---

## La téléopération : 20 i/s stables, à faible latence

Le flux vidéo d'origine (MJPEG) saturait le lien : 6,1 Mbit/s pour du 640×360.
La migration vers H.264 — encodeur x264 **partagé** dans le pipeline caméra
(un codec à état ne s'encode pas par client), access units servies en
WebSocket, décodage `MediaCodec` sur Android et `WebCodecs` dans le
navigateur — a été menée par étapes, chacune vérifiée par une mesure :

| Lien wifi domestique, 120 s | i/s | écart médian | p95 | max | accrocs > 150 ms |
|---|---|---|---|---|---|
| MJPEG (référence) | 19,8 | 49 ms | 59 ms | 385 ms | 46/min |
| H.264 | 20,0 | 41 ms | 70 ms | **136 ms** | **0** |

Même cadence, gels supprimés, et surtout **3× de marge radio récupérée** —
c'est elle qui absorbe les mauvais jours. Le serveur garantit un flux
décodable dès la première frame reçue (SPS/PPS + image clé en tête de
connexion) ; un client qui décroche est resynchronisé à l'image clé suivante
plutôt que de dériver en latence. Le MJPEG reste disponible partout en repli,
basculable depuis le menu de l'appli.

Côté sécurité de pilotage : un **failsafe** côté moteur coupe tout mouvement à
la déconnexion du pilote ou après 600 ms sans battement — l'homme-mort reste
sur la gâchette de la manette, que celle-ci soit branchée au robot ou lue par
le navigateur à l'autre bout du réseau.

---

## Architecture

```mermaid
flowchart TB
    subgraph Pilotage["Clients de pilotage"]
        direction LR
        AND["📱 Android<br/>Kotlin · Compose<br/>MediaCodec · DS4 native"]
        WEB["🌐 Navigateur<br/>WebCodecs · Gamepad API"]
        LOC["🎮 Manette locale<br/>evdev"]
    end

    subgraph Jetson["Jetson Orin Nano"]
        GUI["Processus GUI (Python)<br/>caméra + x264 partagé · YOLO TensorRT<br/>serveur de flux : WS vidéo · SSE · WS manette"]
        ENG["Moteur C++ · 142 Hz<br/>IK · allures · modes · failsafe"]
        SYS["Services systemd<br/>lanceur (8081) · déploiement git"]
    end

    S2040["Servo2040 (RP2040)<br/>PWM PIO · ADC"]
    HW["18 servos · 6 capteurs de contact<br/>courant · tension · relais"]

    AND <-->|"HTTP/WS :8080"| GUI
    WEB <-->|"HTTP/WS :8080"| GUI
    LOC --> GUI
    GUI <-->|"TCP :8888"| ENG
    ENG <-->|"USB série · protocole binaire"| S2040
    S2040 --- HW
```

Deux couches strictement séparées : le **moteur C++** (temps réel, un binaire,
un service systemd démarré au branchement USB de la carte) et la **couche
Python** (GUI, caméra, vision, serveur de flux). Sur le terrain, la GUI tourne
sans écran (`QT_QPA_PLATFORM=offscreen`) et se démarre depuis l'appli via un
petit service « lanceur », qui gère aussi la bascule wifi maison ↔ point
d'accès — persistante au redémarrage : on allume le robot dehors, il est
joignable.

Chaque `git push` est récupéré par la Jetson (scrutation), qui recompile le
moteur et ne le redémarre **que si le robot est physiquement au repos**.

---

## Ce qui pourrait vous intéresser

**Le gel qui a appris la règle d'or du lien série.** Un firmware planté mais
toujours énuméré USB laisse `write()` bloquer indéfiniment — et un mutex tenu
pendant cette écriture a gelé tout le moteur, diagnostiqué au backtrace gdb
(tous les threads en `futex_wait`). Depuis : aucune IO série sans borne de
temps, écriture sous `select()` à 200 ms, et reconnexion automatique — un
débranchement/rebranchement de la carte se répare seul en une seconde.

**Une seule source de vérité par donnée.** La calibration des 18 servos vit
dans un JSON unique, chargé à la fois par le moteur C++ (parseur maison, sans
dépendance) et par tous les widgets Python. La leçon vient d'un bug réel : une
vue 3D qui gardait sa propre copie des constantes avait dérivé en silence.

**Le protocole réseau écrit à la main, de bout en bout.** Serveur HTTP/SSE/
WebSocket sans framework côté Python (RFC 6455 minimal), clients WebSocket
sans bibliothèque côté scripts de mesure — et un contrat documenté
([`docs/PROTOCOL.md`](docs/PROTOCOL.md)) que trois implémentations respectent
(web, Android, outils).

**Les mesures avant de croire.** Chaque étape de la migration vidéo a son
critère chiffré dans [`PLAN_H264.md`](PLAN_H264.md), et les outils de mesure
sont dans le dépôt (`scripts/mesure_*.py`) : cadence, centiles d'écarts
inter-images, accrocs par minute. Le plan garde aussi les impasses — comme le
saut d'images « intelligent » qui multipliait par cinq le 95ᵉ centile, mesuré
puis interdit par commentaire.

---

## Stack

| | |
|---|---|
| **Moteur temps réel** | C++17 · CMake · boucle 142 Hz · tests unitaires (13 suites) |
| **Supervision** | Python · PySide6 (Qt 6) · OpenGL · GStreamer (nvarguscamerasrc, x264) |
| **Vision** | YOLOv8n · TensorRT · OpenCV |
| **Android** | Kotlin · Jetpack Compose · MediaCodec · OkHttp · manette DS4 native |
| **Web** | JavaScript natif (aucun build) · WebCodecs · Gamepad API · PWA |
| **Carte servo** | Pimoroni Servo2040 (RP2040) · firmware d'origine · USB CDC |
| **Exploitation** | Jetson Orin Nano (JetPack) · systemd · udev · Tailscale · déploiement par scrutation git |

---

## Organisation du dépôt

```
src/ include/       moteur C++ : walk engine, IK, allures, modes, série, TCP, failsafe
gui/                supervision PySide6, caméra + encodeur H.264, YOLO, serveur de flux
appli-android/      application de pilotage (Kotlin/Compose, MediaCodec)
appli-web/          client web (JS natif, WebCodecs, repli MJPEG)
controller/         pilotage par manette locale (evdev)
scripts/            lanceur terrain, déploiement, webhook, outils de mesure
deploy/             services systemd, règle udev, installation
tests/              tests C++ (moteur) et Python (flux, pilotage réseau, suivi)
docs/PROTOCOL.md    contrat réseau des trois clients
ANALYSE_*.md        rétro-ingénierie de l'app d'origine et du firmware
PLAN_*.md           plans de chantier avec mesures et décisions datées
CLAUDE.md           documentation technique de travail (source unique)
```

La documentation interne est fournie telle quelle, en français : plus de
5 000 lignes d'analyses, de conventions validées sur le robot et de plans de
chantier où chaque étape porte son critère de vérification.

---

## Quelques ordres de grandeur

| | |
|---|---|
| Servomoteurs pilotés | 18 (6 pattes × 3 articulations) |
| Cadence du moteur de marche | 142 Hz |
| Allures de marche | 7 |
| Modes de déplacement | 6 |
| Vidéo téléopération | 640×360 · 20 i/s · ~2 Mbit/s (H.264) |
| Code | ~5 700 lignes C++ · ~11 000 Python · ~2 500 Kotlin |
| Tests | 20 suites (~3 600 lignes) |
| Clients de pilotage | 3 (GUI locale + manette, web, Android) |

---

## Faire tourner le projet

Le projet pilote un robot physique ; sans lui, on peut compiler, exécuter les
tests et lancer la GUI (le moteur passe en **mode simulation** si aucune carte
Servo2040 n'est branchée).

```bash
# Moteur C++ : compilation et tests
cmake -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j$(nproc)

# GUI (PySide6)
pip install -r requirements.txt
python3 gui/app.py

# Tests Python (sans matériel)
python3 tests/test_stream_server.py
```

Sur le robot : `sudo ./deploy/install.sh` installe la règle udev et les
services systemd ; le moteur démarre au branchement de la carte servo.

---

## Licence

MIT — voir [`LICENSE`](LICENSE).

### Travaux tiers

Le logiciel remplace l'application d'origine du kit **MakeYourPet**, publiée
sous licence MIT : <https://github.com/MakeYourPet/hexapod>. Les algorithmes
de marche et le protocole de la carte Servo2040 ont été retrouvés par
rétro-ingénierie de cette application ; la démarche est documentée dans
[`ANALYSE_APP_CHICASERVER.md`](ANALYSE_APP_CHICASERVER.md) et
[`ANALYSE_FIRMWARE_SERVO2040.md`](ANALYSE_FIRMWARE_SERVO2040.md).

Les sources décompilées et le firmware `chica-servo2040_release.uf2` ne sont
**pas** redistribués dans ce dépôt : se référer au dépôt amont ci-dessus.

L'illustration de manette du menu de l'application Android est « Dualshock 4
Layout » par [Tokyoship](https://commons.wikimedia.org/wiki/File:Dualshock_4_Layout.svg)
(Wikimedia Commons, licence CC BY 3.0), recolorée aux couleurs du thème.
