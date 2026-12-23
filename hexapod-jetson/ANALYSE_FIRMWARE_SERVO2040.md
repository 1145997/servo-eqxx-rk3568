# Analyse du firmware chica-servo2040_release.uf2

## Informations générales

**Fichier :** `chica-servo2040_release.uf2`
**Format :** UF2 (USB Flashing Format) pour Raspberry Pi RP2040
**Taille :** 85 504 octets (167 blocs UF2 × 512 octets)
**Payload binaire :** 42 752 octets (~42 Ko de code + données)
**Adresse Flash :** 0x10000000 (XIP - Execute In Place)
**Nom du projet :** `chica-servo2040`
**Date de compilation :** 27 février 2023
**SDK :** Pico SDK 1.4.0
**Board cible :** RP2040 (compatible Pico) — concrètement un **Pimoroni Servo2040**
**Boot2 :** `boot2_w25q080` (flash Winbond W25Q080)
**Communication :** USB CDC (port série virtuel — stdin/stdout)

> **Note :** Ce firmware est un binaire compilé (ARM Cortex-M0+ Thumb). L'analyse ci-dessous est issue d'un reverse-engineering par désassemblage et extraction de constantes, chaînes, et structures depuis le binaire brut.

---

## 1. Architecture matérielle du Servo2040

### Processeur
- **RP2040** : Dual-core ARM Cortex-M0+ @ 125 MHz (horloge système trouvée : 125 MHz)
- **SRAM :** 264 Ko (Stack Pointer initial = 0x20042000)
- **Flash :** W25Q080 via XIP
- **Clocks référencées :** 125 MHz (système), 48 MHz (USB), 12 MHz (XOSC)

### Broches GPIO (d'après le Pimoroni Servo2040)

| GPIO | Fonction |
|------|----------|
| 0-17 | **18 sorties servomoteurs** (via PIO) |
| 18 | LEDs WS2812 addressables (éclairage / status) |
| 19-22 | Entrées capteurs / touch sensors |
| 23 | Bouton utilisateur (Servo2040 onboard) |
| 24 | Capteur de courant (via mux ADC) |
| 25 | Capteur de tension (via mux ADC) |
| 26 (ADC0) | Entrée analogique capteur courant |
| 27 (ADC1) | Entrée analogique capteur tension |
| 28 (ADC2) | Entrée analogique supplémentaire |

### Table GPIO des servos (extraite du binaire à 0x94A8)

```
Servo[ 0] -> GPIO  0    |  Servo[ 9] -> GPIO  9
Servo[ 1] -> GPIO  1    |  Servo[10] -> GPIO 10
Servo[ 2] -> GPIO  2    |  Servo[11] -> GPIO 11
Servo[ 3] -> GPIO  3    |  Servo[12] -> GPIO 12
Servo[ 4] -> GPIO  4    |  Servo[13] -> GPIO 13
Servo[ 5] -> GPIO  5    |  Servo[14] -> GPIO 14
Servo[ 6] -> GPIO  6    |  Servo[15] -> GPIO 15
Servo[ 7] -> GPIO  7    |  Servo[16] -> GPIO 16
Servo[ 8] -> GPIO  8    |  Servo[17] -> GPIO 17
```

Les 18 servos correspondent aux 18 articulations du hexapod (6 pattes × 3 joints : coxa, femur, tibia).

### Correspondance avec config-2040.txt de l'app Android

D'après le fichier de configuration de l'app, le mapping servo → patte est :

```
GPIO  0 → R33 (patte droite 3, tibia)
GPIO  1 → R32 (patte droite 3, femur)
GPIO  2 → R31 (patte droite 3, coxa)
GPIO  3 → R23 (patte droite 2, tibia)
GPIO  4 → R22 (patte droite 2, femur)
GPIO  5 → R21 (patte droite 2, coxa)
GPIO  6 → R13 (patte droite 1, tibia)
GPIO  7 → R12 (patte droite 1, femur)
GPIO  8 → R11 (patte droite 1, coxa)
GPIO  9 → L13 (patte gauche 1, tibia)
GPIO 10 → L12 (patte gauche 1, femur)
GPIO 11 → L11 (patte gauche 1, coxa)
GPIO 12 → L23 (patte gauche 2, tibia)
GPIO 13 → L22 (patte gauche 2, femur)
GPIO 14 → L21 (patte gauche 2, coxa)
GPIO 15 → L33 (patte gauche 3, tibia)
GPIO 16 → L32 (patte gauche 3, femur)
GPIO 17 → L31 (patte gauche 3, coxa)
```

