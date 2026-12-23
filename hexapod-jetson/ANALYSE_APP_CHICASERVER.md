# Analyse complète de l'application chicaserver-base.apk

> **⚠️ Statut de ce document (MAJ 2026-04)** :
> - Ce doc a été généré par une analyse initiale d'APK et contient des **inférences** qui
>   n'ont pas toutes été vérifiées.
> - Les sections sur l'IK, les gaits, le walk engine, les modes et le block ont été
>   **re-vérifiées directement** dans le décompilé jadx (`jadx_folder.zip`) et dans
>   `chica_gait_reconstructed.zip`. Les infos vérifiées sont maintenant dans **CLAUDE.md**
>   avec références de ligne précises — c'est la source faisant foi pour l'implémentation.
> - Les passages de ce document qui **divergent** des sources vérifiées sont signalés
>   en tête de section (`⚠️ RECTIFIÉ`) quand utile, sinon ils restent comme référence
>   historique / brainstorming.

## Informations générales

**Package :** `com.makeyourpet.chicaserver`
**Projet :** MakeYourPet - Chica Hexapod Robot
**Classes principales :** `FullscreenActivity`, `InfoSurfaceView`
**Code obfusqué :** Oui (R8/ProGuard) - les noms de classes internes sont remplacés par des lettres
**Chemin Pi référencé dans l'app :** `/home/pi/code/chica.sh restart`
**API Android minimale :** 23 (Android 6.0)


---

## 1. Communication série USB (vers Servo2040)

### Bibliothèque USB Serial
L'app utilise `com.hoho.android.usbserial` avec support de multiples chipsets :

- **CdcAcmSerialDriver** (CDC ACM standard)
- **Ch34xSerialDriver** (CH340/CH341)
- **Cp21xxSerialDriver** (Silicon Labs CP210x)
- **FtdiSerialDriver** (FTDI)
- **ProlificSerialDriver** (Prolific PL2303)

### Paramètres série
- Baud rate configurable (constante `DEFAULT_BAUD_RATE`)
- Timeouts configurables : `USB_READ_TIMEOUT_MILLIS`, `USB_WRITE_TIMEOUT_MILLIS`
- Support DTR/RTS : `MODEM_CONTROL_DTR_ENABLE/DISABLE`, `MODEM_CONTROL_RTS_ENABLE/DISABLE`
- Contrôle BREAK : `SEND_BREAK`, `SEND_BREAK_REQUEST`
- Lecture modem status : CTS, DSR, CD, RI

### Vendor IDs supportés
Arduino, FTDI, Silicon Labs, Prolific, Qinheng (CH340), STMicro, Atmel, ARM, Raspberry Pi, Leaflabs, Van Ooijen Tech (Teensy)

### Port secondaire
Deux méthodes de lecture/écriture : `secondaryPortRead`, `secondaryPortWrite` - suggérant un support double port.

---

## 2. Protocole de commandes (app vers Servo2040)

### Commandes de déplacement (walk)
Les commandes sont envoyées sous forme de chaînes de texte via le port série :

| Commande | Description |
|----------|-------------|
| `walk1:<params>` | Marche pattern 1 (tripod gait probable) |
| `walk15:<params>` | Marche pattern 1.5 (transition) |
| `walk2:<params>` | Marche pattern 2 (wave gait probable) |
| `walk25:<params>` | Marche pattern 2.5 (transition) |
| `walk3:<params>` | Marche pattern 3 (ripple gait probable) |
| `walkwave:<params>` | Marche en mode wave |
| `walkclear` | Arrêt/reset de la marche |
| `walk` | Commande walk de base |

### Commandes de positionnement

| Commande | Description |
|----------|-------------|
| `setxy:<params>` | Définir la position X/Y du corps |
| `setvw:<params>` | Définir la vitesse et direction (V=velocity, W=angular) |
| `setxyvw:<params>` | Combiné : position X/Y + vitesse/direction |
| `setrotate:<params>` | Rotation du corps sur place |
| `setdive:<params>` | Inclinaison/plongée du corps (pitch/roll) |
| `setzu:<params>` | Définir la hauteur Z (up) du corps |
| `setclear` | Reset de toutes les positions |

### Commandes de calibration

| Commande | Description |
|----------|-------------|
| `calibrate` | Lancer la procédure de calibration |
| `calibpos` | Position de calibration |

### Commande système

| Commande | Description |
|----------|-------------|
| `c:<params>` | Commande courte (probablement commande config) |

### Format d'envoi
Les commandes sont envoyées en texte avec `Failed send cmd [` comme message d'erreur, indiquant un format `[commande]` possible avec crochets.

---

## 3. Protocole d'affichage / Status (Servo2040 vers app)

L'app reçoit et affiche des informations du contrôleur via `InfoSurfaceView` :

| Champ | Description |
|-------|-------------|
| `\|IP=` | Adresse IP du robot |
| `\|V=` | Tension batterie (Voltage) |
| `\|I=` | Courant consommé (Intensity/Ampères) |
| `\|LEGS=` | État des pattes |
| `\|FLAGS=` | Drapeaux d'état |

---

## 4. Configuration du robot (fichiers config)

Deux fichiers de configuration sont embarqués dans l'app :

### config-2040.txt (Servo2040 - votre contrôleur)
### config-pololu.txt (Pololu - contrôleur alternatif)

### 4.1 Mapping servomoteurs (18 servos pour 6 pattes x 3 joints)

**Convention de nommage :** `[Côté][Patte][Joint]` où L=Left, R=Right, 1-3=pattes, 1-3=joints (Coxa, Femur, Tibia)

| Servo | Pin Servo2040 | Pulse -45° (µs) | Pulse +45° (µs) | Patte/Joint |
|-------|---------------|------------------|------------------|-------------|
| L11 | P15 | 2000 | 1000 | Gauche 1 - Coxa |
| L12 | P16 | 2000 | 1000 | Gauche 1 - Femur |
| L13 | P17 | 2000 | 1000 | Gauche 1 - Tibia |
| L21 | P09 | 2000 | 1000 | Gauche 2 - Coxa |
| L22 | P10 | 2000 | 1000 | Gauche 2 - Femur |
| L23 | P11 | 2000 | 1000 | Gauche 2 - Tibia |
| L31 | P03 | 2000 | 1000 | Gauche 3 - Coxa |
| L32 | P04 | 2000 | 1000 | Gauche 3 - Femur |
| L33 | P05 | 2000 | 1000 | Gauche 3 - Tibia |
| R11 | P12 | 2000 | 1000 | Droite 1 - Coxa |
| R12 | P13 | 2000 | 1000 | Droite 1 - Femur |
| R13 | P14 | 2000 | 1000 | Droite 1 - Tibia |
| R21 | P06 | 2000 | 1000 | Droite 2 - Coxa |
| R22 | P07 | 2000 | 1000 | Droite 2 - Femur |
| R23 | P08 | 2000 | 1000 | Droite 2 - Tibia |
| R31 | P00 | 2000 | 1000 | Droite 3 - Coxa |
| R32 | P01 | 2000 | 1000 | Droite 3 - Femur |
| R33 | P02 | 2000 | 1000 | Droite 3 - Tibia |

**Calibration servo :** Les valeurs -45°/+45° en microsecondes définissent la plage PWM. Les valeurs par défaut (2000/1000) couvrent une plage standard de 1000µs.

### 4.2 Capteurs tactiles (6 capteurs - un par patte)

| Capteur | Pin (2040) | Pin (Pololu) | Active High |
|---------|------------|--------------|-------------|
| TS_L1 | P23 | S5 | Oui |
| TS_L2 | P21 | S3 | Oui |
| TS_L3 | P19 | S1 | Oui |
| TS_R1 | P22 | S4 | Oui |
| TS_R2 | P20 | S2 | Oui |
| TS_R3 | P18 | S0 | Oui |

