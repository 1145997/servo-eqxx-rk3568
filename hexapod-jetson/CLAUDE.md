# Hexapod MakeYourPet — Contrôle C/C++ sur NVIDIA Jetson Orin Nano Super

_Dernière mise à jour : 2026-04-21 — migration matérielle RPi5 → Jetson Orin Nano_

## Objectif du projet

Remplacer l'application Android `chicaserver-base.apk` (MakeYourPet) par un programme C/C++ tournant sur une NVIDIA Jetson Orin Nano Super (JetPack 6.2 / L4T R36.5, kernel Tegra 5.15) pour contrôler un hexapod 6 pattes / 18 servos. La Jetson communique avec un Pimoroni Servo2040 (firmware esclave inchangé) via USB série. Le projet a été initialement conçu pour une Raspberry Pi 5 ; le code C++ (walk engine, IK, gait) et la GUI Python (PySide6) sont plateforme-agnostiques. Seuls la caméra (passage `rpicam-vid` → `nvarguscamerasrc`, en cours — cf. TODO.md), les chemins deploy et les variables d'environnement GUI ont été adaptés.

## Principe de conception — éléments partagés (source unique)

**Chaque donnée ou comportement utilisé par plus d'un module vit dans un unique
endroit partagé**, pas dupliqué. Les consommateurs (test servos, walk engine,
vues 3D, panel config, etc.) importent depuis cette source ; ils ne copient
jamais les constantes ou redéfinissent la logique localement.