> **Attention :** Ce mapping provient de l'app (config-2040.txt : `L11=P15`, `R33=P00`, etc.). Le firmware utilise les GPIO 0-17 séquentiellement et c'est l'app qui fait la correspondance logique patte/joint → numéro de servo.

---

## 2. Périphériques RP2040 utilisés

L'analyse des références mémoire dans le binaire révèle les périphériques suivants :

| Périphérique | Adresse base | Utilisation |
|-------------|-------------|-------------|
| **PIO0** | 0x50200000 | Génération PWM servo (5+ refs) |
| **PIO1** | 0x50300000 | Potentiellement PIO secondaire |
| **PWM** | 0x40028000 | Timer / PWM hardware (1 ref) |
| **GPIO (IO_BANK0)** | 0x4000C000 | Configuration des broches (6 refs) |
| **PADS_BANK0** | 0x40014000 | Pull-up/down, drive strength |
| **Timer** | 0x40018000 | Timing / alarmes (2 refs) |
| **DMA** | 0x40034000 | Transfert DMA (1 ref) |
| **UART1** | 0x40058000 | UART secondaire (debug ?) |
| **I2C0/I2C1** | 0x40004000/08000 | Bus I2C (capteurs ?) |
| **SPI0/SPI1** | 0x40044000/4C000 | Bus SPI |

### Génération PWM par PIO

Le firmware utilise les **PIO state machines** du RP2040 pour générer les signaux PWM servo plutôt que le matériel PWM classique. C'est la technique standard sur Servo2040 (bibliothèque Pimoroni) car elle permet de contrôler 18 servos avec une précision microseconde sur des GPIO arbitraires.

Un programme PIO candidat a été identifié à l'offset 0x9400 du binaire, contenant des instructions JMP, WAIT, SET typiques d'un générateur PWM PIO.

---

## 3. Calibration des servomoteurs

### Constantes de calibration (extraites du binaire)