### 4.3 Capteurs de tension et courant

| Capteur | Pin | V pour 0 | V pour 1 | Description |
|---------|-----|----------|----------|-------------|
| CUR | P24 | 0 | 0 | Courant (A) |
| VOL | P25 | 0 | 0 | Tension (V) |

### 4.4 Seuils d'alerte batterie

| Type | Durée activation (s) | Niveau warning | Niveau arrêt | Beeps |
|------|---------------------|----------------|--------------|-------|
| Courant (A) | 2 | 8 | 10 | 3 |
| Tension (V) | 2 | 6.4 | 6.0 | 3 |

### 4.5 Relais d'alimentation servos

- Pin : P26 (2040) / S11 (Pololu)
- Active High
- Contrôle l'alimentation principale des servos

---

## 5. Géométrie et cinématique du robot

### 5.1 Dimensions des segments de patte (mm)

| Segment | Longueur | Description |
|---------|----------|-------------|
| COXA_LEN | 43 mm | Segment hanche (horizontal) |
| FEMUR_LEN | 80 mm | Segment cuisse |
| TIBIA_LEN | 134 mm | Segment jambe/pied |

### 5.2 Distances entre axes de rotation coxa (mm)

| Mesure | Distance | Description |
|--------|----------|-------------|
| L1_TO_R1 | 126 mm | Entre pattes avant gauche/droite |
| L1_TO_L3 | 167 mm | Entre patte avant et arrière (même côté) |
| L2_TO_R2 | 163 mm | Entre pattes milieu gauche/droite |

### 5.3 Hauteurs

| Paramètre | Valeur | Description |
|-----------|--------|-------------|
| LEG_CONNECTION_Z | -10 mm | Hauteur de connexion pattes au châssis |
| LEG_SITTING_Z | -40 mm | Z des pattes au repos sur surface plane |

### 5.4 Angles d'attache servo (offset mécanique)

| Joint | Angle offset | Description |
|-------|-------------|-------------|
| COXA_ATTACH_ANGLE | -8° | Décalage entre servo centré et axe coxa |
| FEMUR_ATTACH_ANGLE | 35° | Décalage entre servo centré et axe femur |
| TIBIA_ATTACH_ANGLE | 68° | Décalage entre servo centré et axe tibia |

### 5.5 Fonctions mathématiques utilisées (cinématique inverse)
L'app utilise : `acos`, `asin`, `atan`, `atan2`, `cos`, `sin`, `toDegrees`, `toRadians`

Cela confirme une **cinématique inverse 3-DOF classique** pour chaque patte.

---

## 6. Modes de déplacement

> ⚠️ **RECTIFIÉ** — La table des paramètres est correcte MAIS la colonne "Correction
> capteurs" est **parsée puis jetée** dans `jadx/a2/n.java:213` (`scanner.nextDouble();`
> sans assignation). Les champs `z0.g.f7090f/g` stockent donc `speed_factor` et
> `anim_factor`, pas `sensor_corr`. Voir CLAUDE.md section "Modes de déplacement"
> pour la version vérifiée.
>
> **Block** : n'a PAS de paramètres supplémentaires `Integer.parseInt` — c'est un
> handler dédié `z0.o.c(boolean)` qui fait une séquence 2-phases (pré-pose étendue +
> curl joints à 0°/90°/90°). Voir CLAUDE.md section "Mode block".

### Format config : `[Mode] [Rayon] [Angle coin] [Élongation] [Levée corps] [Levée pas] [Correction capteurs] [Facteur vitesse] [Facteur animation]`

| Mode | Rayon | Angle coin | Élong. | Levée corps | Levée pas | Corr. capteurs | Fact. vitesse | Fact. anim |
|------|-------|-----------|--------|-------------|-----------|-----------------|---------------|------------|
| **STANDARD** | 220 | 55° | 1.15 | 40 | 40 | 10 | 1.0 | 1.0 |
| **RACE** | 210 | 55° | 1.20 | 35 | 30 | 0 | 2.0 | 0.0 |
| **OFFROAD** | 230 | 55° | 1.15 | 60 | 99 | 120 | 0.6 | 1.0 |
| **CUSTOM** | 220 | 55° | 1.15 | 40 | 40 | 10 | 1.0 | 1.0 |
| **QUADRUPED** | 220 | 60° | 1.00 | 45 | 35 | 0 | 0.8 | 1.0 |
| **BLOCK** | 185 | 30° | 1.07 | -40 | 80 | 0 | 1.0 | 1.0 |

### Signification des paramètres :
- **Rayon (Leg radius)** : Distance du centre du corps au point d'appui de la patte
- **Angle coin (Corner leg angle)** : Angle des pattes avant/arrière par rapport à l'axe du corps
- **Élongation** : Facteur d'étirement de la foulée
- **Levée corps (Body Lift)** : Hauteur du corps au-dessus du sol (négatif = corps très bas pour BLOCK)
- **Levée pas (Step lift)** : Hauteur à laquelle la patte se lève pendant la marche
- **Correction capteurs verticaux** : Ajustement lié aux capteurs tactiles
- **Facteur vitesse** : Multiplicateur de la vitesse de déplacement
- **Facteur animation** : Contrôle la fluidité de l'animation (0.0 = pas d'animation intermédiaire)