Rationale : plusieurs copies divergent toujours à la longue (la vue 3D legacy
`hexapod_3d_view.py` avait accumulé des valeurs de calib obsolètes avant
l'unification). Avec une source unique, un changement en un point se propage
automatiquement à tous les consommateurs, et on sait exactement où regarder
quand une valeur semble fausse.

Sources uniques actuelles (GUI Python) :
| Donnée | Source unique | Consommateurs |
|--------|---------------|---------------|
| Calibration servos (PWM cal_a/cal_b, GPIO, offsets mécaniques) | `gui/servo_calibration.py` ← `servo_calibration.json` | test_widget, config_widget, hexapod_gl_view, hexapod_3d_view |
| Positions servo en vol (18 PWM μs) | `_current_pwm` (test widget) **ou** TCP telemetry `\|SERVO=\|` (walk engine) → signal unique `servo_positions_read` → `set_servo_pulses()` | hexapod_gl_view / hexapod_3d_view |
| Palette couleurs / polices / stylesheet | `gui/theme.py` | tous widgets |

Quand un nouveau besoin transverse émerge (ex. positions des pieds en 3D,
état touch sensors, etc.) : créer un module `gui/<nom>.py` partagé, ne pas
recopier la logique dans chaque widget.

**Côté C++** : même principe dans `include/` — un header par responsabilité,
les modules (`walk_engine.cpp`, `gait_engine.cpp`, etc.) consomment les
constantes depuis `ik_solver.h` ou `walk_engine.h`. La calibration servo
(cal_a/cal_b) est chargée au boot depuis `servo_calibration.json` par
`IKSolver::load_calibration()` — **même source unique que la GUI** ; les valeurs
dans `ik_solver.cpp` ne servent plus que de fallback compilé (cf. plus bas).

## Documents de référence détaillés

- `ANALYSE_APP_CHICASERVER.md` — Reverse-engineering complet de l'APK : IK, gaits, walk engine, commandes, config, formules mathématiques extraites du bytecode Dalvik
- `ANALYSE_FIRMWARE_SERVO2040.md` — Analyse du firmware RP2040 : GPIO, calibration servo, protocole USB CDC, PIO PWM
- `PLAN_MODES_GAITS.md` — **Plan refactor en cours** des modes de déplacement et gaits (port Java→C++ pour transitions smoothes). Contient l'analyse jadx exhaustive, audit C++ actuel, 9 gaps identifiés, TODO 7 étapes avec statut + notes de portage RPi5→Jetson Orin Nano. **Lire ce fichier avant de toucher walk_engine/gait_engine/mode_manager.**
- `PLAN_DEPORT_VIDEO.md` — **Plan en cours** du déport vidéo et du pilotage à distance (serveur de flux MJPEG + SSE, clients web et Android, manette lue côté client, HTTPS Tailscale, déploiement par webhook GitHub). Contient les faits vérifiés qui contraignent la conception, les décisions arrêtées et 8 étapes avec critère de vérification. **Lire ce fichier avant de toucher au serveur de flux, aux clients (`appli-web/`, `appli-android/`) ou à la chaîne de déploiement.**
- `PLAN_H264.md` — **Chantier terminé (2026-08-24)** : migration du flux vidéo MJPEG → H.264 (encodeur x264 partagé dans le pipeline caméra, WS /video, décodeurs MediaCodec/WebCodecs, repli MJPEG persistant). Contient les mesures avant/après et les invariants — codec à état : UN seul encodeur, flux toujours décodable dès la première frame reçue. **Lire avant de toucher à la branche H.264 de `gui/camera.py`, à la route /video ou aux décodeurs des clients.**

## Architecture matérielle

```
RPi5 (C/C++)  ──USB──►  Servo2040 (firmware esclave)  ──GPIO 0-17──►  18 servos
     │                        │
  AI HAT+ 2 (futur)     ADC: courant/tension (GPIO 26-28)
                         Touch sensors (S0-S5, mux ADC sur GPIO 26)
                         Relais alimentation (GPIO 26 / P26)
```

Le Servo2040 est un esclave : il reçoit des commandes **binaires** via USB CDC (`/dev/ttyACM0`), les convertit en PWM via PIO. Il répond aux requêtes GET avec les valeurs des capteurs. Toute l'intelligence (IK, gaits, modes) est côté RPi5.

## Communication série — Protocole binaire

Le firmware utilise un protocole **binaire** (pas ASCII). Les bytes de commande ont le bit 7 à 1 (>=0x80), les bytes de données ont le bit 7 à 0 (<0x80).

### SET (0xD3) — écrire des registres

```
Host → Servo2040 :  [0xD3] [start_reg] [count] [val_lo val_hi] * count
Pas de réponse.
```

### GET (0xC7) — lire des registres

```
Host → Servo2040 :  [0xC7] [start_reg] [count]
Servo2040 → Host :  [0xC7] [start_reg] [count] [val_lo val_hi] * count
```

**Important** : la réponse GET inclut un header de 3 octets (echo de la commande) suivi des données. Le firmware envoie le header byte par byte (lent) puis les données d'un coup.

### Encodage des valeurs (14-bit, 2 × 7-bit)

```
val_lo = valeur & 0x7F       (bits 0-6)
val_hi = (valeur >> 7) & 0x7F (bits 7-13)
Décodage : valeur = val_lo | (val_hi << 7)
```

### Carte des registres

| Registre | Fonction | Notes |
|----------|----------|-------|
| 0-17 | 18 servos PWM (µs) | SET clamp [500, 2500] |
| 18-23 | Touch sensors (S0-S5) | ADC via mux analogique, seuil ~50 pour contact |
| 24 | Capteur courant | ADC raw |
| 25 | Capteur tension | ADC raw |
| 26 | Relais alimentation | SET: 1=on, 0=off |

### Mapping touch sensors → pattes

```
Registre 18 (S0) = R3    Registre 21 (S3) = L2
Registre 19 (S1) = L3    Registre 22 (S4) = R1
Registre 20 (S2) = R2    Registre 23 (S5) = L1
```

### Le firmware NE répond PAS en texte

Le firmware `chica-servo2040_release.uf2` n'envoie **aucune donnée spontanément** et ne comprend **aucune commande texte**. Tout passe par le protocole binaire SET/GET. Les status texte `|V=...|I=...|` mentionnés dans certaines docs étaient générés par l'app Android, pas par le firmware.

## Géométrie du robot (config-2040.txt)

Segments de patte : COXA_LEN=43mm, FEMUR_LEN=80mm, TIBIA_LEN=134mm
Distances : L1_TO_R1=126mm, L1_TO_L3=167mm, L2_TO_R2=163mm
Hauteurs : LEG_CONNECTION_Z=-10mm, LEG_SITTING_Z=-40mm
Offsets mécaniques : COXA_ATTACH=-8°/+8°, FEMUR_ATTACH=35°, TIBIA_ATTACH=68°

## Mapping servo → patte (18 servos)

**CORRIGE** : dans chaque groupe de 3 GPIOs consécutifs, le GPIO le plus bas = coxa,
milieu = femur, le plus haut = tibia (vérifié physiquement sur le robot).

```
             GAUCHE                              DROITE
L1: GPIO 15=coxa  16=femur  17=tibia    R1: GPIO 12=coxa  13=femur  14=tibia
L2: GPIO  9=coxa  10=femur  11=tibia    R2: GPIO  6=coxa   7=femur   8=tibia
L3: GPIO  3=coxa   4=femur   5=tibia    R3: GPIO  0=coxa   1=femur   2=tibia
```

Calibration servo : cal[0]=2000µs, cal[1]=1000µs par défaut pour tous les joints
Formule angleToPwm (conforme à RobotState.java) :
```c
// adj selon le joint :
//   coxa:  adj = -(angle - COXA_ATTACH[leg])
//   femur: adj =   angle - FEMUR_ATTACH
//   tibia: adj =  -angle + TIBIA_ATTACH
int mid   = (cal[1] + cal[0]) / 2;        // 1500
double scale = (cal[1] - cal[0]) / 90.0;  // -11.11
int raw   = (int)(adj * scale);
if (right_side) raw = -raw;               // miroir côté droit (leg > 2)
int pwm   = clamp(raw + mid, 1000, 2000);
```

Leg ordering (indices internes) : 0=L1, 1=L2, 2=L3, 3=R1, 4=R2, 5=R3
LEG_ORDER interleaved pour les updates simultanés L/R : {0, 3, 1, 4, 2, 5}

## Cinématique inverse 3-DOF (par patte)

```c
// Entrée : position cible (x, y, z) dans le repère local de la patte
// Sortie : angles coxa, femur, tibia en degrés

double dist_xy = sqrt(x*x + y*y);
double base_dist = sqrt(basePos.x*basePos.x + basePos.y*basePos.y);
double cos_coxa = (x*base_dist + y*basePos.y) / (dist_xy * base_dist);
double coxa_deg = acos(cos_coxa) * 180.0 / M_PI;
if (y < 0.0) coxa_deg = -coxa_deg;
coxa_deg *= direction; // +1 ou -1 selon côté

double reach = dist_xy - COXA_LEN;
double dz = target_z;
double L = sqrt(reach*reach + dz*dz);

// Femur (loi des cosinus)
double cos_femur = (FEMUR_LEN*FEMUR_LEN + L*L - TIBIA_LEN*TIBIA_LEN) / (2.0 * FEMUR_LEN * L);
double femur_deg = acos(cos_femur) * 180.0 / M_PI;

// Tibia (loi des cosinus)
double cos_tibia = (FEMUR_LEN*FEMUR_LEN + TIBIA_LEN*TIBIA_LEN - L*L) / (2.0 * FEMUR_LEN * TIBIA_LEN);
double tibia_deg = acos(cos_tibia) * 180.0 / M_PI;

// Offsets mécaniques
femur_deg += 35.0;  // FEMUR_ATTACH
// tibia_deg += 68.0; // TIBIA_ATTACH

// Validation : vérifier isfinite() sur les 3 angles
```

## Rotation 3D du corps (matrice Euler ZYX)

```c
double sx = sin(rx), cx = cos(rx); // roll
double sy = sin(ry), cy = cos(ry); // pitch
double sz = sin(rz), cz = cos(rz); // yaw

new_x = cx*cy*px + (cx*sy*sz - sx*cz)*py + (cx*sy*cz + sx*sz)*pz;
new_y = sx*cy*px + (sx*sy*sz + cx*cz)*py + (sx*sy*cz - cx*sz)*pz;
new_z = -sy*px + cy*sz*py + cy*cz*pz;
```

## Gait patterns (phases [début, fin] par patte, cycle normalisé 0.0-1.0)

Confirmés par le code Java décompilé (GaitPhases.java). Les numéros de mode correspondent à l'app Android interne.
Indices pattes : 0=L1, 1=L2, 2=L3, 3=R1, 4=R2, 5=R3. Margin swing = 0.03.

TRIPOD mode=5 (walk1) — duty=0.5, le plus rapide, 3 pattes au sol :
```
L1:[0.0, 0.5]  L2:[0.5, 1.0]  L3:[0.0, 0.5]
R1:[0.5, 1.0]  R2:[0.0, 0.5]  R3:[0.5, 1.0]
```

RIPPLE mode=6 (walk2) — duty=1/3, 1/3 duty cycle :
```
L1:[0.0, 0.333]  L2:[0.667, 1.0]  L3:[0.333, 0.667]
R1:[0.333, 0.667] R2:[0.0, 0.333]  R3:[0.667, 1.0]
```

WAVE mode=7 (walk3) — duty=1/6, 1 patte à la fois :
```
L1:[0.0, 0.167]  L2:[0.667, 0.833]  L3:[0.333, 0.5]
R1:[0.5, 0.667]  R2:[0.167, 0.333]  R3:[0.833, 1.0]
```

AMBLE mode=8 (walk15) — duty=1/4 :
```
L1:[0.0, 0.25]  L2:[0.667, 0.917]  L3:[0.333, 0.583]
R1:[0.5, 0.75]  R2:[0.167, 0.417]  R3:[0.833, 0.083] (wrap)
```

RIPPLE_EXT mode=9 (walk25) — duty=5/12 :
```
L1:[0.0, 0.333]  L2:[0.583, 0.917]  L3:[0.167, 0.5]
R1:[0.5, 0.833]  R2:[0.083, 0.417]  R3:[0.667, 1.0]
```

SEQUENTIAL mode=10 (walkwave) — duty=1/6, ultra-stable :
```
L1:[0.0, 0.167]  L2:[0.167, 0.333]  L3:[0.333, 0.5]
R1:[0.5, 0.667]  R2:[0.667, 0.833]  R3:[0.833, 1.0]
```

QUADRUPÈDE mode=20 (quad) — duty≈0.183, 4 pattes (L2/R2 désactivées) :
```
L1:[0.06, 0.25]  L2:[-0.1, -0.1]  L3:[0.81, 1.0]
R1:[0.31, 0.5]   R2:[-0.1, -0.1]  R3:[0.56, 0.75]
```

## Avancement de phase (Java: WalkGait.tick())

```c
duty        = swingFraction(gaitMode);              // ex: 0.5 pour tripod
periodScale = lerp(2.0, 0.5, clamp(velMag, 0, 1)); // plus rapide à haute vitesse
phaseStep   = (dtMs / (periodScale / duty)) / 1000.0;
newPhase    = wrap(phase + phaseStep, 0, 1);
```

## Swing trajectory (Java: GaitPhases.swingTrajectory())

Blend 50/50 entre une trajectoire trapézoïdale et un arc sinusoïdal :
```c
te = sin(t * PI / 2);                // swing easing (front-loaded)
lf = liftHeight / (liftHeight * 2 + dist);  // fraction lift/lower
lf = min(lf, 0.5);

// Trapézoïdal : lever → traverser à hauteur max → descendre
// Arc sinusoïdal : interpolation linéaire + sin(PI*te)*liftHeight
// Résultat = lerp(trapézoïdal, arc, 0.5)
```

## Body oscillation (Java: WalkGait.computeBodyOscillation())

8 modes d'oscillation sinusoïdale du corps pendant la marche :
```c
angle = 2 * PI * phase;
cos_a = cos(angle), sin_a = sin(angle);
// Mode 0: dynamique (basé sur les pieds)
// Mode 1: pitch forward + lateral: tx=(-cos*60+30)*sf, pitch=sin*15*sf
// Mode 2: pure pitch: tx=-cos*40*sf
// Mode 3: roll + yaw: ty=-cos*40*sf, yaw=-sin*15*sf
// Mode 4: lateral sway: tx=-cos*60*sf, ty=sin*50*sf
// Mode 5: roll + yaw twist: tx=-cos*40*sf, yaw=sin*15*sf
// Mode 7: combined: tx=-cos*12*sf, ty=sin*12*sf, roll=cos*12*sf, yaw=sin*12*sf
```

## Modes de déplacement

Paramètres lus depuis `config-2040.txt`, 8 doubles par ligne. Parsing confirmé dans
`jadx/a2/n.java:207-215` (méthode `j()`) :

```
Format: MODE_<name>  radius  corner  elong  body_lift  step_lift  sensor_corr  speed  anim
                      7085a  7086b   7087c  7088d      7089e      (skipped)    7090f  7091g
```
**Attention** : le 6e champ (`sensor_corr`) est lu puis **jeté** (`scanner.nextDouble()` sans assignation).
Les champs `z0.g.f7090f/g` sont donc `speed_factor` et `anim_factor` respectivement.

| Mode | radius | corner | elong | body_lift | step_lift | sensor* | speed | anim |
|------|-------:|-------:|------:|----------:|----------:|--------:|------:|-----:|
| STANDARD  | 220 | 55° | 1.15 |  40 | 40 |  10 | 1.0 | 1.0 |
| RACE      | 210 | 55° | 1.20 |  35 | 30 |   0 | 2.0 | 0.0 |
| OFFROAD   | 230 | 55° | 1.15 |  60 | 99 | 120 | 0.6 | 1.0 |
| CUSTOM    | 220 | 55° | 1.15 |  40 | 40 |  10 | 1.0 | 1.0 |
| QUADRUPED | 220 | 60° | 1.00 |  45 | 35 |   0 | 0.8 | 1.0 |
| BLOCK     | 185 | 30° | 1.07 | -40 | 80 |   0 | 1.0 | 1.0 |

`*` sensor_corr est parsé mais inutilisé dans `z0.g` (jeté à la lecture).

### Placement radial des pattes (`jadx/e2/w8.java:103-196`, `w8.e()`)

Formule exacte qui transforme `(radius, foot_z, corner_angle, elongation)` en 6 positions
de pied (repère corps) :

```c
cos = cos(corner_rad);  sin = sin(corner_rad);
// Vecteurs unitaires radiaux par patte :
unit[L1] = (-cos, +sin, 0)    unit[L2] = (-1, 0, 0)    unit[L3] = (-cos, -sin, 0)
unit[R1] = (+cos, +sin, 0)    unit[R2] = (+1, 0, 0)    unit[R3] = (+cos, -sin, 0)

for each leg :
    foot = unit * radius
    if leg != L2 && leg != R2 : foot *= elongation   // pattes coins étirées
    foot.z = foot_z                                   // Z direct (pas d'offset hip)
```

En stance normale (stand/walk) le `foot_z` passé à `w8.e()` est `h.f7099h = LEG_SITTING_Z = -40mm`.
Le `body_lift` du mode n'affecte PAS la hauteur du pied — il est appliqué comme **translation
Z du corps** via `p3.a.k(body_lift, duration)` (cf. plus bas).

## Transitions de pose lissées (`jadx/p3/a.java`)

Le moteur Java utilise trois primitives pour toutes les transitions (stand/sit/block/mode) :

### `p3.a.l(target_pose, duration_ms)` — interpolation smoothe d'une pose
```c
snap_body = current_body_6DOF
snap_feet[6] = current_feet[6]
t0 = now();
while ((elapsed = now() - t0) < duration) {
    t = min(1.0, elapsed / duration);
    body_lerp = lerp(snap_body, target.body, t);
    for each leg : foot_lerp = lerp(snap_feet, target.feet, t);
    IK + send servos
    sleep 10ms
}
apply target final
```
Interpolation **linéaire classique** sur wall-clock, **pas** un facteur 0.05 exponentiel.
L'appel est synchrone/bloquant dans son thread.

### `p3.a.C(legs, radius, foot_z, corner, elong, duration)` — placement radial smooth
Combine `w8.e()` pour calculer les 6 positions cibles, puis `l()` pour y aller.

### `p3.a.k(body_z, duration)` — translation corps Z seul
Garde les pieds où ils sont, translate uniquement `body.tz` vers `body_z` en `duration` ms.

## Mode block (`jadx/z0/o.java:115-156`, méthode `c(boolean)`)

Comportement réel observé : le robot s'étire d'abord vers le haut, puis se recroqueville
comme une araignée (pattes repliées coxa=0°, femur=90°, tibia=90°).

### Entrée block (`c(true)`)
```c
// 1. Pré-condition : stopper marche + tracking, allumer relais
if (walking || tracking) return;
stop_walk_and_tracking();
relay_on();

// 2. Phase 1 — pré-pose étendue (800ms / speed_factor)
gBlock = modes[BLOCK];  // {radius=185, body_lift=-40, corner=30, elong=1.07}
p3.a.C(all_legs,
       gBlock.radius + 80.0,    // 265 mm — pattes grandes ouvertes
       100.0 + gBlock.body_lift, // +60 mm — pieds très haut
       gBlock.corner,            // 30°
       gBlock.elong,             // 1.07
       800.0 / speed_factor);

// 3. Phase 2 — curl (1200ms / speed_factor)
// Tous les joints forcés : coxa=0°, femur=90°, tibia=90°
double[][] angles = new double[6][3];
for (int leg = 0; leg < 6; ++leg) {
    angles[leg][0] = 0.0;   // coxa centré
    angles[leg][1] = 90.0;  // femur vertical
    angles[leg][2] = 90.0;  // tibia plié 90° retour
}
pose = forward_kinematics(angles);  // j.a(angles, activeLegs, pose)
p3.a.l(pose, 1200.0 / speed_factor);
```

### Sortie block (`c(false)`)
Miroir : repasse par la pré-pose étendue (800ms), puis va à la géométrie radiale du
mode courant avec `foot_z = LEG_SITTING_Z = -40` (1200ms).

## Changement de mode (`jadx/z0/o.java:273-351`, méthode `i(activeLegs, modeIdx)`)

```c
if (newMode == currentMode) return;
if (is_walking_or_tracking()) return;

double d2 = 700.0 / speed_factor;  // duration de base

// 1. Transitions spéciales depuis QUADRUPED (mode 4)
if (currentMode == 4) {
    stop_walking();
    relay_on();
    // Replacer les pattes levées (raisedLegs) à la radiale du nouveau mode
    p3.a.C(raisedLegs, newMode.radius, LEG_SITTING_Z, newMode.corner, newMode.elong, d2);
    enable_raised_legs();
}

// 2. Transitions spéciales vers CUSTOM (mode 3)
if (newMode == 3) {
    // Init particulière (2 pattes spécifiques) : placement haut + écarté
    gStd = modes[STANDARD];
    p3.a.C({iArr[0], iArr[1]},
           gStd.radius + 40.0, j.f7124c * 120.0 + LEG_CONN_Z, 80.0, 1.0, d2);
    raise_these_legs({iArr[0], iArr[1]});
}

// 3. Mise à jour des constantes globales de gait
currentMode = newMode;
w8.e(newMode.radius, LEG_SITTING_Z, newMode.corner, newMode.elong,
     GaitConstants.defaultFeet, activeLegs);   // recalcule les pieds neutres
j.f7129h = newMode.step_lift;     // liftScale
j.f7130i = newMode.speed_factor;  // phaseSpeed / divisor de durées
j.f7131j = newMode.anim_factor;   // tiltRate

// 4. Si debout, translater le corps vers le nouveau body_lift (400ms)
if (standing) {
    p3.a.k(newMode.body_lift, 400.0 / speed_factor);
}

// 5. Re-stabilisation post-transition
if (previousMode == UNINITIALIZED_9) {
    // Au boot : exécuter la transition "bounce" initiale
    bounce_init();
} else {
    // Sinon : recentrer le corps
    center_body(-1.0);
}
```

**Point important** : le changement de mode ne déplace **pas** les pieds du sol — il met
à jour les `defaultFeet` (cibles neutres pour le prochain pas) et translate juste le
corps verticalement. La nouvelle géométrie se matérialise quand le robot marche.

## État du controller (`z0/o.java`)

Flags volatiles qui orchestrent tout :

| Champ | Rôle |
|-------|------|
| `f7149a` | relais alimentation ON/OFF |
| `f7150b` | flag `bounce` actif (animation rebond) |
| `f7151c` | **flag block actif** |
| `f7152d` | flag debout (standing) |
| `f7155g` | face tracking actif |
| `f7158j` | walk actif |
| `f7159k` | gait mode courant (5=tripod par défaut) |
| `f7161n` | mode robot courant (initial = 9 = uninitialized) |

Mutex implicite : `h() = f7158j || f7155g` (walking OU tracking) → bloque les transitions de pose.

## Conventions d'implémentation C++ (validées sur le robot)

Cette section documente les conventions qui ont été **vérifiées physiquement** sur le robot réel,
parfois en s'écartant du Java reconstitué qui pouvait être ambigu ou incorrect sur certains points.

### Calibration servos — `servo_calibration.json` est la source de vérité (GUI Python)

Les valeurs PWM par servo viennent de `Servo_Calibration.ods` (format : Min=PWM à -45° mech,
Max=PWM à +45° mech, Mid=moyenne). Côté GUI Python, **une seule source** alimente tous
les widgets : `gui/servo_calibration.py` charge `servo_calibration.json` au démarrage
(fallback `DEFAULT_CALIB` hardcodé si le JSON manque ou est corrompu), puis expose
les vues dérivées :

```
servo_calibration.json  (écrit par le panel Config)
        │
        ▼  load_calibration()  (au premier import du module)
      CALIB dict
        │
        ├── SERVO_DATA     (format test_widget : gpio/min/max/mid)
        ├── SERVO_GPIO     (list[6][3] GPIO par leg/joint)
        ├── SERVO_CALIB    (list[6][3] tuples (cal_a, cal_b))
        ├── DEFAULT_CALIB  (fallback hardcodé, pour bouton "Défaut")
        └── pwm_to_angle() (helper partagé par les vues 3D)
```

Consommateurs (tous importent depuis `gui.servo_calibration`, plus aucune copie locale) :
- `gui/servo_test_widget.py` — sliders Test Servos (SERVO_DATA, LEG_NAMES, JOINT_NAMES)
- `gui/servo_config_widget.py` — panel Config (DEFAULT_CALIB, CONFIG_FILE)
- `gui/hexapod_gl_view.py` — vue 3D principale (SERVO_CALIB, SERVO_GPIO, pwm_to_angle, COXA_ATTACH/FEMUR_ATTACH/TIBIA_ATTACH)
- `gui/hexapod_3d_view.py` — vue 3D legacy (idem)

**Point important** : les sauvegardes faites depuis le panel Config sont écrites dans
`servo_calibration.json` mais ne prennent effet qu'au **prochain lancement** de la GUI
(pas de hot reload — `CALIB` est figée au premier import).

**Côté C++** : `IKSolver::load_calibration()` charge `cal_a`/`cal_b` depuis
`servo_calibration.json` au boot (appelé dans `main.cpp` **avant** la construction du
WalkEngine, dont le constructeur lit la table via `compute_stand_pulses → solve_all`).
Même sémantique merge-sur-défauts que le Python : une entrée absente/corrompue garde la
valeur compilée out-of-line dans `ik_solver.cpp` (le `SERVO_CALIB` runtime n'est plus
`constexpr` ; ces valeurs jouent le rôle de `DEFAULT_CALIB`). Parser JSON maison minimal
(pas de dépendance ajoutée). Plus de resync manuelle ni de recompilation : éditer la
calib dans le panel Config → Sauvegarder → `systemctl restart hexapod` applique les
nouvelles valeurs. Le chemin est relatif (`servo_calibration.json`), résolu via le
`WorkingDirectory` systemd (= racine projet). Le mapping GPIO et les offsets mécaniques
(`COXA_ATTACH`, etc.) restent hardcodés dans `ik_solver.cpp` (vérifiés physiquement,
**non** lus du JSON).

### Convention de signe FK/IK (vérifiée physiquement)

Pour une patte **gauche** : `direction_physique_en_body_frame = hip_angle - coxa_software`
Pour une patte **droite** : `direction_physique_en_body_frame = hip_angle + coxa_software`

Le test de validation : commander L1 coxa software = −53° via `angle_to_pwm` → PWM = 1020 (min).
Physiquement la patte L1 pointe alors à 180° (-X body axis), ce qui matche `hip_angle - software =
127.1° - (-53°) = 180°`. CQFD.

Implémentation (après avoir testé le mauvais signe) :
- **FK** (`ik_solver.cpp` `forward_kinematics`) : `rotate_z(proj, -d6)` (convention Java jadx `mVar.g(-d6, 0, 0)`)
- **IK** (`ik_solver.cpp` `solve`) : `if (cross > 0) coxa_rad = -coxa_rad` (inverse du Java reconstruit)

Le round-trip IK(FK) est consistant et le résultat matche le robot physique.

### COXA_ATTACH — offset mécanique coxa/leg

`COXA_ATTACH = {-8, 0, +8, -8, 0, +8}` (L1..R3), identique au config-2040.txt de l'app Java.

**Rôle** : offset mécanique entre l'axe du servo coxa et l'axe "radial" de la patte. Affecte :
- `angle_to_pwm` (cas joint=coxa) : `adj = -(angle - COXA_ATTACH[leg])`
- `IKSolver::home_position` (FK depuis angles d'attache mécaniques)

**Astuce** : pour commander un servo coxa au mid PWM exact (ex : pose statique), utiliser
`coxa_software = COXA_ATTACH[leg]` → `adj = 0` → `PWM = mid`.

### Convention foot.z en body frame

Dans notre code, `foot_targets_[i]` est en repère corps. Le `body_lift` d'un mode est encodé dans
`foot.z` plutôt que de modéliser une translation body séparée :

```
foot.z (body frame) = LEG_SITTING_Z - body_lift = -40 - body_lift
```

Exemples :
- STANDARD (body_lift=40)  → foot.z = -80  → corps ~70mm au-dessus du sol
- OFFROAD  (body_lift=60)  → foot.z = -100 → corps ~90mm
- BLOCK    (body_lift=-40) → foot.z = 0    → corps au sol

`solve_and_send()` passe `foot_targets_[i]` directement à l'IK (pas de soustraction de `body_pose_.z`).

### Queue de transitions de pose

`WalkEngine` maintient une `std::deque<PoseStep>` (cf. `include/walk_engine.h`) qui permet d'enchaîner
des transitions lerp linéaires (wall-clock, comme `p3.a.l()`). API publique :

- `queue_pose_transition(target_feet, target_body_z, duration_ms)` — lerp foot_targets vers target
- `queue_body_z_transition(target_body_z, duration_ms)` — translation Z seul (feet figés)
- `enter_block(...)` / `exit_block(...)` — séquence 2 phases block
- `apply_mode_smooth(...)` — changement de mode smoothe

Pendant qu'une transition est en queue, `process_transition()` traite le front de queue dans
`tick()` ~142Hz avant toute logique walk, et l'input walk est ignoré.

**Découpage** : les définitions de ces méthodes (queue_*, enter/exit_block, apply_mode_*,
go_home/sit/bounce/jump) vivent dans `src/walk_engine_transitions.cpp` (scindé de
`walk_engine.cpp` pour la lisibilité — toutes restent membres de `WalkEngine`).
`process_transition()` et `solve_and_send()` restent dans `walk_engine.cpp` (cœur tick).

**Invariants (à respecter pour toute nouvelle transition / mode)** — documentés en tête de
`walk_engine_transitions.cpp` :
1. **`foot_targets_` reflète TOUJOURS la pose réelle** des pieds (repère corps). Garanti même
   après une pose verrouillée : `process_transition` rafraîchit `foot_targets_ = FK(locked_angles_)`
   au moment du lock. Sans ça il restait figé à la pose d'avant le lock → toute transition suivante
   (go_home, exit_block, apply_mode_quad_*) partait d'une fausse pose (= le snap du stand, glitch
   exit_block). C'est le fix racine du footgun.
2. **`pose_locked_`** (sit/block) : tant que true, `solve_and_send` sort `locked_angles_` et ignore
   l'IK/`foot_targets_`. Pour reprendre le contrôle IK il faut le repasser à false AVANT de queuer.
3. **Symétrie sit↔stand & block** : les SORTIES (stand, exit_block) sont faites en **record+replay**
   (cf. ci-dessous), pas en hand-tuning de phases.

### Record + replay des transitions (sortie = entrée inversée)

Rendre une SORTIE (lever sit→stand, block→mode) aussi fluide que son ENTRÉE (réglée smooth) était
un calvaire en hand-tuning (sit et go_home ont des mécanismes asymétriques). Solution générique :

- pendant l'ENTRÉE (`sit`, `enter_block`), `tick()` **enregistre** `last_angles_` à chaque tick dans
  un buffer (`record_dst_` → `sit_record_` / `block_record_`) ;
- pour la SORTIE (`go_home` depuis sit, `exit_block`), on **rejoue ce buffer INVERSÉ** frame par
  frame (`replay_active_`, bypass IK) → trajectoire exactement inversée = aussi smooth que l'entrée.

Fin du replay : `foot_targets_ = FK(buffer.front())` (la pose d'où l'entrée est partie) → l'IK
reprend proprement. Ce n'est PAS une simulation physique : c'est la trajectoire d'angles réellement
jouée à l'entrée, rejouée à l'envers. Validé robot pour sit↔stand et standard↔block (2026-06-22).
Garde-fou : `record_dst_` désarmé quand le buffer enregistré est non vide (évite une course au push).

### Logique tick() : toujours IK+SET, phase gateée (port runGait Java)

`tick()` est restructuré pour matcher `GaitThread.runGait()` (chica_java/.../GaitThread.java) :

```
tick(dt) under mutex_:
  if not sending_active_ : return

  # Filtre passe-bas 5%/tick sur l'input joystick (port etape 1, G2)
  # → port exact de m.f(v, vTarget, 0.05) z0/e case 0 Java.
  # Time constant ~140ms a 142Hz : accel/decel smoothes au lieu de sauts.
  filtered_input_ += (input_ - filtered_input_) * INPUT_FILTER_ALPHA  # 0.05

  if process_transition() : solve_and_send() ; return

  # vel_mag depuis input FILTRE (smooth)
  jx,jy,jr = deadzone(filtered_input_)
  vel_mag  = length(jx,jy,jr)

  # user_pressing depuis input RAW (pour gate allow_new_lifts ci-dessous)
  user_pressing = any(|input_.x|, |input_.y|, |input_.rotation| > DEADZONE)

  has_input    = vel_mag > 0
  any_swinging = any(swing_active_)

  # Plancher vel_mag pendant les swings en cours : si le filtre descend sous
  # 0.15 mais qu'il reste des pattes en l'air, on maintient un mini pour que
  # la phase avance et que l'atterrissage termine proprement.
  if any_swinging and vel_mag < 0.15:
      vel_mag = 0.15

  # Avance de phase uniquement si utile (sinon pas de "marche sur place" idle)
  if has_input or any_swinging:
      gait_.update(dt * speed_mult_, vel_mag)
      # allow_new_lifts depuis RAW : au release, pas de liftoffs fantomes
      # pendant la decay du filtre (sinon "marching in place")
      compute_foot_positions(dt, allow_new_lifts=user_pressing)

  # IK + MAJ last_pulses_ A CHAQUE TICK (meme en idle, pose figee)
  # → refresh continu des commandes PWM, empeche les femurs de saguer
  solve_all_legs_update_last_pulses()

  send_to_servos()
```

**Points-clés** :

- `sending_active_` toujours requis pour envoyer. Torque seul ne démarre PAS l'envoi.
- **Filtre vélocité 5%/tick** (étape 1 — `INPUT_FILTER_ALPHA=0.05`, time constant
  ~140ms à 142Hz) appliqué AVANT `process_transition` pour qu'il continue à
  decay même pendant une transition. `filtered_input_` reset dans `stop_sending()`.
- `compute_foot_positions(dt, allow_new_lifts=false)` bloque les NOUVEAUX liftoffs
  quand le joystick est physiquement relâché (gate sur input RAW, pas filtré).
  Les pattes en vol au moment du release complètent leur atterrissage : la phase
  continue d'avancer tant qu'une swing existe (`vel_mag` plancher 0.15 maintient
  le gait vivant), mais aucune nouvelle patte ne décolle — évite le "marching
  in place" qu'on aurait eu sinon avec le filtre qui maintient `vel_mag > 0`
  pendant ~140ms post-release.
- **Recalcul IK à chaque tick** même en idle : garantit que `last_pulses_` est
  réécrit en permanence, ce qui réasserte le signal PWM au firmware à 142Hz.
  Sans ça, les femurs (seul joint portant la charge gravitaire) peuvent
  perdre leur maintien après ~2s sous charge statique.

### Cache capteurs et GET rotatif dans loop()

`WalkEngine::loop()` fait SET + GET interleaved dans le même thread :

```
each tick (~7ms):
  tick(dt)                     # calcule + SET 18 servos
  if tick_count % 2 == 0:
      case sensor_rotor:
        0: latest_sensors_.touch    ← read_touch_sensors()   # reg 18-23
        1: latest_sensors_.voltage  ← read_power_sensors()   # reg 24-25
        (sensor_rotor alterne 0↔1 ; pas de lecture reg 0-17)
```

API publique `get_latest_sensors() → SensorSnapshot` :
- voltage, current, touch[6] : alimentés par le GET rotatif
- servo_positions[18] : copiés depuis `last_pulses_` (on n'interroge pas le
  firmware — cf. section "Architecture des modes de communication")

Le thread telemetry de `main.cpp` lit ce cache à 10Hz pour broadcaster via TCP
(ne fait aucune IO série). C'est un vrai changement par rapport à la version
précédente qui avait un `sensor_thread` indépendant faisant 3 GETs séquentiels,
ce qui créait des gaps de 150ms sur le write_mutex.

### Pose curl du mode block (déviation du Java)

Le Java fait `(coxa=0, femur=90°, tibia=90°)` pour toutes les pattes → éventail hexagonal.
On s'écarte de ça pour obtenir **pattes gauches parallèles entre elles (pointent en -X), pattes
droites parallèles (pointent en +X)**, ce qui est plus esthétique visuellement.

Formule (dans `enter_block()` de `walk_engine.cpp`) :
```cpp
target = right_side ? 0° : 180°
coxa = hip_angle - target   // en degrés
if (right_side) coxa = -coxa
```

Résultat : `L1=-52.9° L2=0° L3=+52.9°  R1=-52.9° R2=0° R3=+52.9°`.

Femur et tibia sont tunables via 2 constantes dans `include/walk_engine.h` :
```cpp
static constexpr double BLOCK_CURL_FEMUR_DEG = 170.0;  // past vertical, clamp etendu +250 PWM
static constexpr double BLOCK_CURL_TIBIA_DEG = 15.0;   // tibia replie (interior ~30°)
```

### Clamp PWM étendu (`clamp_margin`) pour poses statiques

`IKSolver::angle_to_pwm(leg, joint, angle, clamp_margin=0)` accepte un paramètre qui **étend la plage
PWM autorisée au-delà des cal_a/cal_b ODS**. Safe guard hard limit `[500, 2500]` toujours actif.

Usage actuel dans `WalkEngine::solve_and_send()` :
```cpp
const int clamp_margin = block_active_ ? 250 : 0;
```

Seul le **block** autorise un dépassement de la calib (±250 unités PWM par défaut). Stand, walk et
autres modes utilisent le clamp strict aux cal_a/cal_b ODS pour la sécurité dynamique.

Augmenter la marge (jusqu'à ~520) donne accès au max physique du servo (~128° femur software pour L1)
sans sortir du range safe [500, 2500].

### Initialisation de `home_positions_`

Au constructeur, `home_positions_` est initialisé via
`IKSolver::compute_radial_feet(220, -80, 55, 1.15)` (= standard radial à body_lift=40), **pas**
via `home_position()` (qui faisait FK des angles d'attache mécaniques et donnait un z anormal).

`go_home()` remet `foot_targets_ = home_positions_` et ne touche plus `body_pose_.z` (qui
n'est plus utilisé dans l'IK).

### Pose corps appliquée aux pieds (`apply_body_transform`) + body oscillation

_Câblé + itéré sur robot 2026-06-22 : fix d'axes, routage stick droit (steering/keep),
oscillation OFF sur standard. Reste à tuner : vitesse de rotation sur place, amplitude oscillation
sur les modes terrain._

**Avant** : `body_pose_` (set par `setrotate`/`setdive`/`setxy` = stick droit) était stocké mais
**jamais appliqué** — `apply_body_transform` était un stub `return foot_world`. Le stick droit ne
faisait rien et la body oscillation aurait été sans effet.

**Maintenant** : `apply_body_transform(foot, roll, pitch, yaw, tx, ty)` applique **l'inverse** de
la pose corps à chaque foot_target avant l'IK :

```
foot_ik = R^T · (foot − T)     // R = rotated_euler(roll,pitch,yaw), T = (tx, ty, 0)
```

C'est l'inverse parce qu'on **incline/translate le corps pendant que les pieds restent plantés** :
un pied planté au monde a pour coordonnées corps `R^T·(monde − T)`. Appelé aux 2 sites IK
(`tick()` pour la marche/idle, `solve_and_send()` pour les transitions). `R^T` = nouveau
`Vec3D::rotated_euler_inv` (transposée de `rotated_euler`).

Points clés :
- **Unités** : `body_pose_.roll/pitch/yaw` sont des valeurs de stick **normalisées [-1,1]** (la
  manette/joystick envoient l'axe brut deadzoné, pas des radians malgré le commentaire du struct),
  converties en radians via `MAX_BODY_ROLL/PITCH/YAW_DEG` (18-22°, conservateurs, tunables dans
  `walk_engine.h`). Renverser un axe = passer son max en négatif.
- **Z exclu** du transform : la hauteur corps vit dans `foot.z` (cf. "Convention foot.z en body
  frame"). Inclure `tz` double-comptabiliserait la translation Z des transitions (bounce/jump/mode).
- **No-op si pose nulle** : `R=I, T=0` → renvoie `foot` inchangé. Aucune régression sur stand/walk
  quand le corps n'est pas commandé (vérifié par `test_body_transform`).
- ⚠️ **REMAP D'AXES (fix validé robot)** : les params `(rx, ry, rz)` de `rotated_euler` ne sont PAS
  `(roll, pitch, yaw)` malgré les noms. Par le calcul de la matrice (X=droite, Y=avant, Z=haut) :
  `rx`→rotation Z=**yaw** (tourner sur soi), `ry`→Y=**roll** (pencher), `rz`→X=**pitch** (haut/bas).
  `apply_body_transform` envoie donc `rotated_euler_inv(rx=yaw, ry=roll, rz=pitch)`. Avant ce fix,
  le yaw partait dans `rz` → "tourner" produisait un "regarder haut/bas" et l'axe horizontal du
  stick pilotait du vertical (bug constaté puis corrigé sur robot).

### Routage du stick droit (validé robot 2026-06-22)

`set_body_rotate` (stick droit X) et `set_body_dive` (stick droit Y) sont routés selon le contexte
plutôt que d'écrire aveuglément `body_pose_` :

| Contexte | Stick droit X | Stick droit Y (pitch/roll) |
|----------|---------------|----------------------------|
| **standard / race / …** (hors keep) | **STEERING** : `input_.rotation = -yaw` → tourne sur soi à l'arrêt (demi-tour en steppant), courbe en marche | **ignoré** (corps reste droit) |
| **keep** (observation, pattes figées) | orientation corps (`body_pose_.yaw`, viser) | **actif** (regarder haut/bas/pencher) |

- Le steering est en **signe inversé** (`-yaw`) : stick à droite → tourne à droite (validé robot ;
  en marche ARRIÈRE ça paraît inversé = "marche arrière de voiture", normal).
- Lever/pencher le corps est **réservé à keep** = mode observation statique (pour viser une future
  caméra). En sortie de keep, `toggle_keep` remet `pitch/roll/yaw` à 0 (pas de tilt résiduel).
- Décision user : "tourner" = vrai déplacement sur soi, pas un twist 22° du corps. Le body yaw
  "viser" ne sert qu'en keep. Testé par `test_body_transform` (routing + turn-in-place + signe).

⚠️ **Trois pièges de ce routage** (tous constatés sur robot puis corrigés — chacun couvert par un
test de non-régression dans `test_body_transform`). Racine commune : le stick droit est devenu un
**input de MARCHE** hors keep, il doit donc suivre *tout* le protocole des inputs de marche, pas
seulement écrire une valeur.

1. **Relâchement** — les clients (`controller/gamepad.py::update_body`, pad body GUI) n'envoient
   **jamais** `setrotate:0` : ils envoient `setclear`. `clear_body()` doit donc remettre
   `input_.rotation` à 0, sinon le robot **tourne en boucle** après le relâchement.
2. **Ré-appui** — `set_body_rotate` doit appeler `handle_idle_to_active_transition()` au front
   idle→actif (comme `set_walk_input`/`set_rotation`), qui snappe le filtre ET fige les pattes au
   sol (`stance_frozen_`). Sans ça, `filtered_input_` est retombé à ~0 et `compute_stance_position`
   ramène aussitôt les pieds vers home → **"les moteurs repassent en position 0 avant de repartir"**.
3. **Sync GUI** — la télémétrie `INPUT=wx,wy,wr,by,bp` alimente le joystick virtuel. `by/bp`
   exposaient `body_pose_.yaw/pitch`, désormais forcés à 0 hors keep → **pad figé au centre**. Le
   snapshot expose donc maintenant le stick droit **brut** (`body_input_yaw_/pitch_`, champs
   d'affichage qui ne pilotent rien). Corollaire : pour tester la pose corps réelle, lire
   `get_state().body` (ce qui va à l'IK), et non `current_inputs()` (miroir GUI).

**Body oscillation** (`include/body_oscillation.h` + `src/body_oscillation.cpp`, port de
`WalkGait.computeBodyOscillation`) : fonction **pure** `compute(mode, phase, scale, foot_targets)
→ OscOutput{tx,ty,tz,pitch,roll,yaw}` avec 8 modes (translations mm + rotations degrés). Câblée
dans `tick()` :
- s'**ajoute à la pose corps manuelle** pour former une pose effective **transitoire** (jamais
  réécrite dans `body_pose_` → pas d'accumulation/dérive) ;
- **uniquement pendant la marche** (gate `has_input || any_swinging`), indexée sur
  `gait_.cycle_position()` ;
- scalée par `anim_factor_ * OSC_AMPLITUDE_GAIN` : l'`anim_factor` du mode (intention relative) ×
  un gain **global** (`OSC_AMPLITUDE_GAIN=0.15` dans `walk_engine.h`) qui dégonfle les amplitudes
  Java (60-90mm), **beaucoup trop fortes** pour notre robot (à 1.0 il "danse" sur place au lieu
  d'avancer — constaté robot) ;
- pattern choisi par `osc_mode_` = `ModeParams::anim_mode`, threadé via
  `apply_mode_smooth`/`apply_mode_quad_entry`/`apply_mode_quad_exit`.

**Oscillation OFF par défaut sur STANDARD/CUSTOM** (`anim_factor=0`, décision user 2026-06-22) :
l'utilisateur (qui a connu l'app Java) confirme que le standard marche **plus propre sans**
balancement, et aucune preuve dans le bytecode que le standard l'activait. L'oscillation est
purement cosmétique et gêne légèrement la foulée → on la réserve aux modes "terrain" (OFFROAD
garde `anim_factor=1`, gait wave). Réactiver un mode = remettre son `anim_factor > 0` dans
`mode_manager.cpp` (+ tuner `OSC_AMPLITUDE_GAIN`).

Mapping mode→`anim_mode` (STANDARD/CUSTOM=1, OFFROAD=4, RACE/QUAD/BLOCK=0) = **hypothèse** (le
champ n'a pas été retrouvé en écriture dans le bytecode — cf. PLAN §2.9). Mode 0 ("dynamique"
basé sur le spread Z des pieds) **non reconstruit** → renvoie un offset nul. Déviation assumée :
on applique l'oscillation **brute**, sans le low-pass `j.j/12` du `bodyLean` slot Java (non
reconstruit). Piste si "pop" au démarrage/arrêt de l'oscillation : réintroduire un fondu
d'amplitude par-tick (non fait — standard étant OFF, pas prioritaire).

## Commandes réseau (protocole TCP texte)

Mouvement : `walk1:X,Y` `walk2:X,Y` `walk3:X,Y` `walk15:X,Y` `walk25:X,Y` `walkwave:X,Y` `walkclear`
Corps : `setxy:X,Y` `setvw:V,W` `setxyvw:X,Y,V,W` `setrotate:R` `setdive:P,R` `setzu:Z` `setclear`
Modes : `standard` `race` `offroad` `custom` `quad` `block`
Actions : `torque` `calibpos` `calibrate` `sit` `home` `bounce` `jump` `beep` `level` `autosit` `crab` `keep` `reboot`
Vision : `delta=...` (correction face tracking)
Failsafe : `beat` (battement pilote ≥5 Hz, pas de `ready:1` en réponse — cf. ci-dessous)

Handshake TCP : serveur envoie `ack`, flow control via `ready:X` / `busy:X`, fermeture `bye`.

### Failsafe pilote (PLAN_DEPORT_VIDEO étape 1)

Le client qui envoie une commande de mouvement/pose (`walk*`, `set*` hors
clears, `delta`) devient le **pilote** (dernier émetteur gagne). Deux coupures
automatiques, toutes deux → `walkclear` + `setclear` :

- **déconnexion TCP du pilote**, quelle qu'en soit la cause — les autres
  clients connectés (télémétrie, GUI spectatrice) ne coupent rien ;
- **watchdog de fraîcheur** (`PILOT_TIMEOUT_MS` = 600 ms sans signe de vie,
  vérifié dans la boucle 142 Hz), armé **uniquement** si le pilote s'annonce en
  envoyant des battements `beat` (≥ 5 Hz). Les clients historiques
  (`controller/gamepad.py`, GUI) dédupliquent — stick à fond = plus aucun
  paquet — donc ils ne battent pas et ne sont **jamais** coupés sur la
  fraîcheur (piège 2.6 du plan). Edge-triggered : une seule coupure, le client
  doit renvoyer du mouvement pour redevenir pilote.

Un `beat` d'un client non-pilote est ignoré (il n'arme rien et ne rafraîchit
pas le pilote). Implémentation : `note_pilot_command` / `note_pilot_beat` /
`note_client_disconnect` (`walk_engine.cpp`), ids client monotones et callback
de déconnexion (`tcp_server.cpp`), câblage dans `main.cpp`. Tests :
`tests/test_failsafe.cpp`.

## Constantes du Walk Engine

| Constante | Valeur | Usage |
|-----------|--------|-------|
| UPDATE_RATE_MS | 7 ms | Boucle heartbeat à ~142 Hz (port du thread z0/e Java) |
| DEADZONE | 0.03 | Seuil joystick ignoré |
| INPUT_FILTER_ALPHA | 0.05 | Filtre passe-bas 5%/tick sur l'input joystick (étape 1, port `m.f(.., 0.05)` Java z0/e). Time constant ~140ms à 142Hz. |
| SWING_MARGIN | 0.03 | Marge de phase swing (confirmé Java) |
| LIFT_BLEND | 12.0 | Lissage courbe de levée |
| MAX_REACH | 30.0 | Extension max patte |
| PUSH_FACTOR | 4.0 | Amplification stance |
| SPREAD_FACTOR | 1.5 | Écartement |
| STEP_TIME | 1000.0 ms | Durée de base d'un pas |
| PROGRESS_FACTOR | 0.333 | Progression swing |
| DISTANCE_THRESHOLD | 4900.0 | Distance² max correction |

## GaitConstants (Java: j.*)

```
MAX_VEL: (60, 100, 100) translation, (28, 18, 18) rotation
MAX_BODY_TILT: roll=120°, pitch=90°, yaw=30°
speedFactor = (FEMUR_LEN + 80) / 2 / 80 = 1.0 (par défaut)
bodyOscillation = MAX_BODY_TILT * speedFactor = (120, 90, 30)
phaseSpeed = speedFactor = 1.0
liftScale = mode.stepLift (40mm en STANDARD)
```

## IKSolver — Convention Java (confirmée par RobotState.java)

```
Repère corps : X=droite, Y=avant, Z=haut
Hip positions (rebuildHipPositions) :
  L1(0)=(-63, +83.5, -10)   R1(3)=(+63, +83.5, -10)
  L2(1)=(-81.5, 0, -10)     R2(4)=(+81.5, 0, -10)
  L3(2)=(-63, -83.5, -10)   R3(5)=(+63, -83.5, -10)
```

## RobotConfig — Constantes extraites

```
FEMUR_ATTACH = 35.0°    TIBIA_ATTACH = 68.0°
Timing servos : 2.5, 2.556, 2.0
Timeout : 10.0s
Seuil mouvement : 0.2
Accélération : 2.0
Tension alarme : 7.0V (haute), 6.4V (basse)
```

Angles coxa de base des 6 pattes : L1=-8°, L2=0°, L3=+8°, R1=+8°, R2=0°, R3=-8°

## Seuils d'alerte batterie

| Type | Durée (s) | Warning | Arrêt | Beeps |
|------|-----------|---------|-------|-------|
| Courant | 2 | 8A | 10A | 3 |
| Tension | 2 | 6.4V | 6.0V | 3 |

## Architecture logicielle cible (modules C/C++)

1. **SerialComm** — Communication `/dev/ttyACM0`, envoi/réception commandes texte
2. **ConfigParser** — Lecture `config-2040.txt`, dimensions, mapping servos
3. **Vec3D** — Vecteur 3D avec rotation Euler, interpolation, normalisation
4. **IKSolver** — Cinématique inverse 3-DOF par patte (acos, sqrt, atan2)
5. **GaitEngine** — 7 patterns de marche, gestion phases stance/swing
6. **WalkEngine** — Boucle heartbeat ~142Hz, calcul positions pattes, envoi servos + GET rotatif touch/power
7. **ModeManager** — 6 modes (Standard, Race, Offroad, Custom, Quad, Block)
8. **TCPServer** — Serveur TCP pour recevoir commandes joystick/client
9. **SensorMonitor** — Lecture tension/courant/touch, alarmes, relais
10. **Main** — Orchestration, init, boucle événementielle

## Stack technique prévue

| Couche | Outil / Lib | Rôle |
|--------|-------------|------|
| GUI | PySide6 (Qt6) | Fenêtre principale, panel télémétrie (HUD), affichage vidéo |
| Caméra | GStreamer 1.0 + `rpicam-vid` | H.264 hardware Pi (960×540 @60fps, 6Mbps), fallback OpenCV, variante MJPEG |
| Manette | evdev | Lecture événements Linux depuis manette 8BitDo/DS4 via `/dev/input/` |
| Comm. série | pyserial | UART 115200 baud vers Servo2040 (commandes PWM servo) |
| TUI (tests) | Rich | Interface terminal pour scripts de test |
| Vision | OpenCV (cv2) | Traitement d'image, détection |

### Matériel / Capteurs prévus

- **Manette 8BitDo/DS4** — sticks analogiques, gâchettes (deadman switch R2), boutons
- **Caméra CSI Raspberry Pi** — 960×540 @60fps, H.264 6Mbps
- **Radar HLK-LD2450** — radar mmWave, tracking 3 cibles (position, vitesse, distance), trames binaires
- **IMU LSM6DS3** — accéléromètre + gyroscope 6 axes, calcul roll/pitch/yaw pour stabilisation
- **Module LoRa** — radio longue portée, config via commandes AT (9600 baud)

### Séparation des responsabilités

Le code sera organisé en deux grandes couches distinctes :
- **Couche robot** (C/C++) : IK, gaits, walk engine, communication série Servo2040 — heartbeat ~142Hz
- **Couche interface** (Python/PySide6) : GUI, télémétrie, caméra, manette, radar, LoRa — communique avec la couche robot via IPC ou bindings

## Extensibilité prévue (futur)

- **AI HAT+ 2** : pipelines caméra, détection visage/objets, comportements autonomes (suivre, patrouiller, recharger)
- **Capteur de distance** : ultrason/LiDAR/ToF pour navigation et évitement d'obstacles
- **IMU** (accéléromètre/gyroscope/gravité) : compensation terrain, stabilisation inclinaison, ajustement dynamique position des pieds
- Interface capteurs générique alimentant le walk engine et l'IK

## Interpolation

```c
double lerp(double a, double b, double t) { return a + (b - a) * t; }
```

Utilisée pour le mouvement smooth des pattes pendant la phase swing. La courbe de levée utilise une fonction de lissage (`smoothStep`) pour éviter les discontinuités.

## Contrôleur Manette (Python/evdev)

Fichiers : `controller/gamepad.py` (script principal), `controller/gamepad_mapping.json` (mapping configurable)

### Architecture

Le contrôleur Python lit une manette 8BitDo/DS4 via evdev et envoie les commandes au serveur TCP C++ (port 8888). Il tourne à 50Hz en boucle événementielle non-bloquante avec reconnexion automatique.

### Mapping par défaut (configurable via JSON)

| Contrôle | Input | Commande |
|----------|-------|----------|
| Avancer/reculer | Stick gauche Y | `walk{gait}:X,Y` |
| Gauche/droite | Stick gauche X | `walk{gait}:X,Y` |
| Rotation corps | Stick droit X | `setrotate:R` |
| Inclinaison corps | Stick droit Y | `setdive:P,R` |
| Deadman switch | R2 (analogique) | Robot actif si R2 > seuil |
| Gait tripod | X / Carré (BTN_WEST) | `walk1` |
| Gait wave | Y / Triangle (BTN_NORTH) | `walk2` |
| Gait ripple | B / Rond (BTN_EAST) | `walk3` |
| Gait wave seq. | D-Pad haut | `walkwave` |
| Gait transition | D-Pad bas | `walk15` |
| Mode standard | L1 | `standard` |
| Mode race | R1 | `race` |
| Mode offroad | L3 | `offroad` |
| Mode quad | R3 | `quad` |
| Mode block | D-Pad gauche | `block` |
| Torque toggle | A / Croix (BTN_SOUTH) | `torque` |
| Sit | Select / Share | `sit` |
| Home | Start / Options | `home` |
| Beep | D-Pad droite | `beep` |

### Structure du fichier gamepad_mapping.json

```json
{
    "deadzone": { "left_stick": 0.08, "right_stick": 0.08, "trigger": 0.05 },
    "axes": {
        "nom_action": { "code": "ABS_X", "inverted": false, "threshold": 0.0 }
    },
    "buttons": {
        "nom_action": { "code": "BTN_SOUTH", "command": "torque" }
    },
    "dpad": {
        "nom_action": { "axis": "ABS_HAT0Y", "value": -1, "command": "walkwave" }
    }
}
```

- Les `code` sont des noms d'ecodes evdev (ABS_X, BTN_SOUTH, ABS_HAT0Y, etc.)
- `inverted` inverse l'axe (-1↔+1)
- `threshold` (axes) : seuil d'activation pour les triggers (deadman)
- Le mapping est chargé au démarrage, pas besoin de modifier le code Python

### Deadman switch (sécurité)

Le R2 analogique sert de gâchette de sécurité :
- R2 relâché → le robot ne bouge pas, `walkclear` + `setclear` envoyés
- R2 enfoncé (> seuil 0.3) → les sticks contrôlent le robot
- Le seuil est configurable dans le JSON (`axes.deadman.threshold`)

### Codes evdev de référence (DS4 / 8BitDo)

| Axe | Code evdev | Usage |
|-----|-----------|-------|
| Stick L X | ABS_X (0) | Direction Y (gauche/droite) |
| Stick L Y | ABS_Y (1) | Direction X (avant/arrière) |
| Stick R X | ABS_RX (3) | Rotation corps |
| Stick R Y | ABS_RY (4) | Pitch corps |
| L2 trigger | ABS_Z (2) | - |
| R2 trigger | ABS_RZ (5) | Deadman switch |
| D-Pad X | ABS_HAT0X (16) | Commandes D-Pad |
| D-Pad Y | ABS_HAT0Y (17) | Commandes D-Pad |

| Bouton | Code evdev | Valeur |
|--------|-----------|--------|
| A/Croix | BTN_SOUTH (304) | Torque |
| B/Rond | BTN_EAST (305) | Gait ripple |
| X/Carré | BTN_WEST (308) | Gait tripod |
| Y/Triangle | BTN_NORTH (307) | Gait wave |
| L1 | BTN_TL (310) | Mode standard |
| R1 | BTN_TR (311) | Mode race |
| Select | BTN_SELECT (314) | Sit |
| Start | BTN_START (315) | Home |
| L3 | BTN_THUMBL (317) | Mode offroad |
| R3 | BTN_THUMBR (318) | Mode quad |

### Usage

```bash
# Lister les périphériques
python3 controller/gamepad.py --list

# Lancer avec mapping par défaut
python3 controller/gamepad.py

# Spécifier le device et le serveur
python3 controller/gamepad.py --device /dev/input/event5 --host 192.168.1.100 --port 8888

# Mapping personnalisé
python3 controller/gamepad.py --mapping mon_mapping.json
```

## GUI PySide6 (Qt6)

Fichiers dans `gui/` — application modulaire pour piloter et monitorer l'hexapod.

### Architecture modules

```
gui/
├── app.py                — Point d'entrée, QApplication
├── main_window.py        — Fenêtre principale, orchestration
├── tcp_client.py         — Client TCP asynchrone (QTcpSocket)
├── telemetry_widget.py   — HUD : tension, courant, mode, gait, FPS, connexion
├── hexapod_view.py       — Vue de dessus schématique des 6 pattes
├── control_panel.py      — Boutons modes, gaits, actions, commande manuelle
├── virtual_joystick.py   — 2 joysticks tactiles (walk + body)
├── video_widget.py       — Placeholder caméra (prêt pour GStreamer)
├── log_widget.py         — Log scrollable TX/RX avec timestamps
├── alert_overlay.py      — Alertes visuelles batterie (warning/critical)
└── theme.py              — Thème sombre Catppuccin Mocha, constantes couleurs
```

### Fonctionnalités

| Widget | Rôle |
|--------|------|
| TelemetryWidget | Barre HUD : tension (colorée selon seuils), courant, mode, gait, FPS, état connexion |
| HexapodView | Vue de dessus : corps hexagonal, 6 pattes colorées (vert=sol, rouge=air, gris=désactivée) |
| ControlPanel | 6 boutons modes (exclusifs), 6 boutons gaits (exclusifs), 14 boutons actions, commande manuelle |
| VirtualJoystickWidget | 2 pads tactiles : Walk (direction X,Y) et Body (rotation, pitch), retour à zéro au relâché |
| VideoWidget | Zone 320x180 avec placeholder caméra, prêt pour `set_frame(QImage)` |
| LogWidget | Log HTML coloré (TX bleu, RX vert, ERR rouge, INFO jaune), max 500 lignes |
| AlertOverlay | Bandeau warning (jaune) / critical (rouge clignotant), seuils CLAUDE.md |

### Actions disponibles (boutons)

Tous les boutons de l'app Android originale sont reproduits :

| Bouton | Commande TCP | Description |
|--------|-------------|-------------|
| Torque | `torque` | Toggle couple servos on/off |
| Sit | `sit` | Position assise |
| Home | `home` | Position de repos |
| Calibrate | `calibrate` | Calibration servos |
| CalibPos | `calibpos` | Position de calibration |
| Level | `level` | Mise à niveau du corps |
| Bounce | `bounce` | Animation rebond |
| Jump | `jump` | Animation saut |
| Beep | `beep` | Signal sonore |
| AutoSit | `autosit` | Assise automatique |
| Crab | `crab` | Mode crabe (latéral) |
| Keep | `keep` | Maintien de position |
| Camera | `camera` | Toggle caméra/suivi |
| Reboot | `reboot` | Redémarrage robot |

### Joystick virtuel

- **Pad Walk** : glisser pour envoyer `walk{gait}:X,Y` en continu, relâcher → `walkclear`
- **Pad Body** : glisser pour envoyer `setrotate:R` et `setdive:P,0`, relâcher → `setclear`
- Coordonnées normalisées [-1, 1], clampées au cercle, retour au centre automatique

### Client TCP (QTcpSocket)

- Connexion asynchrone, non-bloquante
- Reconnexion automatique toutes les 3s
- Signaux Qt : `connected`, `disconnected`, `message_received(str)`, `command_sent(str)`, `error_occurred(str)`
- Parse automatique des messages status `|V=..|I=..|TOUCH=..|SERVO=..|TORQUE=..|FLAGS=..|`
  (champ `TORQUE=0/1` diffusé par le serveur C++ à 10Hz — la source de vérité
   pour l'état du bouton Torque dans la GUI)

### Thème sombre

Basé sur Catppuccin Mocha. Couleurs nommées dans `theme.py` :
- `COL_GREEN` (#a6e3a1) — valeurs normales, patte au sol
- `COL_RED` (#f38ba8) — alertes critiques, patte en l'air
- `COL_YELLOW` (#f9e2af) — warnings
- `COL_BLUE` (#89b4fa) — accents, titres, sélection
- `COL_SURFACE` (#313244) — fond des widgets
- `COL_DARK` (#181825) — fond du log

### Usage

```bash
# Lancer la GUI
python3 gui/app.py

# Spécifier le serveur
python3 gui/app.py --host 192.168.1.100 --port 8888

# Ou en module
python3 -m gui.app --port 8888
```

### Module Caméra (gui/camera.py)

Capture vidéo via rpicam-vid (CSI) ou OpenCV (USB/fallback), dans un QThread séparé.

#### Pipelines supportés

| Mode | Pipeline | Performance testée |
|------|----------|-------------------|
| H.264 (défaut) | `rpicam-vid --codec h264 --libav-format h264 -o -` → `fdsrc ! h264parse ! avdec_h264 ! videoconvert ! appsink` | 960x540@61fps |
| MJPEG | `rpicam-vid --codec mjpeg -o -` → `fdsrc ! jpegdec ! videoconvert ! appsink` | 960x540@31fps |
| OpenCV | `cv2.VideoCapture(0)` → BGR→RGB → QImage | Variable selon device |
| AUTO | Détecte CSI+rpicam-vid → H.264, sinon OpenCV fallback | — |

#### Architecture

```
CameraThread (QThread)         CameraController (API)
├── frame_ready(QImage)  ←──→  start(mode, w, h, fps)
├── fps_updated(int)           stop()
├── error_occurred(str)        get_current_frame() → QImage  ← pour module vision
├── started_capture(str)       is_active → bool
└── stopped_capture()
```

- Les frames sont émises en `QImage.Format_RGB888`
- `get_current_frame()` est thread-safe (QMutex) pour accès depuis le module vision
- `appsink` configuré avec `max-buffers=2 drop=true` pour éviter la latence
- rpicam-vid lancé en subprocess, fd stdout passé directement à `fdsrc`

#### Paramètres rpicam-vid

```
Résolution : 960x540 (défaut), configurable
Framerate  : 60fps (défaut), configurable
Codec H264 : --codec h264 --inline --libav-format h264
Codec MJPEG: --codec mjpeg -q 85
Timeout    : -t 0 (infini)
```

#### VideoWidget (GUI)

- Bouton **Démarrer/Arrêter** pour toggle le flux
- Bouton **Mode** pour cycler : Auto → H.264 → MJPEG → OpenCV
- **Overlay FPS** en haut à gauche (vert ≥50, jaune ≥25, rouge <25)
- **Barre de status** en bas (description du pipeline actif)
- Placeholder avec icône caméra quand le flux est arrêté
- Le bouton **Camera** du ControlPanel toggle aussi le flux via TCP

### Extensibilité prévue

- **Radar HLK-LD2450** : ajouter un widget radar dans le splitter central
- **IMU** : ajouter un indicateur d'inclinaison 3D
- **Graphiques temps réel** : ajouter des courbes tension/courant avec QChart
- **Vision AI** : utiliser `get_current_frame()` pour alimenter un pipeline de détection (AI HAT+ 2)

## Déploiement Raspberry Pi 5

Fichiers dans `deploy/` — installation automatique sur la RPi5.

### Fichiers

| Fichier | Rôle |
|---------|------|
| `99-servo2040.rules` | Règle udev : crée `/dev/servo2040` au branchement USB |
| `hexapod.sh` | Script de démarrage (compilation auto si nécessaire) |
| `hexapod.service` | Service systemd pour le moteur C++ (~142Hz heartbeat) |
| `hexapod-gui.service` | Unit systemd pour la GUI (disabled par défaut, `Restart=no`) |
| `hexapod-gui.desktop` | Lanceur bureau pour démarrer la GUI manuellement |
| `install.sh` | Script d'installation (udev + systemd + lanceur desktop) |

### Règle udev — Symlink /dev/servo2040

Le Servo2040 (RP2040) est identifié par son VID/PID USB :
- **idVendor** : `2e8a` (Raspberry Pi)
- **idProduct** : `000a` (USB CDC serial)

La règle crée automatiquement `/dev/servo2040` → `/dev/ttyACMx` au branchement.
Le programme C++ utilise `/dev/servo2040` par défaut, avec fallback `--port` configurable.
Sans Servo2040 branché, le programme tourne en **mode simulation**.

### Installation

```bash
# Compiler et installer
cd /home/will/Applications/Hexapod
cmake -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j$(nproc)
sudo ./deploy/install.sh
```

### Commandes systemd

```bash
# Moteur C++ (heartbeat 142Hz + TCP server) — reste en arriere-plan en permanence
sudo systemctl start hexapod
sudo systemctl stop hexapod
sudo systemctl status hexapod
sudo systemctl restart hexapod

# Logs en direct
journalctl -u hexapod -f

# Désactiver le démarrage automatique
sudo systemctl disable hexapod
```

### Lancement de la GUI

La GUI **n'est plus un service auto-demarre**. `install.sh` désactive et arrête
`hexapod-gui.service` (la unit reste fournie pour un usage CLI optionnel), et
dépose un lanceur `hexapod-gui.desktop` sur le bureau + dans le menu Applications.

Raisons :
- Le bouton **EXIT** du control panel doit pouvoir fermer la GUI définitivement.
  Avec un service en `Restart=on-failure` (ancien comportement), systemd la
  respawnait immédiatement → le user croyait que EXIT ne marchait pas.
- La GUI est interactive, pas un daemon — elle a sa place dans la session user.

**Pour lancer** : double-clic sur l'icône "Hexapod GUI" du bureau.
La première fois, le DE (GNOME/KDE/Xfce) peut demander "Trust this launcher".

**Lancement manuel depuis terminal** :
```bash
python3 /home/will/Applications/Hexapod/gui/app.py --port 8888
```

### Variables d'environnement GUI

| Variable | Défaut | Rôle |
|----------|--------|------|
| `HEXAPOD_GUI_NO_GL=1` | activé dans le .service | Remplace la vue 3D OpenGL par un placeholder. À utiliser sur RPi5 quand Qt tombe sur `llvmpipe` (rasterizer software) → bouffe 70%+ CPU et gèle la boucle Qt (joystick virtuel qui ne répond plus). Retirer cette variable quand l'accel GPU V3D sera fonctionnelle. |
| `HEXAPOD_GUI_FULLSCREEN=1` | activé dans le .service | Lance la fenêtre maximisée plein écran |
| `HEXAPOD_GUI_ANIM_MS=33` | 33 | Période du timer d'animation 3D si la vue GL est active |

### Comportement au branchement USB

1. Servo2040 branché → udev crée `/dev/servo2040` → lance `hexapod.service`
2. `hexapod.sh` détecte le symlink → démarre le binaire C++ avec le port série
3. Le serveur TCP écoute sur le port 8888
4. La GUI (lancée manuellement) ou la manette se connectent au serveur TCP

### Architecture des services

```
                 udev (branchement USB)
                   │
                   ▼
            hexapod.service (C++ ~142Hz heartbeat)  ← daemon auto-demarre
              │         │
              ▼         ▼
      /dev/servo2040   TCP :8888
                        │
              ┌─────────┼─────────┐
              ▼         ▼         ▼
        hexapod GUI   gamepad.py  (clients)
        (lancee a la demande
         via lanceur bureau)
```

## Torque et positions (comportement corrigé)

Le torque toggle via control panel contrôle **uniquement le relais** (alimentation
servos). Il ne force pas de position, ne démarre pas l'envoi SET.

Séquence d'utilisation (comme l'app Java originale) :
1. **Torque** → alimente les servos (restent à leur position actuelle)
2. **Stand** → calcule la position debout via IK, active `sending_active_`
3. **Walk** (joystick) → le walk engine prend le relais à ~142Hz
4. **Sit** → position assise (pieds plus bas)
5. **posclear** → arrête l'envoi SET (`sending_active_ = false`)

Le walk engine n'envoie des positions que quand `sending_active_` est true (activé
par stand/sit/walk, coupé par posclear ou `stop_sending()`).

### Initialisation du torque au boot

`main.cpp` force `walk.set_torque_state(false)` juste après `walk.start()` pour
**aligner l'état physique du relais avec le flag interne** (`torque_on_=false` à
la construction). Sinon un `kill -9` précédent sans cleanup laissait le relais
physiquement ON alors que le soft reprenait à OFF — et le premier click "Torque"
du user dans la GUI semblait ne rien faire (il coupait au lieu d'allumer).

### Commandes TCP directes `torque_on` / `torque_off`

Historiquement utilisées par le servo test widget pour contrôler le relais sans
passer par le toggle. Elles appellent maintenant `walk.set_torque_state(bool)`
qui met à jour **à la fois** le flag interne `torque_on_` ET le relais, pour
que `TORQUE=X` dans la télémétrie reste toujours cohérent.

`torque_off` appelle aussi `walk.stop_sending()` en plus, pour stopper le stream
SET 142Hz (logique : servos sans courant, pas la peine de leur parler).

### Exit / shutdown propre

Le walk engine doit **jamais laisser l'hexapod debout** après un arrêt.
Séquence de cleanup dans `main.cpp` lors du shutdown (SIGTERM ou exit normal) :
```cpp
walk.set_torque_state(false);  // relais OFF + flag
walk.stop_sending();            // plus de SET 142Hz
walk.stop();                    // arrête le thread walk
serial.send_relay(false);       // double sécurité (race walk engine)
serial.close();
```
Côté GUI, `_send_shutdown_cleanup()` est appelé depuis `closeEvent` (alt-F4) et
depuis le handler du bouton EXIT. Il envoie `torque_off` + `posclear` via TCP,
puis `QTcpSocket.flush()` + `waitForBytesWritten(200)` avant de quitter pour
s'assurer que les deux commandes sont bien parties.

## Architecture des modes de communication

Port du thread `z0/e` (heartbeat) de l'app Java : UN SEUL thread fait SET + GET
interleaved sur le même mutex série, ce qui évite la contention qui causait
les femurs qui sagent et le bruit à 50Hz décorrelé de la période PWM.

```
┌─ Mode OPERATION (serveur C++ actif) ──────────────────────────────────┐
│ GUI ──TCP──► C++ server ──série──► Servo2040                           │
│               │                                                        │
│               └─ walk engine (1 thread, heartbeat ~142Hz) :            │
│                   ├─ chaque tick    : SET 18 servos (meme quand idle) │
│                   ├─ tick pair      : GET rotatif touch ↔ power       │
│                   │                   (≈24Hz par capteur)              │
│                   └─ cache SensorSnapshot → walk.get_latest_sensors()  │
│                                                                        │
│               ┌─ thread telemetry (10Hz)                               │
│               │    └─ lit le cache, broadcast TCP                     │
│               │       |V=..|I=..|TOUCH=..|SERVO=..|TORQUE=..|FLAGS=..|│
│               │                                                        │
│               └─ relay TCP ← commandes GUI → CommandParser → walk      │
└────────────────────────────────────────────────────────────────────────┘

┌─ Mode TEST SERVOS (série directe OU TCP, bypass C++ si série) ┐
│ GUI ─série directe OU raw_pwm TCP─► Servo2040                  │
│  ├─ envoi PWM interpolé (~142Hz SET, aligne heartbeat Java)    │
│  ├─ lecture touch sensors (10Hz GET reg 18-23, serie only)     │
│  └─ positions 3D émises à chaque _tick (142Hz) depuis          │
│     _current_pwm via signal servo_positions_read, TOUS MODES.  │
│     Single source of truth pour la vue 3D côté test servos.    │
│     (pas de GET reg 0-17 — trop lent, bloquait le write_mutex  │
│      et faisait sager les femurs)                              │
└────────────────────────────────────────────────────────────────┘
```

**Pourquoi les positions servo ne sont plus relues du firmware** : la réponse
GET reg 0-17 est de 39 octets avec un header envoyé byte-par-byte par le
firmware, ce qui bloque le write_mutex ~20-30ms à chaque lecture. À 142Hz,
ça créait des gaps réguliers dans le stream SET servos, et les femurs
(seul joint portant une charge gravitaire) sagaient après ~2s sous charge.
On réutilise donc `last_pulses_` côté C++ et `_current_pwm` côté Python.

Les deux modes ne peuvent PAS tourner en même temps sur le même port série.

### Résilience du lien série — INVARIANT : jamais d'I/O bloquante verrou en main

_Diagnostiqué par backtrace le 2026-08-17, après des semaines de gels inexpliqués._

**Le piège** : le port est ouvert en mode bloquant. Si le Servo2040 reste énuméré
mais cesse de vider son endpoint USB (firmware planté), le tampon du tty se
remplit et `::write()` **ne revient jamais** — y compris pour une trame de 3
octets. Or `read_touch_sensors()` tient `write_mutex_` pendant cet appel.

Cascade observée (trace `gdb`, tous threads en `futex_wait`, 0 tick CPU,
plus aucune télémétrie, `SIGKILL` obligatoire) :

```
walk loop        bloqué dans write()        DÉTIENT write_mutex_
toggle_torque    attend  write_mutex_       DÉTIENT mutex_
télémétrie       attend  mutex_
main/get_state   attend  mutex_
accept_loop      dans accept()   → le client reçoit "ack" puis plus rien
```

Ce n'était **pas** une inversion d'ordre de verrous : la discipline de
verrouillage est correcte partout. C'était une I/O bloquante effectuée verrou en
main, sur un périphérique qui ne répond plus.

**Les deux garde-fous** (`src/serial_comm.cpp`) :

1. `write_all()` fait un `select()` sur la disponibilité en écriture, borné à
   `WRITE_TIMEOUT_MS = 200`. Pas de place dans ce délai → `drop_link()`, le
   descripteur est lâché. Une écriture saine part en microsecondes : ce délai est
   très large face aux 7 ms du tick.
2. `try_reconnect()` (appelé depuis `WalkEngine::loop()`, auto-limité à un essai
   par seconde) rouvre `/dev/servo2040`. Le symlink udev suit automatiquement le
   nouveau `ttyACMx` après ré-énumération, donc un reset ou un rebranchement du
   Servo2040 se répare seul en ~1 s, sans redémarrer le service.

Après reconnexion, le relais est **réaffirmé** depuis `torque_on_` : le Servo2040
redémarre relais coupé, sinon `TORQUE=1` mentirait dans la télémétrie.
Un `close()` volontaire vide `configured_port_` et **désarme** la reconnexion,
pour que la séquence d'arrêt ne rouvre pas le port qu'elle vient de fermer.

**À respecter pour tout nouveau code série** : ne jamais appeler `read`/`write`
sur le port en tenant `mutex_` ou `write_mutex_` sans borne de temps. Reste une
dette connue : `toggle_torque()` / `set_torque_state()` font leur I/O série en
tenant `mutex_` — désormais borné à 200 ms au pire, mais à découpler un jour.

## Test servos (gui/servo_test_widget.py)

- 18 sliders avec **interpolation fluide** (lerp exponentiel entre position cible et courante)
- 4 vitesses (facteurs recalibrés pour matcher l'ancien ressenti à la nouvelle cadence) :
  Lent=0.011, Normal=0.036, Rapide=0.096, Instant=1.0
- **Envoi à ~142Hz via SET binaire** (7ms, aligné sur le heartbeat C++ pour décorreller
  de la période PWM servo 50Hz et éviter le bruit de pulse chopping)
- **Série directe** privilégiée : parle directement au Servo2040, pas de latence TCP
- Lit les touch sensors à 10Hz via GET (registres 18-23 uniquement)
- Positions servo dans la vue 3D : **émises à chaque `_tick()` (142Hz quand actif) depuis
  `_current_pwm`**, quel que soit le mode (TCP ou série directe), via le signal
  `servo_positions_read` branché sur `set_servo_pulses()` dans main_window. Avant, l'émission
  n'avait lieu que depuis `_read_sensors()` en mode série à 10Hz, ce qui faisait que la 3D
  restait figée quand on bougeait les sliders en mode TCP. Pas de GET reg 0-17 —
  cf. section "Architecture des modes de communication" plus haut.
- **Main_window ignore `|SERVO=...|` TCP tant que `servo_test._active=True`** : le test
  widget a l'autorité. Sinon, en mode série, le C++ continue de broadcaster à 10Hz un
  `last_pulses_` figé (posclear a coupé `sending_active_` et le C++ ne voit pas les PWM
  envoyés directement au Servo2040), ce qui écrase les positions du test widget → flicker
  "la patte descend puis remonte" visible dans la 3D.
- Clic sur la piste du slider = saut direct à la position (pas de page step)
- Sweep avec easing sinusoïdal (342 steps à 7ms ≈ 2.4s)

## Vue 3D hexapod OpenGL (gui/hexapod_gl_view.py)

Rendu GPU via **QOpenGLWidget** (OpenGL 3.1, driver Mesa V3D 7.1 sur RPi5).
Utilise le fixed pipeline (glBegin/glEnd) car le driver V3D a des problèmes avec les VAO/shaders dynamiques.

- Corps hexagonal 3D sombre avec éclairage 2 lumières
- 6 pattes articulées : segments orientés en 3D (coxa horizontal, femur monte, tibia descend)
- **Shields bleus** sur les tibias (rendus sans éclairage pour couleurs vives)
- **Blocs servos** sombres aux 3 articulations de chaque patte
- **Touch sensors** : indicateurs teal sous les pieds (rendus sans éclairage)
- **Forward kinematics** : reçoit les 18 PWM réels du firmware, convertit en angles via `pwm_to_angle()`, calcule les positions 3D des joints
- **Caméra orbitale** : clic gauche = rotation, molette = zoom, clic droit = pan vertical
- Grille au sol pour le repérage
- Fond gris foncé pour contraste

Forme des pattes (conforme à servo_orientation.png et yellow2.png) :
```
          genou (femur end, point haut)
         /    \
  coxa--/      \-- pied (au sol)
  (horizontal)  (tibia descend)
```

L'ancien fichier `gui/hexapod_3d_view.py` (QPainter) et `gui/hexapod_view.py` (2D) sont conservés comme fallback.

## Touch sensors (microswitchs)

6 microswitchs branchés sur les pins SENSOR 1-6 du Servo2040 (S0-S5).
Lus via GET binaire (registres 18-23). Les valeurs sont analogiques (ADC via mux), seuil de détection ~50.

L'app Java originale ne lisait **pas** les touch sensors du firmware — elle calculait l'état grounded depuis le gait engine (`grounded[i] = swingFeet[i] == null`). Notre implémentation lit les **vrais** capteurs physiques via GET.

## Layout GUI (gui/main_window.py)

La fenêtre principale s'ouvre en plein écran (showMaximized). Layout horizontal :

```
┌──────────────────────────┬─────────────────────────────┐
│ [Control][Test Servos][Config] │  Telemetrie              │
│──────────────────────────│  Alerte                      │
│                          │─────────────┬───────────────│
│  Contenu de l'onglet     │  Camera     │  3D View (GL) │
│  actif (scrollable)      │  (50%)      │  (50%)        │
│                          │─────────────┴───────────────│
│                          │  Joystick virtuel            │
│                          │─────────────────────────────│
│                          │  Log                         │
└──────────────────────────┴─────────────────────────────┘
```

Onglets à gauche, visualisation à droite. Les boutons "Test Servos" et "Config servos" dans l'onglet Control switchent vers l'onglet correspondant.

### Panel Control

- **Alimentation** : bouton Torque (toggle, checkable — mais l'état affiché est
  poussé par la télémétrie `TORQUE=X` du serveur, pas par l'auto-toggle Qt)
- **Position** : Stand / Sit / CalibPos (exclusifs, décochables en recliquant → envoie `posclear`)
- **Modes** : Standard / Race / Offroad / Custom / Quad / Block (exclusifs)
- **Gaits** : Tripod / Wave / Ripple / Walk15 / Walk25 / WaveSeq (exclusifs)
- **Actions** : Home, Calibrate, Level, Bounce, Jump, Beep, etc. (ponctuels)
- **Settings** : bouton Config servos → switch vers l'onglet Config
- **EXIT** (bas gauche, rouge) : envoie `torque_off` + `posclear` via TCP,
  flush le socket, puis `QApplication.quit()`. Garantit que l'hexapod ne
  reste pas debout après fermeture de la GUI (peu importe comment elle se
  termine — bouton EXIT, alt-F4, kill). Même cleanup dans `closeEvent`.

### Sync du bouton Torque (source de vérité = serveur C++)

Le bouton Torque est `checkable=True` mais son état visuel n'est PAS dirigé
par le clic local. Flow :
1. User clique → Qt auto-toggle la case (comportement défaut)
2. `_on_torque()` annule immédiatement ce toggle (`setChecked(not checked)`)
3. La commande `"torque"` part via TCP
4. Le serveur C++ exécute `walk.toggle_torque()`, le flag `torque_on_` change
5. Le thread télémétrie broadcast `TORQUE=X` au prochain cycle (10Hz)
6. `main_window` parse `TORQUE=X` → `control.set_torque(on)` → le bouton se
   coche/décoche pour refléter l'état réel du serveur

Avantage : pas de désync si le relais est basculé par un autre chemin (servo
test widget, reconnect TCP après un restart service, cleanup au boot).

## Configuration servos (gui/servo_config_widget.py)

Onglet Config dans le panel gauche. Grille 6 pattes × 3 joints × 2 valeurs (cal_a, cal_b) éditables + mid calculé automatiquement.

- **Charger** : relit `servo_calibration.json`
- **Défaut** : restaure les valeurs hardcodées
- **Sauvegarder** : écrit `servo_calibration.json` à la racine du projet

Le fichier JSON pourra être lu par le C++ au démarrage pour configurer les calibrations sans recompiler.

## Caméra (gui/camera.py, gui/video_widget.py)

Le flux caméra s'affiche dans le widget vidéo intégré à la GUI (pas de fenêtre séparée).
`rpicam-vid` est lancé avec `--nopreview` pour empêcher la fenêtre de preview native.

- Résolution par défaut : **1080×1080 (carré)** — compromis qualité/performance sur RPi5
- Modes : H.264 (hardware, rapide), MJPEG (faible latence), OpenCV (fallback)
- Bouton **FPV Mode** (désactivé tant que caméra inactive) — à implémenter pour vue immersive
- Placeholder "Caméra arrêtée" s'affiche quand la caméra est stoppée

## Capteurs courant + tension

Lus via GET binaire (registres 24-25) par le walk engine dans le GET rotatif
interleaved (~24Hz par type — cf. section "Cache capteurs et GET rotatif").
Le thread telemetry lit ensuite le cache à 10Hz pour broadcast TCP.

- Courant raw (reg 24) : ~512 = 0A (ACS712 bidirectionnel), sensibilité ~0.04 A/count
- Tension raw (reg 25) : 2184 ≈ 7.4V batterie LiPo 2S, coefficient 0.00339 V/count

**Rôle purement indicatif** : affichés dans la barre overlay de la 3D view + alerte badge triangle.
Aucune action automatique (pas de sit auto sur tension critique — le robot reste contrôlable).

## Thème GUI (gui/theme.py)

Style futuriste inspiré Artemis II mission tracker :

**Palette :**
- Fond : `#0a1129` (navy profond)
- Cadres : `#060c18` (presque noir, plus sombre que fond onglet)
- Onglet pane : `#0d1828` (navy moyen)
- Boutons non sélectionnés : `#0d1828` avec bordure cyan sombre
- Boutons sélectionnés : cyan primary `#00d4ff` avec texte foncé
- **Primary** : `#00d4ff` (cyan vif — titres, boutons sélectionnés, bordures accent)
- **Accent** : `#c88a3a` (orange doré — hover splitters)
- Vert OK : `#4eff8f` (mint Artemis)
- Rouge alerte : `#ff4d6d`, Jaune warning : `#ffd166`

**Polices custom** (dans `gui/fonts/`) chargées au démarrage via `QFontDatabase` :
- **Chakra Petch** (Regular/Medium/SemiBold/Bold) — interface principale
- **Share Tech Mono** — valeurs numériques (V, I, FPS, PWM)
- **Orbitron**, **Rajdhani** — disponibles pour usages futurs

**Icônes SVG** (dans `gui/icons/`) référencées par chemin absolu :
- `chevron_down.svg` / `chevron_up.svg` — QComboBox
- `check.svg` — QCheckBox cochée

**Détails de style :**
- Cadres : coins arrondis 10px, dégradé subtil `#162143 → #0f1832`, titre intégré en primary
- Boutons : coins 6px, UPPERCASE, letter-spacing 1px, bordure cyan qui s'illumine au hover
- Onglets : pane coin top-left à 0° pour raccord propre avec l'onglet Control sélectionné
- Splitters transparents, teal/orange au hover uniquement
- Sliders : dégradé symétrique cyan→orange→cyan, handle cyan plein avec bordure couleur cadre
- ComboBox : `combobox-popup: 0` (dropdown classique sous le select)
- Stylesheet appliqué au niveau **QApplication** (pas MainWindow) pour que les popups héritent

## Comportement servo test vs walk engine

Exclusion mutuelle pour éviter le tremblement (double envoi de positions) :

- Servo test widget : flag `_active` (commence à `False` au démarrage)
- **Active** quand l'utilisateur touche un slider ou un bouton action
- **Désactive** :
  - Bouton "Désactiver" orange en haut du test servos
  - Switch d'onglet hors de Test Servos (auto-deactivate dans `_on_tab_changed`)
  - Action Stand/Sit/Walk/mode depuis Control panel (via `_send_command`)
- Signal `activated` → envoie `posclear` au walk engine qui stoppe son envoi SET ~142Hz

## Rappels importants

- Le firmware Servo2040 reste **inchangé** (flasher `chica-servo2040_release.uf2` via BOOTSEL)
- Le protocole firmware est **binaire** (SET 0xD3, GET 0xC7), pas ASCII
- Le cycle walk engine tourne à **~142 Hz** (sleep 7ms entre updates — port du heartbeat Java)
- IK + `last_pulses_` sont recalculés à CHAQUE tick quand `sending_active_` (pas de gate sur has_input)
- Avance de phase gatée sur `has_input OR any_swinging` pour éviter la marche sur place en idle
- `compute_foot_positions(dt, allow_new_lifts)` : `allow_new_lifts=false` quand joystick relâché → laisse finir les swings sans en démarrer de nouveaux
- GET rotatif touch↔power tous les 2 ticks (24Hz par capteur), dans le MÊME thread que les SET pour éviter la contention write_mutex
- Pas de GET reg 0-17 : trop lent (39 octets + header byte-par-byte), bloque le write_mutex, fait saguer les femurs. `servo_positions` dans le snapshot vient de `last_pulses_`.
- Telemetry TCP broadcast `|V|I|TOUCH|SERVO|TORQUE|FLAGS|` à 10Hz, source de vérité pour l'état GUI (bouton Torque synchronisé via `TORQUE=0/1`)
- Cleanup shutdown : `main.cpp` force relay OFF + stop_sending avant `serial.close()` → l'hexapod ne reste jamais debout après un `systemctl stop` ou un exit/kill
- GUI lancée à la demande via lanceur desktop (`deploy/hexapod-gui.desktop`) — pas de service auto-démarré, bouton EXIT ferme vraiment l'appli
- `HEXAPOD_GUI_NO_GL=1` force-désactive la vue 3D OpenGL (fallback llvmpipe trop lourd sur RPi5 sans accel V3D exposée à Qt)
- **Jamais d'I/O série bloquante en tenant un verrou du moteur** : un Servo2040 planté mais toujours énuméré fait bloquer `::write()` indéfiniment et gèle TOUT le moteur (cf. « Résilience du lien série »). Toute écriture passe par `write_all()`, borné à 200 ms.
- Le flux caméra est **auto-réparant** : si `nvargus-daemon` meurt ou redémarre
  sous le pipeline, `try_pull_sample` rend `None` indéfiniment **sans erreur ni
  message de bus** — le flux paraît vivant mais sert la dernière image en boucle
  (constaté 2026-08-22 : 80 images reçues, une seule distincte). Passé
  `STALL_TIMEOUT_S` (5 s) sans image, `gui/camera.py` repasse le pipeline
  NULL → PLAYING. Même règle que le lien série.
- Le lien série est **auto-réparant** : reset ou rebranchement du Servo2040 → `try_reconnect()` rouvre `/dev/servo2040` en ~1s, sans `systemctl restart`
- Les angles servo sont convertis en µs PWM avant envoi
- Valider `isfinite()` sur tous les angles IK avant envoi
- Le firmware n'a **pas de watchdog** : si la RPi5 plante, les servos restent à leur dernière position (raison de plus pour couper le relais au shutdown propre)
- Les 6 LEDs WS2812 du Servo2040 sont utilisables pour le diagnostic
- Le miroir gauche/droite (`if (right) raw = -raw`) vient de l'app Java originale et est reproduit fidèlement