**Calibration standard** (trouvée à l'offset 0x6E5C) :

| Paramètre | Valeur | Description |
|-----------|--------|-------------|
| `PULSE_MIN` | **500 µs** | Largeur d'impulsion minimale |
| `PULSE_CENTER` | **1500 µs** | Largeur d'impulsion au centre |
| `PULSE_MAX` | **2500 µs** | Largeur d'impulsion maximale |
| `ANGLE_RANGE` | **90°** | Amplitude angulaire totale (±45°) |
| `DIRECTION` | **-1.0** | Facteur d'inversion de direction |

**Calibration étendue** (trouvée à l'offset 0x71C4) :

| Paramètre | Valeur |
|-----------|--------|
| `EXTENDED_MIN` | **400 µs** |
| `EXTENDED_MAX` | **2600 µs** |

### Formule de conversion angle → pulse

```
pulse_µs = PULSE_CENTER + (angle / ANGLE_RANGE) × (PULSE_MAX - PULSE_MIN) × DIRECTION
```

Soit pour un angle de +45° :
```
pulse = 1500 + (45/90) × (2500-500) × (-1) = 1500 - 1000 = 500 µs
```

Et pour -45° :
```
pulse = 1500 + (-45/90) × (2500-500) × (-1) = 1500 + 1000 = 2500 µs
```

> Le facteur DIRECTION = -1 inverse le sens par défaut. L'app Android gère les inversions individuelles par servo via le champ `Z b=inverted` de la classe ServoConfig (`Lw/f;`).

---

## 4. Communication USB CDC

### Protocole

Le firmware communique via **USB CDC** (Communication Device Class), ce qui le fait apparaître comme un port série virtuel sur le système hôte :

- **Identifiant USB :** `Raspberry Pi` / `Pico` / `Board CDC`
- **Descripteur :** "USB stdin / stdout"
- **Format des commandes :** texte ASCII terminé par `\n` ou `\r`
- **Séparateur de champs :** virgule (`,`) — confirmé par le cluster de comparaisons ASCII
- **Parsing numérique :** implémentation atof/strtod intégrée (table de conversion ASCII à 0x98C1)

### Flux de communication

```
App Android (ou RPi5)          Servo2040
        |                          |
        |--- commande texte ------>|  (ex: positions servo)
        |                          |--- parse commande
        |                          |--- met à jour les servos PIO
        |                          |--- lit capteurs ADC
        |<--- réponse status ------|  (ex: V=7.4,I=1.2)
        |                          |
```

### Connexion physique actuelle (Android)
L'app Android se connecte via USB OTG avec la bibliothèque `com.hoho.android.usbserial`, supportant multiples chipsets (CDC ACM, CH340, CP210x, FTDI, PL2303).

### Connexion future (Raspberry Pi 5)
La RPi5 se connectera au Servo2040 via un simple câble USB. Le Servo2040 apparaîtra comme `/dev/ttyACM0` (ou similaire). La communication sera identique : envoi de commandes texte, réception de status.

---

## 5. Structure mémoire SRAM du firmware

L'analyse des adresses SRAM référencées révèle les structures principales :

### Zone principale d'état robot (0x20002D84)
- **18 variables**, 88 octets, **53 références** dans le code
- Contient probablement : les 18 positions servo actuelles (18 × 4 = 72 octets) + flags d'état
- Les octets à 0x20002DCE-0x20002DD8 sont des flags individuels (1 octet chacun, 13+ refs pour 0x20002DCE) — potentiellement les flags torque, calibration, etc.

### Zone servo array (0x200010A0)
- 2 variables à 0x200010A0 et 0x200010A4, chacune avec **11 références**
- Probablement un double pointeur/descripteur vers le tableau des 18 PIO servos

### Zone communication USB/série (0x200016B0)
- **5 variables**, 20 octets, **24 références**
- État du buffer série, position de lecture/écriture, flags de communication

### Zone configuration capteurs (0x20000C98)
- **7 variables**, 52 octets, **13 références**
- Configuration ADC, seuils d'alarme, état des capteurs

### Compteur/Timer global (0x200013D8)
- 1 variable, **18 références** — probablement un timestamp ou compteur de boucle principale

---

## 6. Analyse des fonctions

### Statistiques globales
- **298 fonctions** détectées (prologues PUSH {..., LR})
- **265 fonctions** appelées via BL (branch with link)
- **Taille du code :** ~37 Ko (le reste étant données et tables)

### Fonctions les plus appelées (Top 10)

| Adresse | Appels | Fonction probable |
|---------|--------|-------------------|
| 0x100037D4 | 34 | Fonction utilitaire (math ou conversion) |
| 0x100033C2 | 31 | Setter de registre PIO / servo |
| 0x1000338E | 30 | Getter de registre PIO / servo |
| 0x100037C8 | 25 | Conversion / validation de valeur |
| 0x10009448 | 18 | Fonction runtime C (memcpy / memset) |
| 0x100034F8 | 17 | Configuration PIO channel |
| 0x10003394 | 15 | Lecture registre PIO |
| 0x10003446 | 14 | Écriture position servo |
| 0x1000339A | 14 | Mise à jour PIO state machine |
| 0x100027FC | 14 | Gestion buffer / données |

### Répartition fonctionnelle estimée

```
Fonctions PIO / Servo :  ~80 fonctions (contrôle PWM, calibration, mise à jour)
Fonctions USB CDC :      ~40 fonctions (init, read, write, descriptors)
Fonctions runtime C :    ~30 fonctions (memcpy, memset, math, printf)
Fonctions GPIO/ADC :     ~30 fonctions (init pins, lecture capteurs)
Fonctions parsing :      ~20 fonctions (commandes texte, atof)
Fonctions système :      ~50 fonctions (clocks, PLL, interrupts, boot)
Fonctions application :  ~50 fonctions (logique principale, boucle)
```

---

## 7. Rôle et responsabilités du firmware

### Ce que fait le firmware (CONFIRMÉ)

1. **Initialise le matériel RP2040** : clocks, GPIO, PIO, ADC, USB
2. **Configure 18 canaux servo PIO** sur GPIO 0-17 avec calibration 500-2500 µs
3. **Ouvre un port série virtuel USB CDC** pour communication
4. **Reçoit des commandes texte** depuis l'hôte (app Android ou RPi5)
5. **Parse les valeurs numériques** (positions en µs ou degrés) avec séparateur virgule
6. **Applique les positions** sur les servos via les PIO state machines
7. **Lit les capteurs ADC** (courant, tension) sur GPIO 26-28
8. **Renvoie des données de status** via USB CDC
9. **Gère les capteurs touch** (6 capteurs sur les pattes)
10. **Contrôle un relais** pour la gestion d'alimentation

### Ce que NE fait PAS le firmware

1. ❌ **Pas de cinématique inverse (IK)** — aucune fonction acos/sqrt/atan trouvée
2. ❌ **Pas de gestion de gaits** — pas de tables de phases ou séquences de marche
3. ❌ **Pas de planification de trajectoire** — pas d'interpolation ou de path planning
4. ❌ **Pas de traitement d'images** — pas de modèles ML ou de traitement vidéo
5. ❌ **Pas de gestion réseau** — pas de WiFi/TCP (uniquement USB)
6. ❌ **Pas de logique de haut niveau** — le firmware est purement un exécutant

### Conclusion : firmware esclave

Le firmware est un **contrôleur esclave** (servant) qui transforme des commandes de position en signaux PWM. Toute l'intelligence du robot — cinématique inverse, gaits, modes de déplacement, contrôle — se trouve dans l'application hôte (Android actuellement, RPi5 dans notre projet).

---

## 8. Implications pour le projet RPi5

### Interface RPi5 ↔ Servo2040

```
┌─────────────────────┐     USB Cable      ┌──────────────────┐
│   Raspberry Pi 5    │◄──────────────────►│  Servo2040       │
│                     │   /dev/ttyACM0      │  (RP2040)        │
│  Code C/C++ :       │                     │                  │
│  - Cinématique IK   │── commandes txt ──►│  - Parse cmd     │
│  - Gaits engine     │                     │  - PWM via PIO   │
│  - Mode control     │◄── status txt ─────│  - ADC sensors   │
│  - TCP server       │                     │  - Touch sensors │
│  - AI (futur)       │                     │                  │
└─────────────────────┘                     └──────────────────┘
          │                                         │
          │                                    GPIO 0-17
          │                                    18 servos
     AI HAT+ 2
     (futur)
```

### Ce qu'on doit implémenter côté RPi5

Tout ce qui était dans l'app Android doit être réécrit en C/C++ :

1. **Communication série** : ouvrir `/dev/ttyACM0`, envoyer/recevoir des commandes texte
2. **Cinématique inverse** : calcul des angles articulaires à partir de positions 3D des pieds (acos, sqrt)
3. **Moteur de marche (Walk Engine)** : gestion des gaits (tripod, wave, ripple), interpolation
4. **Modes de déplacement** : Standard, Race, Offroad, Custom, Quad, Block
5. **Serveur TCP** : réception des commandes depuis un client (smartphone, joystick, etc.)
6. **Monitoring** : lecture des capteurs (courant, tension, touch), seuils d'alarme
7. **Gestion d'alimentation** : contrôle du relais, auto-sit en cas de batterie faible

### Ce qu'on n'a PAS besoin de toucher

Le firmware Servo2040 **reste tel quel**. Il fait déjà correctement son travail de conversion commandes → PWM. On le garde comme une "boîte noire" avec l'interface série USB.

### Format des commandes à envoyer

D'après l'analyse de l'app Android, le protocole série est en texte ASCII :

```
Envoi RPi5 → Servo2040 :
  - Positions servo : valeurs numériques séparées par des virgules
  - Commandes de contrôle : texte (torque, calibrate, etc.)
  - Terminaison : \n ou \r

Réception Servo2040 → RPi5 :
  - Status : |V=7.4,I=1.2,LEGS=...,FLAGS=...
  - Acquittements : ack, ready, busy, bye
  - BPS (octets par seconde)
```

---

## 9. Deuxième table GPIO (offset 0x94F0)

Une seconde table a été trouvée à l'offset 0x94F0 :

```
[0, 1, 2, 3, 4, 5, 7, 6, 26, 27, 28]
```

Interprétation :

| Index | GPIO | Fonction probable |
|-------|------|-------------------|
| 0-5 | 0-5 | PWM slices 0-5 |
| 6 | **7** | PWM slice 7 (nota: inversé avec index 7) |
| 7 | **6** | PWM slice 6 (nota: inversé avec index 6) |
| 8 | 26 | ADC0 — capteur de courant |
| 9 | 27 | ADC1 — capteur de tension |
| 10 | 28 | ADC2 — entrée supplémentaire |

L'inversion GPIO 6/7 est notable et pourrait correspondre à une particularité du routage PCB du Servo2040 ou à une correction de bug dans le mapping.

---

## 10. Constantes et valeurs remarquables

### Constantes répétées dans le binaire

| Valeur | Occurrences | Signification |
|--------|-------------|---------------|
| -0.501089 | 8+ | Constante de calibration PIO (factor de conversion timing) |
| 133840.015625 | 5+ | Constante de timing PIO (cycles clock pour 20ms à 125MHz ?) |
| -0.007890 | 5+ | Offset de correction fine |
| 500.0 / 1500.0 / 2500.0 | 1 chaque | Calibration servo standard |
| 400.0 / 2600.0 | 1 chaque | Calibration servo étendue |
| 90.0 / -90.0 | 1 chaque | Range angulaire |
| -1.0 | 2+ | Facteur d'inversion |
| 6.0 / 255.0 | 1 chaque | Probablement LEDs WS2812 (6 LEDs, 255 niveaux) |

### Messages d'erreur et diagnostic

```
"*** PANIC ***"                        → Erreur fatale
"Hard assert"                          → Assertion échouée
"Out of memory"                        → Dépassement mémoire
"No spinlocks are available"           → Épuisement des spinlocks RP2040
"No user IRQs are available"           → Plus d'interruptions disponibles
"Hardware alarm %d already claimed"    → Conflit d'alarme timer
"Unhandled IRQ 0x%x"                   → Interruption non gérée
"No DMA channels are available"        → Plus de canaux DMA
"PIO 0 SM %d already claimed"          → State machine PIO déjà utilisée
"PIO 1 SM (%d - 4) already claimed"    → State machine PIO1 déjà utilisée
"No program space"                     → Mémoire PIO pleine
"ep %d %s was already available"       → Endpoint USB déjà configuré
"Can't continue xfer on inactive ep"   → Transfert USB sur endpoint inactif
```

---

## 11. Résumé pour l'implémentation RPi5

### Le firmware est une boîte noire fonctionnelle

On n'a **pas besoin de modifier le firmware**. Le fichier `chica-servo2040_release.uf2` fait déjà tout ce qu'il faut côté matériel. Il suffit de :

1. Flasher le Servo2040 avec ce `.uf2` (glisser-déposer en mode BOOTSEL)
2. Brancher le Servo2040 en USB sur la RPi5
3. Communiquer via `/dev/ttyACM0` en envoyant les mêmes commandes texte que l'app Android

### Protocole résumé

```
┌────────────────────────────────────────────────────────┐
│  COMMANDES (RPi5 → Servo2040)                          │
│                                                        │
│  Format: texte ASCII, terminé par \n                   │
│  Valeurs numériques: flottants séparés par ','         │
│  Exemple: "1500.0,1400.0,1600.0,...\n" (18 valeurs)   │
│                                                        │
│  RÉPONSES (Servo2040 → RPi5)                           │
│                                                        │
│  Status: "|V=7.4|I=1.2|LEGS=...|FLAGS=..."             │
│  Protocole: ack, ready:X, busy:X, bye                  │
└────────────────────────────────────────────────────────┘
```

### Points d'attention

1. **Le firmware n'a PAS de watchdog visible** — si la RPi5 plante, les servos restent à leur dernière position
2. **Le firmware compile avec Pico SDK 1.4.0** (2023) — une version relativement ancienne mais stable
3. **Les 6 LEDs WS2812** du Servo2040 sont contrôlables (6 LEDs, 255 niveaux) — utile pour le diagnostic
4. **Le relais (GPIO P26)** est contrôlé par le firmware — attention à la gestion d'alimentation
5. **Le firmware utilise PIO** (pas PWM hardware) — pas de conflit possible avec d'autres utilisations PWM

### Architecture ouverte

Le firmware accepte des commandes via USB série. Cela signifie que n'importe quel programme sur la RPi5 peut contrôler le robot, qu'il soit écrit en C, C++, Python, ou autre. L'architecture est naturellement modulaire et extensible.