### Patterns de marche (gaits)
- **walk1** : Gait tripode (3 pattes en l'air, 3 au sol) - le plus rapide
- **walk2** : Gait wave (une patte à la fois) - le plus stable
- **walk3** : Gait ripple (intermédiaire)
- **walk15** / **walk25** : Transitions entre patterns
- **walkwave** : Mode wave spécifique
- Message d'erreur : "Unsupported gait pattern." pour les patterns non reconnus

---

## 7. Interface utilisateur (boutons et contrôles)

### Boutons identifiés dans le layout `activity_fullscreen.xml` :

| Bouton | Fonction probable |
|--------|------------------|
| **Camera** | Active/désactive la caméra et le suivi visuel |
| **Config** | Ouvre les paramètres de configuration |
| **Block** | Active le mode BLOCK (corps très bas, pattes hautes) |
| **Policy** | Probablement politique de contrôle/comportement |
| **Torque** | Active/désactive le couple des servos (relais) |
| **Exit** | Quitte l'application |

### Éléments d'interface :
- **InfoSurfaceView** : Surface d'affichage custom pour les informations en temps réel (IP, tension, courant, état pattes, flags)
- **FrameLayout** : Conteneur principal (probablement pour la preview caméra)
- **EditText** : Champ de saisie (probablement pour l'IP ou les commandes)
- **keepScreenOn** : L'écran reste allumé en permanence

### Contrôle probable :
Les commandes `setxy`, `setvw`, `setxyvw` suggèrent un **contrôle type joystick** :
- X/Y pour la direction de déplacement
- V/W pour la vitesse linéaire et angulaire

---

## 8. Vision par ordinateur et IA — À INTÉGRER PLUS TARD

> **Note :** Cette section est volontairement laissée comme placeholder. L'intégration de la vision et de l'IA se fera **après** que les contrôles de base du robot (déplacement, gaits, commandes servo, cinématique inverse) fonctionnent sur la Raspberry Pi 5.

### Matériel prévu

Le module **Raspberry Pi AI HAT+ 2** est disponible et sera utilisé pour gérer toute la partie caméra et intelligence artificielle via des **pipelines** dédiées.

### Fonctionnalités futures envisagées

L'IA pilotera le robot de manière autonome selon différents comportements :

- **Suivre** — Le robot suit une personne ou un objet détecté par la caméra
- **Patrouiller** — Le robot se déplace de façon autonome en surveillant son environnement
- **Se recharger** — Le robot détecte sa station de recharge et s'y rend automatiquement
- **Autres comportements** — Évitement d'obstacles, interaction avec les personnes, etc.

### Architecture à prévoir

Lors du développement du code C/C++ sur la RPi5, on veillera à **laisser l'architecture ouverte** pour intégrer facilement cette couche IA par la suite. Concrètement :

- Un module séparé recevra les données caméra via les pipelines du AI HAT+ 2
- Ce module enverra des commandes de haut niveau (direction, cible, action) au contrôleur de mouvement
- Le contrôleur de mouvement existant (walk engine, IK, gaits) exécutera ces commandes comme s'il recevait des ordres d'un joystick ou d'une commande réseau

### Extensibilité matérielle — Capteurs additionnels

Le code C/C++ devra également rester **ouvert à l'ajout de capteurs supplémentaires**, notamment :

- **Capteur de distance** (ultrason, LiDAR, ToF) — pour la détection d'obstacles et la navigation autonome
- **IMU (accéléromètre / gyroscope / gravité)** — pour connaître l'orientation et l'inclinaison du corps de l'hexapod en temps réel, et **ajuster dynamiquement la position des pieds** en conséquence (compensation de terrain, stabilisation sur surface inclinée, détection de chute)
- **Autres capteurs futurs** — magnétomètre (boussole), capteur de pression, encodeurs, etc.

L'architecture devra prévoir une interface générique d'entrée capteurs qui alimente le walk engine et le module IK, afin que les données de ces capteurs influencent directement le calcul de la cinématique inverse et les corrections de posture du robot.

---

## 9. Connexion réseau

### WiFi/Réseau
- L'app utilise `WifiManager` et `WifiInfo`
- Support Bluetooth (string "BLUETOOTH")
- Support WiFi P2P
- Champ `|IP=` dans le protocole status → le robot a une adresse IP
- Utilisation de `Socket` et `ServerSocket` → communication TCP probable en complément de l'USB

---

## 10. Fichier de configuration personnalisé

Le fichier `chica.config` est référencé et semble être un fichier de configuration sauvegardé sur le Pi à `/home/pi/code/` qui peut être modifié par l'app.

---

## 11. Checklist complète pour la reproduction en C/C++ sur Raspberry Pi 5

### A. Communication série avec Servo2040
- [ ] Ouvrir le port série USB vers le Servo2040
- [ ] Configurer le baud rate (identifier la valeur exacte depuis le firmware)
- [ ] Implémenter l'envoi de commandes texte
- [ ] Implémenter la réception et le parsing du status (|IP=, |V=, |I=, |LEGS=, |FLAGS=)

### B. Parsing du fichier de configuration
- [ ] Parser `config-2040.txt` : mapping servos/pins, calibration PWM
- [ ] Parser les dimensions du robot (COXA_LEN, FEMUR_LEN, TIBIA_LEN)
- [ ] Parser les distances inter-pattes (L1_TO_R1, L1_TO_L3, L2_TO_R2)
- [ ] Parser les angles d'attache (COXA/FEMUR/TIBIA_ATTACH_ANGLE)
- [ ] Parser les hauteurs (LEG_CONNECTION_Z, LEG_SITTING_Z)
- [ ] Parser les modes de déplacement (STANDARD, RACE, OFFROAD, etc.)
- [ ] Parser les capteurs tactiles
- [ ] Parser les capteurs V/I et seuils d'alerte
- [ ] Parser la config relais

### C. Cinématique inverse (IK) 3-DOF par patte
- [ ] Implémenter la cinématique inverse pour calculer les angles coxa/femur/tibia
- [ ] Prendre en compte les angles d'attache (offsets mécaniques)
- [ ] Prendre en compte le rayon de placement des pattes
- [ ] Prendre en compte l'angle des pattes de coin
- [ ] Convertir les angles en commandes servo (degrés → microsecondes PWM)

### D. Patterns de marche (gaits)
- [ ] Implémenter le gait tripode (walk1) : 3+3 pattes alternées
- [ ] Implémenter le gait wave (walk2/walkwave) : 1 patte à la fois
- [ ] Implémenter le gait ripple (walk3) : intermédiaire
- [ ] Implémenter les transitions (walk15, walk25)
- [ ] Implémenter la gestion de la phase swing (patte en l'air) et stance (patte au sol)
- [ ] Implémenter le cycle de levée (step lift) selon le mode
- [ ] Implémenter le facteur de vitesse et d'animation

### E. Commandes de mouvement
- [ ] Implémenter `setxy` : translation du corps en X/Y
- [ ] Implémenter `setvw` : vitesse linéaire + rotation
- [ ] Implémenter `setxyvw` : combiné position + vitesse
- [ ] Implémenter `setrotate` : rotation sur place
- [ ] Implémenter `setdive` : inclinaison (pitch/roll)
- [ ] Implémenter `setzu` : réglage hauteur du corps
- [ ] Implémenter `setclear` : reset des positions
- [ ] Implémenter `walkclear` : arrêt de la marche

### F. Modes de fonctionnement
- [ ] Implémenter le mode STANDARD (par défaut)
- [ ] Implémenter le mode RACE (rapide, sans animation)
- [ ] Implémenter le mode OFFROAD (lent, haute levée, capteurs tactiles)
- [ ] Implémenter le mode CUSTOM (personnalisable)
- [ ] Implémenter le mode QUADRUPED (4 pattes actives)
- [ ] Implémenter le mode BLOCK (corps très bas)

### G. Calibration
- [ ] Implémenter la commande `calibrate`
- [ ] Implémenter la position de calibration `calibpos`
- [ ] Permettre l'ajustement des valeurs PWM min/max par servo

### H. Capteurs et sécurité
- [ ] Lire les capteurs tactiles (6 pattes)
- [ ] Lire la tension batterie
- [ ] Lire le courant consommé
- [ ] Implémenter les alertes (warning/shutdown) avec temporisation
- [ ] Contrôler le relais d'alimentation servos

### I. Vision par ordinateur (optionnel - phase 2)
- [ ] Intégrer la caméra Raspberry Pi
- [ ] Détection de visage (OpenCV ou TFLite)
- [ ] Suivi de visage → commande de rotation
- [ ] Détection d'expressions (sourire, yeux fermés)
- [ ] Détection d'objets pour suivi/évitement

### J. Interface de contrôle (remplacement de l'app Android)
- [ ] Interface en ligne de commande (CLI) ou
- [ ] Serveur web avec contrôle joystick ou
- [ ] Contrôle via manette USB/Bluetooth
- [ ] Affichage du status en temps réel (IP, V, I, état pattes)
- [ ] Commande de changement de mode
- [ ] Commande d'arrêt d'urgence

### K. Système
- [ ] Script de démarrage automatique (équivalent de `chica.sh`)
- [ ] Gestion du fichier de configuration `chica.config`
- [ ] Gestion des logs et erreurs
- [ ] Watchdog pour la stabilité

---

## 12. ARCHITECTURE LOGICIELLE RECONSTITUÉE (analyse bytecode)

### 12.1 La cinématique inverse EST dans l'app (CONFIRMÉ)

L'analyse du bytecode confirme que la **cinématique inverse est calculée côté application**, pas dans le firmware du Servo2040. Les preuves :

**Classe `Lz0/j;` = Module de cinématique inverse (IK)**
- `Lz0/j;.e(Lz0/n;, Lp3/a;, [Z, [[D) -> Z` : Fonction IK principale. Utilise `Math.sqrt`, `Math.acos` (4 appels), `Math.abs`. Calcule les angles coxa/femur/tibia à partir d'une position cible dans l'espace 3D.
- `Lz0/j;.a([[D, Lp3/a;, Lz0/n;)` : Applique la transformation IK. Utilise `Math.sqrt`, puis appelle les setters de position sur les 6 pattes via `Lp3/a;.O/P/Q/R/S/T` (getters X/Y/Z pour les 2 vecteurs de la patte).
- `Lz0/j;.d(D)` : Initialisation du solver IK avec les longueurs de segments. Utilise `Math.min` (4 appels) et accède aux positions de base via `Lp3/a;.H/I/J/O/P/Q/R/S/T`.
- `Lz0/j;.b(Lz0/n;, Lp3/a;) -> Lp3/a;` : Calcul intermédiaire IK - rotation des joints.

**Le Servo2040 reçoit des angles en degrés, PAS des positions 3D.**

### 12.2 Classes principales et leur rôle

| Classe obfusquée | Rôle réel | Champs clés |
|---|---|---|
| `Lz0/m;` | **Vec3D** - Vecteur 3D (x,y,z) | `D a, D b, D c` (doubles x,y,z) |
| `Lz0/n;` | **RobotPose** - Position du corps + 6 pattes | `Lp3/a; a` (body), `[Lz0/m; b` (6 leg endpoints) |
| `Lz0/a;` | **WalkEngine** - Moteur de marche | `Lz0/n; a` (pose courante), `[[D b` (séquence), `[Z d` (legs on ground), `[I e,f` (gait pattern) |
| `Lz0/g;` | **ModeConfig** - Config d'un mode | `D a-g` (7 doubles = les 7 params du mode: rayon, angle, élong., body lift, step lift, corr., speed, anim) |
| `Lz0/h;` | **RobotConfig** - Config globale (statique) | `D a-l` (dimensions), `[Lz0/m; i` (positions de base des 6 pattes), `[Lz0/g; n` (6 modes), `[[[I m` (gait patterns) |
| `Lz0/j;` | **IKSolver** - Cinématique inverse | Champs statiques: `Lp3/a; a,d,e` (poses de référence), `[Lz0/m; g` (offsets), `D h,i,j` (angles/longueurs) |
| `Lz0/k;` | **StatusDisplay** - Affichage état | `D a,b,c` (V/I/BPS), `[D d` (leg data), `String e` (IP) |
| `Lz0/o;` | **CommandExecutor** - Exécuteur de commandes | `Z a-j` (flags d'état), `Lz0/i; o` (serial), `Lz0/a; p` (walk engine), `Lp3/a; r` (camera leg) |
| `Lz0/f;` | **RobotController** - Contrôleur principal | `Lz0/m; f,g` (positions), `Lp3/a; h,m` (legs), `Lz0/i; j` (serial), `Lz0/o; n` (executor) |
| `Lz0/i;` | **SerialInterface** - Interface USB série | Méthodes abstraites: `c([I,[[D)`, `f([I,[D)`, `j([I)`, `l([I)`, `m([I,[[D)` |
| `Lz0/e;` | **WalkThread** - Thread de marche | `I a` (walk mode), hérite de Thread |
| `Lz0/b;` | **SerialSendRunnable** - Envoi série | `Lz0/f; a`, `D b` (valeur à envoyer) |
| `Lp3/a;` | **LegGroup** / classe multi-usage | Contient les données de 6 pattes, getters O-T pour xyz |
| `Lw/f;` | **ServoConfig** - Config d'un servo | `I a` (pin/channel), `Z b` (inverted) |
| `La2/r5;` | **GaitPattern** - Définition des patterns de marche | Méthodes a(I)->[[D et b(I)->D pour les séquences |
| `Ld/n0;` | **CommandDispatcher** - Routeur de commandes (Runnable) | Parse les commandes texte et appelle le bon handler |

### 12.3 Vec3D (`Lz0/m;`) - Vecteur 3D

```
Champs: D a (x), D b (y), D c (z)

Méthodes:
  a(D,D,D)     → set(x,y,z)
  b(Lz0/m;)    → copyFrom(other) puis normalize
  d(Lz0/m;)->D → distance(other)
  e()->D        → magnitude = sqrt(x²+y²+z²)
  g(D,D,D)      → rotate3D(rx,ry,rz) - rotation Euler avec sin/cos sur 3 axes
  h(D)          → scale(factor) - multiplie les 3 composantes
  i(D,D,D)      → setDirect(x,y,z) - assignation directe
  j(Lz0/m;)     → copy(source)
  f(Lz0/m;,Lz0/m;,D,Lz0/m;) → interpolate(a,b,t,result) - interpolation linéaire
  c()->[Lz0/m;  → createArray() - crée un tableau de 6 Vec3D
  toString()    → "[%.3e, %.3e, %.3e]"
```

### 12.4 RobotPose (`Lz0/n;`) - Pose du robot

```
Champs:
  Lp3/a; a  → body pose (position + orientation du corps)
  [Lz0/m; b → endpoints[6] - positions des 6 pieds dans l'espace

Méthodes:
  a([I, [Lz0/m;) → setLegPositions(legIndices, positions) - positionne les pattes
                    puis appelle g() (rotation) et applique offsets R/S pour chaque patte
  b(I, Lz0/m;)   → setLegPosition(index, position) - positionne une seule patte
  c(Lz0/n;)      → copyFrom(other)
  toString()      → "[body=...]\r\n[L1=..., R1=...]\r\n[L2=..., R2=...]\r\n[L3=..., R3=...]\r\n"
  equals()        → compare les poses, affiche "Total error square="
```

### 12.5 WalkEngine (`Lz0/a;`) - Moteur de marche

```
Champs statiques:
  [I h     → gait pattern par défaut (séquence des pattes)
  [String i → ["L1","L2","L3","R1","R2","R3"] - noms des pattes
  [I j, k  → indices de pattes pour différents gaits

Champs instance:
  Lz0/n; a  → currentPose - pose courante
  [[D b     → gaitSequence - matrice de séquence de marche (timing/phases)
  Lp3/a; c  → bodyConfig
  [Z d      → legsOnGround[6] - quelles pattes touchent le sol
  [I e      → activeLegPattern - pattern de pattes actif
  [I f      → legOrder - ordre de mouvement des pattes
  Lz0/i; g  → serialInterface

Méthodes:
  a([I)     → setGaitPattern(pattern) - change le pattern de marche puis recalcule (appelle j;.a + g)
  b()->[I   → getActiveLegPattern()
  c()->[Z   → getLegsOnGround()
  d()->Lp3/a; → getBodyConfig()
  e(Lz0/n;) → setTargetPose(pose) - définit la pose cible
  f(Lz0/n;) → applyPose(pose) - applique et envoie aux servos via IK (j;.e) puis serial (i;.c, i;.l)
  g()       → recalculate() - recalcule la cinématique
```

### 12.6 Flux de commandes (Ld/n0;.run) - LE COEUR

Le `CommandDispatcher` reçoit une commande texte du réseau TCP et la route :

```
COMMANDES COMPLÈTES IDENTIFIÉES (avec paramètres) :

=== Mouvement ===
"walk"           → commande walk de base
"walk1:X,Y"      → tripod gait, parse 2 doubles (direction X,Y)
"walk15:X,Y"     → gait 1.5 transition
"walk2:X,Y"      → wave gait
"walk25:X,Y"     → gait 2.5 transition
"walk3:X,Y"      → ripple gait
"walkwave:X,Y"   → wave explicit
"walkclear"      → arrêt marche

Les paramètres X,Y sont parsés avec:
  String.indexOf(':') → String.substring → String.split(',')
  → Double.parseDouble(parts[0]), Double.parseDouble(parts[1])

=== Positionnement corps ===
"setxy:X,Y"      → translation X/Y du corps
"setvw:V,W"      → vitesse linéaire + rotation (Double.parseDouble x2)
"setxyvw:..."    → combiné XY + VW (4 params?)
"setrotate:..."  → rotation sur place
"setdive:..."    → inclinaison pitch/roll
"setzu:..."      → hauteur Z du corps
"setclear"       → reset positions

=== Modes ===
"standard"       → mode STANDARD → appelle o.i([I, I)
"race"           → mode RACE → appelle o.i([I, I)
"offroad"        → mode OFFROAD → appelle o.i([I, I)
"custom"         → mode CUSTOM → appelle o.i([I, I)
"quad"           → mode QUADRUPED → appelle o.i([I, I)
"block"          → mode BLOCK (spécial - parsing Integer.parseInt x2 en plus)

=== Actions spéciales ===
"torque"         → toggle torque servos (allume/éteint relais)
"calibpos"       → position de calibration
"calibrate"      → lancement calibration
"sit"            → position assise
"clear"          → reset complet
"home"           → retour position initiale
"bounce"         → animation rebond
"jump"           → saut
"beep"           → bip sonore
"level"          → mise à niveau du corps
"autosit"        → assise automatique
"crab"           → mode crabe (déplacement latéral)
"keep"           → maintien de position
"reboot"         → redémarrage
"restart"        → exec("/home/pi/code/chica.sh restart")

=== Vision ===
"delta=..."      → correction basée sur la vision (face tracking)
```

### 12.7 Cinématique inverse détaillée (`Lz0/j;.e`)

La fonction IK principale suit l'algorithme standard 3-DOF hexapod :

```
Entrée: position cible (x,y,z) dans le repère de la patte
Sortie: 3 angles (coxa, femur, tibia) en degrés

1. Calcul angle COXA:
   coxa_angle = atan2(y, x)

2. Projection dans le plan de la patte:
   distance_horizontale = sqrt(x² + y²) - COXA_LEN
   delta_z = z - LEG_CONNECTION_Z

3. Calcul angle TIBIA (loi des cosinus):
   L = sqrt(distance_horizontale² + delta_z²)
   cos_tibia = (FEMUR_LEN² + TIBIA_LEN² - L²) / (2 * FEMUR_LEN * TIBIA_LEN)
   tibia_angle = acos(cos_tibia)

4. Calcul angle FEMUR:
   cos_alpha = (FEMUR_LEN² + L² - TIBIA_LEN²) / (2 * FEMUR_LEN * L)
   alpha = acos(cos_alpha)
   beta = atan2(delta_z, distance_horizontale)
   femur_angle = alpha + beta

5. Application des offsets mécaniques:
   coxa_final  = coxa_angle  + COXA_ATTACH_ANGLE  (-8°)
   femur_final = femur_angle + FEMUR_ATTACH_ANGLE  (35°)
   tibia_final = tibia_angle + TIBIA_ATTACH_ANGLE  (68°)

6. Conversion en microsecondes PWM:
   Pour chaque servo: us = map(angle, -45°, +45°, pulse_min, pulse_max)
```

La méthode `Lz0/j;.e` fait 4 appels `acos` correspondant aux étapes 3-4 (plus un check de validité), et `abs` pour vérifier que la position est atteignable.

### 12.8 Patterns de marche (Gaits)

Les patterns sont définis dans `La2/r5;` comme des matrices de phases :

```
Chaque pattern définit pour chaque patte:
- La phase dans le cycle (0.0 à 1.0)
- Le ratio swing/stance (temps en l'air vs au sol)

Pattern tripod (walk1):
  Groupe A = [L1, R2, L3] phase 0.0
  Groupe B = [R1, L2, R3] phase 0.5
  → 3 pattes au sol en permanence, rapide mais moins stable

Pattern wave (walk2/walkwave):
  Chaque patte a sa propre phase (0, 1/6, 2/6, 3/6, 4/6, 5/6)
  → 5 pattes au sol en permanence, très stable mais lent

Pattern ripple (walk3):
  Pattes en groupes de 2 avec overlap
  → 4 pattes au sol minimum, compromis vitesse/stabilité
```

L'erreur "Unsupported gait pattern." est dans `La2/r5;.a(I)` et `La2/r5;.b(I)` qui sont des switch/case sur le numéro de pattern.

### 12.9 Cycle de marche complet

```
1. Réception commande "walk1:X,Y" via TCP
2. Parse X,Y (direction + vitesse)
3. Sélection du gait pattern (walk1 = tripod)
4. Pour chaque cycle:
   a. Calculer la position cible de chaque patte selon:
      - La phase courante dans le cycle
      - Le rayon du mode actif
      - L'élongation
      - La direction X,Y
   b. Pour les pattes en phase "swing" (en l'air):
      - Lever la patte de "step lift" mm
      - Déplacer vers la position cible
      - Reposer la patte
   c. Pour les pattes en phase "stance" (au sol):
      - Pousser le corps dans la direction opposée
   d. Appliquer la cinématique inverse sur les 6 pattes
   e. Envoyer les 18 angles servo via USB série
   f. Attendre le prochain tick (selon "speed factor")
```

### 12.10 Rotation du corps (`Lp3/a;.s`)

La méthode `s(Lp3/a;, D, I)` (310 instructions) fait **16 appels sin/cos** → c'est la rotation 3D complète du corps :

```
Pour chaque patte (6 pattes):
  - Calcul de la position relative au centre du corps
  - Application de la matrice de rotation 3D (roll, pitch, yaw)
  - cos(rx)*cos(ry), cos(rx)*sin(ry)*sin(rz) - sin(rx)*cos(rz), ...
  - Recalcul de la position absolue
  - Clamp avec min/max pour limites mécaniques
```

### 12.11 Communication réseau (TCP Server)

L'app fonctionne en **mode serveur TCP** (`Lz0/f;.a()`) :
```
1. Ouvre un ServerSocket (écoute sur un port)
2. Accepte une connexion (Socket.accept())
3. Timeout configuré (setSoTimeout)
4. Envoie "ack" comme handshake
5. Lit les commandes ligne par ligne (BufferedReader.readLine)
6. Pour chaque commande: crée un Runnable Ld/n0 et l'exécute
7. Peut envoyer "ready:" ou "busy:" pour le flow control
8. "bye" pour fermer la connexion
```

Le téléphone envoie des commandes texte via TCP → le Pi les reçoit et les exécute.

## 13. FORMULES MATHÉMATIQUES COMPLÈTES (extraites du bytecode)

### 13.1 Cinématique inverse 3-DOF — Algorithme complet (`Lz0/j;.e`, 396 insns)

Cette fonction prend une position cible (x, y, z) dans le repère local de la patte et retourne les 3 angles servo (coxa, femur, tibia).

**Constantes utilisées (extraites de `Lz0/h;.<clinit>`):**
```
COXA_LEN    = Lz0/h;.a  (43 mm depuis config-2040.txt)
FEMUR_LEN   = Lz0/h;.b  (80 mm)
TIBIA_LEN   = Lz0/h;.c  (134 mm)
COXA_ATTACH = Lz0/h;.k  = 35.0°  (offset femur)
TIBIA_ATTACH= Lz0/h;.l  = 68.0°  (offset tibia)
```

**Algorithme reconstitué depuis le bytecode (pseudo-code C) :**

```c
// Étape 1: Distance horizontale projetée
//   [insns 121-127] : v15 = x*x, v17 = y*y, v17 = v17+v15, sqrt(v17)
double dist_xy = sqrt(x * x + y * y);

// Étape 2: Angle coxa (rotation horizontale de la hanche)
//   [insns 133-164] : utilise x, y, basePos, et acos
//   Projection sur le plan horizontal avec correction par position de base
Vec3D basePos = Lz0/h;.i[legIndex];  // position de base de la patte
double base_dist = sqrt(basePos.x * basePos.x + basePos.y * basePos.y);

// Calcul angle via produit scalaire / acos
//   [insns 155-164] : v22 = (x*base_dist + y*basePos.y) / (dist_xy * base_dist)
double cos_coxa = (x * base_dist + y * basePos.y) / (dist_xy * base_dist);
double coxa_angle = acos(cos_coxa);  // [insn 164]

// Correction de signe selon le quadrant
//   [insns 174-178] : si y < 0, coxa = -coxa
if (y < 0.0) coxa_angle = -coxa_angle;

// Conversion en degrés
//   [insns 181-192] : coxa_deg = coxa_angle * 180.0 / PI
double coxa_deg = coxa_angle * 180.0 / 3.141592653589793;

// Direction (gauche/droite) : facteur ±1
//   [insns 195-209] : multiply by direction factor
coxa_deg *= direction;  // +1 ou -1 selon le côté

// Étape 3: Projection dans le plan vertical de la patte
//   [insns 211-224]
double reach = dist_xy - COXA_LEN;  // distance horizontale moins longueur coxa
double dz = target.z;               // hauteur cible
double L = sqrt(reach * reach + dz * dz);  // [insn 224] distance dans le plan de la patte

// Étape 4: Angle du femur (loi des cosinus)
//   [insns 228-250]
//   cos_alpha = (FEMUR² + L² - TIBIA²) / (2 * FEMUR * L)
double FEMUR_SQ = FEMUR_LEN * FEMUR_LEN;    // [insn 232]
double L_SQ = L * L;                          // [insn 234]
double TIBIA_SQ = TIBIA_LEN * TIBIA_LEN;    // [insn 238]
double cos_femur = (FEMUR_SQ + L_SQ - TIBIA_SQ) / (2.0 * FEMUR_LEN * L);  // [insns 236-248]
double femur_raw = acos(cos_femur);           // [insn 250]
double femur_deg = femur_raw * 180.0 / PI;   // [insn 256]

// Vérification abs() pour position atteignable
//   [insns 259-263]
double check = abs(femur_deg);

// Étape 5: Angle du tibia (loi des cosinus)
//   [insns 263-272]
//   cos_tibia = (FEMUR² + TIBIA² - L²) / (2 * FEMUR * TIBIA)
double cos_tibia = (FEMUR_SQ + TIBIA_SQ - L_SQ) / (2.0 * FEMUR_LEN * TIBIA_LEN);
// Correction du signe selon z
//   [insns 276-282]
if (dz < 0.0) {
    // ajustement pour z négatif
}
double tibia_raw = acos(cos_tibia);    // [insn 272]
double tibia_deg = tibia_raw * 180.0 / PI;  // [insn 291]

// Étape 6: Addition des offsets mécaniques
//   [insns 293-295]
femur_deg += COXA_ATTACH;   // +35°
// tibia_deg += TIBIA_ATTACH  // +68°

// Étape 7: Validation (isInfinite / isNaN checks)
//   [insns 322-376] : vérifie que les 3 angles sont valides
if (Double.isInfinite(coxa_deg) || Double.isNaN(coxa_deg)) return false;
if (Double.isInfinite(femur_deg) || Double.isNaN(femur_deg)) return false;
if (Double.isInfinite(tibia_deg) || Double.isNaN(tibia_deg)) return false;
```

### 13.2 Rotation 3D du corps — Matrice Euler (`Lz0/m;.g`, 120 insns)

Cette méthode applique une rotation 3D (roll, pitch, yaw) sur un vecteur.

```c
// Entrée: Vec3D point, double rx, ry, rz (en degrés)
// [insns 6-10] : conversion degrés → radians
double rx_rad = toRadians(rx);   // roll
double ry_rad = toRadians(ry);   // pitch
// Note: rz (yaw) aussi converti si fourni

// [insns 14-34] : calcul sin/cos pour chaque axe (6 appels)
double sx = sin(rx_rad), cx = cos(rx_rad);
double sy = sin(ry_rad), cy = cos(ry_rad);
double sz = sin(rz_rad), cz = cos(rz_rad);

// [insns 38-46] : récupérer les composantes du vecteur
double px = point.a;  // x
double py = point.b;  // y
double pz = point.c;  // z

// [insns 48-109] : application de la matrice de rotation 3D complète
// Matrice de rotation Euler (convention ZYX):
//
//   | cx*cy                          cx*sy*sz - sx*cz    cx*sy*cz + sx*sz |
//   | sx*cy                          sx*sy*sz + cx*cz    sx*sy*cz - cx*sz |
//   | -sy                            cy*sz               cy*cz            |
//
// Ligne 1 (nouveau x):
double new_x = cx*cy*px + (cx*sy*sz - sx*cz)*py + (cx*sy*cz + sx*sz)*pz;
// [insns 48-76]

// Ligne 2 (nouveau y):
double new_y = sx*cy*px + (sx*sy*sz + cx*cz)*py + (sx*sy*cz - cx*sz)*pz;
// [insns 78-98]

// Ligne 3 (nouveau z):
double new_z = -sy*px + cy*sz*py + cy*cz*pz;
// [insns 103-109]

// [insn 116] : écriture du résultat
point.set(new_x, new_y, new_z);
```

### 13.3 Gait Patterns — Données exactes (`La2/r5;.<clinit>`)

Chaque pattern est un tableau `double[6][2]` : pour chaque patte, `[phase_début, phase_fin]` dans le cycle normalisé (0.0 à 1.0).

**Pattern 1 — TRIPOD (`walk1`) : le plus rapide**
```
L1: [0.0,    0.5   ]   R1: [0.5,    1.0   ]
L2: [0.5,    1.0   ]   R2: [0.0,    0.5   ]
L3: [0.0,    0.5   ]   R3: [0.5,    1.0   ]
```
→ Groupes alternés : {L1,R2,L3} et {R1,L2,R3} — 50% duty cycle chacun.
→ 3 pattes au sol en permanence. Le plus rapide et le plus courant.

**Pattern 2 — WAVE (`walk2`) : le plus stable**
```
L1: [0.0,    0.3333]   R1: [0.3333, 0.6667]
L2: [0.6667, 1.0   ]   R2: [0.0,    0.3333]
L3: [0.3333, 0.6667]   R3: [0.6667, 1.0   ]
```
→ Chaque patte lève 33% du temps, 5 pattes au sol minimum. Très stable mais lent.

**Pattern 3 — RIPPLE (`walk3`) : compromis**
```
L1: [0.0,    0.1667]   R1: [0.5,    0.6667]
L2: [0.6667, 0.8333]   R2: [0.1667, 0.3333]
L3: [0.3333, 0.5   ]   R3: [0.8333, 1.0   ]
```
→ Chaque patte lève 16.7% du temps, phases décalées de 1/6. 4-5 pattes au sol.

**Pattern 4 — TRANSITION 1→2 (`walk15`)**
```
L1: [0.0,    0.25  ]   R1: [0.5,    0.75  ]
L2: [0.6667, 0.9167]   R2: [0.1667, 0.4167]
L3: [0.3333, 0.5833]   R3: [0.8333, 0.0833]
```
→ Intermédiaire entre tripod et wave (duty cycle 25%).

**Pattern 5 — TRANSITION 2→3 (`walk25`)**
```
L1: [0.0,    0.3333]   R1: [0.5,    0.8333]
L2: [0.5833, 0.9167]   R2: [0.0833, 0.4167]
L3: [0.1667, 0.5   ]   R3: [0.6667, 1.0   ]
```

**Pattern 6 — WAVE SEQUENTIAL (`walkwave`) : une par une**
```
L1: [0.0,    0.1667]   R1: [0.5,    0.6667]
L2: [0.1667, 0.3333]   R2: [0.6667, 0.8333]
L3: [0.3333, 0.5   ]   R3: [0.8333, 1.0   ]
```
→ Les pattes se lèvent séquentiellement L1→L2→L3→R1→R2→R3. Ultra-stable.

**Pattern 7 — QUADRUPÈDE (4 pattes actives)**
```
L1: [0.06,   0.25  ]   R1: [0.31,   0.5   ]
L2: [-0.1,  -0.1   ]   R2: [-0.1,  -0.1   ]
L3: [0.81,   1.0   ]   R3: [0.56,   0.75  ]
```
→ L2 et R2 désactivées (valeur -0.1). Le robot marche avec 4 pattes seulement.

### 13.4 Cycle de marche principal (`Lp3/a;.g`, 1018 insns) — Reconstitution

```c
void walkCycle(WalkEngine walk, Vec3D direction, double speed,
               int gaitType, double stepLift, double bodyLift,
               double radius, double elongation, double animFactor) {

    // [insn 15] : Normalisation du vecteur direction
    double mag = direction.magnitude();  // [insn 34]
    if (mag > 1.0) {
        direction.scale(1.0 / mag);  // [insns 21-23] : limiter à 1.0
    }

    // [insn 26] : Obtenir le duty ratio du gait
    double dutyRatio = GaitPattern.getDutyRatio(gaitType);  // La2/r5;.b

    // [insns 43-50] : Calcul du temps de pas
    double stepTime = 1000.0;  // millisecondes par défaut
    double cyclePosition = speed * stepTime / dutyRatio + currentPhase;

    // [insn 62] : Obtenir la séquence de phases du gait
    double[][] gaitPhases = GaitPattern.getPhases(gaitType);  // La2/r5;.a
    int[] legOrder = WalkEngine.defaultOrder;  // Lz0/a;.h = [0,1,2,3,4,5]

    // [insns 81] : Seuil de deadzone
    double DEADZONE = 0.03;  // [insn 81] en dessous: pas de mouvement

    // === Phase STANCE (pattes au sol, poussent le corps) ===
    // [insns 214-304]

    // Position de référence IK
    Vec3D ikRef = IKSolver.refPos;  // Lz0/j;.f
    double refX = ikRef.x;  // [insn 225]
    double refY = ikRef.y;  // [insn 227]
    double refZ = ikRef.z;  // [insn 231]

    // Calcul du déplacement stance
    // [insns 250-279] : le corps avance, les pieds au sol reculent relativement
    double pushFactor = 4.0;  // [insn 250]
    double spreadFactor = 1.5;  // [insn 253]
    direction.scale(pushFactor);     // amplification
    Vec3D bodyShift;
    bodyShift.scale(1.0 / dutyRatio);  // [insns 260-264]
    bodyShift.scale(speed / 1000.0);   // [insns 272-279]

    // Application à la pose
    walkEngine.setTargetPose(newPose);  // [insn 317]
    Vec3D[] currentLegPos = walkEngine.getBodyConfig();  // [insn 324]
    boolean[] legsOnGround = walkEngine.getLegsOnGround();  // [insn 332]

    // === Boucle principale sur les 6 pattes ===
    // [insns 356-690]
    for (int i = 0; i < 6; i++) {
        // Appliquer l'IK
        bool ikOk = IKSolver.solve(pose, legGroup, legsOnGround, gaitPhases);
        // [insn 359] : Lz0/j;.e

        if (ikOk) {
            // [insn 367] : Sauvegarder la position de la patte

            // Phase SWING (patte en l'air)
            // [insns 383-500]
            double phase = ...; // phase courante dans le cycle

            if (phase < 0.1) {  // [insns 385-392] : début du swing
                // Lever la patte depuis sa position actuelle
                // [insn 405] : robotPose.setLegPosition(i, targetPos)
            }

            if (phase < dutyRatio) {  // [insn 409-411]
                // En phase swing
                Vec3D startPos = previousLegPos[i];
                Vec3D footTarget;
                footTarget.x = startPos.x;
                footTarget.y = startPos.y;

                // [insns 425-446] : interpolation vers la cible
                // Utilise Lz0/h;.h pour le facteur hauteur
            }
        }
    }

    // === Calcul de la levée de patte (courbe de swing) ===
    // [insns 707-841]
    double swingHeight = IKSolver.j;   // [insn 707] hauteur de levée
    double LIFT_BLEND = 12.0;          // [insn 709] facteur de lissage
    double SWING_MARGIN = 0.12;        // [insn 753] marge autour des phases

    // Vérification si la patte doit être en l'air
    // [insns 749-789] : La2/r5;.e — test si dans la phase swing
    bool inSwing = GaitPattern.isInSwingPhase(phase, gaitPhases[leg]);

    // Interpolation de la trajectoire de swing
    // [insns 793-821] : La2/r5;.c — calcul de la position interpolée
    double swingProgress = GaitPattern.getSwingProgress(startPhase, endPhase, currentPhase);
    // Limite inférieure : -0.03 [insn 807]

    // === Calcul de la trajectoire de la patte en l'air ===
    // [insns 841-987]
    if (inSwing) {
        // [insns 886-896] : courbe de levée
        double liftAmount = GaitPattern.liftCurve(swingProgress);  // La2/r5;.g
        liftAmount *= SWING_MARGIN * bodyLift;  // [insn 896]

        // [insn 898] : calcul de la position cible de la patte
        legGroup.computeSwingTarget(walkEngine);  // Lp3/a;.v

        // [insns 912-940] : récupérer les composantes de la patte
        Vec3D footPos;
        footPos.x = legGroup.getFootX();
        footPos.y = legGroup.getFootY();
        double legT   = legGroup.T();  // [insn 925] longueur totale
        double legO   = legGroup.O();  // [insn 929]
        double legP   = legGroup.P();  // [insn 933]
        double legQ   = legGroup.Q();  // [insn 937]

        // [insns 950-961] : interpolation temporelle
        double t = 1.0 - swingProgress;
        double timeStep = speed / (t * 1000.0);

        // [insn 963] : courbe de lissage
        double smoothT = GaitPattern.smoothStep(timeStep);  // La2/r5;.g

        // [insn 973] : interpolation de position
        interpolateFootPosition(smoothT, startPos, targetPos, result);  // Lp3/a;.x
    }

    // === Envoi aux servos ===
    // [insns 1004-1009]
    walkEngine.applyPose(pose);  // Lz0/a;.f — envoi série USB
    sleep(10);  // [insns 1007-1009] : 10ms entre les updates (100Hz)
}
```

### 13.5 Calcul de la cible de patte en swing (`Lp3/a;.v`, 288 insns)

```c
void computeSwingTarget(WalkEngine walk) {
    int gaitType = walk.getGaitType();  // [insn 10]

    // [insns 92-97] : facteur de progression
    double progressFactor = 0.3333;  // 1/3 du cycle
    double swingExtent = currentSpeed * progressFactor;

    // [insns 108-118] : récupérer les positions de référence
    legGroup.resetToJointFrame();  // Lp3/a;.J
    double refR = legGroup.R();
    double refS = legGroup.S();

    // [insns 127-157] : calcul du vecteur de déplacement
    // Cross product pour déterminer la direction perpendiculaire
    Vec3D footStart, footEnd;
    double startX = footStart.x, startY = footStart.y;
    double endX = footEnd.x, endY = footEnd.y;

    // [insns 159-177] : produit vectoriel 2D pour la direction
    double cross = startX * endY - endX * startY;  // [insns 159-163]
    double perpX = (endY * something - startY * something) / cross;
    double perpY = component / cross;

    // [insns 216-232] : normalisation et limitation
    double distance = sqrt(perpX * perpX + perpY * perpY);
    double maxReach = 30.0;  // [insn 224] rayon max
    double scale = min(1.0, maxReach / distance);

    // [insns 234-248] : application du scaling
    direction.scale(scale);
    direction.normalize();
    direction.scale(-1.0);  // inverser la direction (patte va à l'opposé du corps)
    direction.normalize();

    // [insns 268-284] : appliquer la rotation 3D
    legGroup.resetToJointFrame();
    double offsetO = legGroup.O();
    result.rotate3D(roll, pitch, yaw);
}
```

### 13.6 Rotation du corps avec compensation des pattes (`Lp3/a;.s`, 310 insns)

```c
void applyBodyRotation(LegGroup legs, double rotationParam, int mode) {
    // Constantes de rotation selon le mode
    // [insns 3-20]
    double factor = 2.0;
    double maxRoll  = 50.0;  // degrés max
    double maxPitch = 60.0;
    double maxYaw   = 40.0;
    double maxLift  = 15.0;

    // [insns 27-165] : selon le mode, calcul de cos/sin
    // Le code a 8 blocs cos/sin (16 appels total) pour les 6 pattes + corps
    // Chaque patte a sa propre correction angulaire

    switch(mode) {
        case 0:  // Standard
            double cosR = cos(roll);
            double sinR = sin(roll);
            double cosP = cos(pitch);
            double sinP = sin(pitch);
            // lift = 12.0 [insn 42]
            break;
        case 1:  // Race
            double cosR = cos(roll);
            double sinR = sin(roll);
            // lift = 30.0 [insn 145]
            break;
        // ... etc pour chaque mode
    }

    // [insns 173-208] : créer les vecteurs de correction pour les 6 pattes
    Vec3D[] corrections = Vec3D.createArray();  // 6 vecteurs
    for (int i = 0; i < 6; i++) {
        corrections[i].copyFrom(baseLegPositions[i]);
    }

    // [insns 214-250] : calcul des positions min/max
    double minZ = -Double.MAX_VALUE;  // [insn 224]
    for (int i = 0; i < 6; i++) {
        // Pour chaque patte, calculer la nouvelle position après rotation
        double legX = corrections[i].x;  // [insn 235]
        double legZ = corrections[i].z;  // [insn 237]
        minZ = min(minZ, legZ);  // [insn 239]
        maxZ = max(maxZ, legZ);  // [insn 243]
    }

    // [insn 280] : appliquer le facteur IK
    double ikScale = IKSolver.c;  // Lz0/j;.c = facteur de mise à l'échelle
}
```

### 13.7 Fonctions utilitaires de Gait (`La2/r5;`)

```c
// La2/r5;.a(int gaitType) → double[][] : retourne les phases du gait
// La2/r5;.b(int gaitType) → double : retourne le duty ratio (durée relative stance/swing)
// La2/r5;.c(params...) → double : interpolation de position dans le cycle
// La2/r5;.d(params...) : calcul de la phase courante avec wrapping 0-1
// La2/r5;.e(params...) → bool : test si une patte est en phase swing
// La2/r5;.f(params...) → double : smoothing/easing de la trajectoire
// La2/r5;.g(params...) → double : courbe de levée de patte (lift curve)
```

### 13.8 Constantes du RobotConfig (`Lz0/h;.<clinit>`)

```
Lz0/h;.a  = COXA_LEN = 43mm (depuis config)
Lz0/h;.b  = FEMUR_LEN = 80mm
Lz0/h;.c  = TIBIA_LEN = 134mm
Lz0/h;.k  = FEMUR_ATTACH_ANGLE = 35.0°
Lz0/h;.l  = TIBIA_ATTACH_ANGLE = 68.0°
Lz0/h;.r  = 2.5   (facteur de timing servo)
Lz0/h;.s  = 2.556 (facteur de timing servo 2)
Lz0/h;.t  = 2.0   (facteur interpolation)
Lz0/h;.v  = 10.0  (timeout en secondes)
Lz0/h;.z  = 0.2   (seuil minimum de mouvement)
Lz0/h;.A  = 2.0   (facteur accélération)
Lz0/h;.B  = 7.0   (seuil tension alarme haute)
Lz0/h;.C  = 6.4   (seuil tension alarme basse)
```

**Positions de base des 6 pattes** (initialisées via `Lz0/h;.<clinit>` avec COXA_ATTACH_ANGLE = -8° et +8°) :
```
Patte    Angle coxa base
L1       -8°  (avant gauche)
L2        0°  (milieu gauche)
L3       +8°  (arrière gauche)
R1       +8°  (avant droite)
R2        0°  (milieu droite)
R3       -8°  (arrière droite)
```

### 13.9 IKSolver — Initialisation (`Lz0/j;.<clinit>`)

```c
// Pose de référence initiale
LegGroup refPose(60.0, 100.0, 100.0, 28.0, 18.0, 18.0);
// → position par défaut de toutes les pattes

// Offset de référence IK
Vec3D ikOffset(120.0, 90.0, 30.0);

// Facteur d'échelle IK
double ikScale = 1.0;  // Lz0/j;.c

// Angles accumulés (corrections dynamiques)
double accumH = 0.0;  // Lz0/j;.h
double accumI = 0.0;  // Lz0/j;.i
double accumJ = 0.0;  // Lz0/j;.j
```

### 13.10 Interpolation de position (`Le2/w8;.i` et `Lp3/a;.x`)

```c
// Vec3D.f (interpolation linéaire) utilise Le2/w8;.i:
// result = a + (b - a) * t
// Appelé pour chaque composante x, y, z séparément
double lerp(double a, double b, double t) {
    return a + (b - a) * t;
}

// Lp3/a;.x : interpolation de pied entre start et end
// Utilisé pour le mouvement smooth des pattes pendant le swing
static void interpolateFootPosition(double t, Vec3D start, Vec3D end, Vec3D result) {
    result.x = lerp(start.x, end.x, t);
    result.y = lerp(start.y, end.y, t);
    result.z = lerp(start.z, end.z, t);  // + courbe de levée
}
```

### 13.11 Constantes clés du Walk Cycle

| Constante | Valeur | Usage |
|-----------|--------|-------|
| `DEADZONE` | 0.03 | Seuil en dessous duquel le joystick est ignoré |
| `SWING_MARGIN` | 0.12 | Marge de phase autour du swing |
| `LIFT_BLEND` | 12.0 | Facteur de lissage de la courbe de levée |
| `MAX_REACH` | 30.0 | Distance max d'extension de patte |
| `PUSH_FACTOR` | 4.0 | Amplification du mouvement stance |
| `SPREAD_FACTOR` | 1.5 | Facteur d'écartement |
| `STEP_TIME` | 1000.0 ms | Durée de base d'un pas |
| `UPDATE_RATE` | 10 ms | Période d'update servo (100 Hz) |
| `PROGRESS_FACTOR` | 0.3333 | Facteur de progression swing |
| `MIN_SWING` | -0.03 | Seuil min pour le calcul swing |
| `DISTANCE_THRESHOLD` | 4900.0 | Distance² max avant correction |

---

## 14. Notes importantes pour l'implémentation

1. **La cinématique inverse EST dans l'app** (confirmé par l'analyse bytecode). Le Servo2040 reçoit des angles servo en degrés, pas des positions 3D. Le Pi 5 devra donc implémenter tout le calcul IK.

2. **L'architecture est Client-Serveur TCP** : L'app Android est le client qui envoie des commandes texte, le Pi est le serveur qui exécute. Pour remplacer l'app, il faut soit garder cette architecture (avec un client web/CLI), soit tout intégrer sur le Pi.

3. **Le fichier config-2040.txt est la clé** : Il contient toute la géométrie physique du robot et doit être parsé au démarrage par la classe `La2/n;.f()`.

4. **La communication USB série est le lien vital** : Tout passe par le port série entre le Pi et le Servo2040. Les commandes envoyées au Servo2040 sont les angles servo convertis en PWM.

5. **Les patterns de marche sont des matrices de phases** définies dans `La2/r5;`, avec des séquences différentes pour tripod/wave/ripple. Les valeurs exactes ont été extraites (section 13.3).

6. **La vision (face tracking)** envoie des corrections `delta=` qui ajustent la rotation du corps pour suivre un visage détecté.

7. **Le cycle de marche tourne à 100 Hz** (10ms d'attente entre chaque update). Chaque tick recalcule les 18 angles servo via IK et les envoie au Servo2040.

8. **La courbe de levée de patte** utilise une fonction de lissage (`La2/r5;.g`) pour un mouvement fluide (pas de discontinuités).
