# Plan refactor modes & gaits — état complet pour reprise

> **Pourquoi ce fichier** : analyse Java + plan de refactor des modes de déplacement
> et gaits, en cours d'implémentation. Migration matérielle prévue **RPi5 → NVIDIA
> Jetson Orin Nano Super**, donc tout ce qui suit doit être suffisant pour reprendre
> le travail sur la nouvelle plateforme sans avoir à refaire l'analyse jadx.

---

## ⚡ Addendum — état au 2026-06-22 (la table d'étapes plus bas est partiellement périmée)

Travaux faits depuis la dernière révision du plan (sur Jetson, robot branché) :
- **Étape 2 (pilotage manette DS4)** : ✅ fait (cf. commits manette de juin + `controller/gamepad.py`).
- **Refactor** : `walk_engine.cpp` scindé en `walk_engine.cpp` (cœur) + `walk_engine_transitions.cpp`.
- **Durcissement transitions** : fix racine du footgun `foot_targets_` périmé après un lock
  (process_transition rafraîchit `foot_targets_ = FK(locked_angles_)`) — fiabilise stand/exit_block/quad.
- **Record + replay** (nouveau mécanisme, remplace le hand-tuning des sorties) : les SORTIES
  (sit→stand, block→mode) rejouent l'ENTRÉE enregistrée à l'envers → aussi smooth que l'entrée.
  ✅ validé robot pour **sit↔stand** et **standard↔block**. Voir CLAUDE.md « Record + replay ».
  → rend l'**étape 4 (polish mode change G5/G6)** largement caduque pour le ressenti des transitions.
- **Modes** : transitions de mode validées en software (block aussi en physique) ; quad/offroad/race
  restent à valider physiquement.
- **Calib JSON C++** (hors plan modes mais livré) : chargement au boot + hot-reload `reloadcalib`.

Reste prioritaire : **body oscillation** (étapes 5-6, `anim_factor` câblé), validation physique
quad/offroad + auto-stand (étape 1.9), collision avoidance (étape 7), actions crab/keep.

### Addendum 2026-06-22 (suite) — Body transform + body oscillation câblés (étapes 5-6, G1)

Fait dans cette session :
- **Étape 1 du chantier oscillation — `body_pose_` → pieds** (prérequis qui débloque aussi le
  stick droit) : `apply_body_transform` n'est plus un stub. Il applique **l'inverse** de la pose
  corps aux foot_targets avant l'IK : `foot_ik = R^T·(foot − T)` (le corps s'incline/translate,
  les pieds restent plantés). Rotation depuis `body_pose_.roll/pitch/yaw` qui sont des valeurs
  de **stick normalisées [-1,1]** (pas des radians — cf. controller/gamepad.py) → converties via
  `MAX_BODY_*_DEG` (18-22°, conservateurs). Translation XY en mm. **Z exclu** du transform pour
  ne pas double-compter la convention `foot.z` (hauteur corps). Appliqué aux 2 sites IK
  (`tick()` + `solve_and_send`). Nouveau `Vec3D::rotated_euler_inv` (= transposée de la matrice
  `rotated_euler`) + tests.
- **Étapes 5+6 — BodyOscillation::compute (8 modes)** : nouveau module pur
  `include/body_oscillation.h` + `src/body_oscillation.cpp` (port `WalkGait.computeBodyOscillation`).
  Câblé dans `tick()` : l'oscillation s'**ajoute à la pose corps manuelle** (transitoire, jamais
  réécrite dans `body_pose_` → pas de dérive), uniquement pendant la marche (`has_input ||
  any_swinging`), indexée sur `gait_.cycle_position()`, scalée par `anim_factor_` du mode.
  `anim_mode` ajouté à `ModeParams` + threadé via `apply_mode_smooth`/`apply_mode_quad_*`.
- **Tests** : `test_body_oscillation` (fonction pure : signes/amplitudes/zero-mean), `test_body_transform`
  (intégration : pose nulle = identité, yaw/dive changent les PWM, PWM in-range), `rotated_euler_inv`
  dans `test_vec3d`. Build Release vert (11/11). (Au passage : `test_mode_manager` avait un champ
  périmé `speed_mult`→`speed_factor`, corrigé — il était vacuous en Release à cause de NDEBUG.)
- **À valider/tuner sur robot** : (1) sens des axes du stick droit (matrice `rotated_euler`
  non-standard : roll→Z, pitch→Y, yaw→X) + max-angles ; (2) amplitudes oscillation — les
  **translations 60-90mm** sont probablement trop fortes (baisser `anim_factor` ou les
  multiplicateurs) ; (3) le mapping mode→`anim_mode` (STANDARD=1, OFFROAD=4, autres=0) reste une
  **hypothèse** (cf. §2.9). Mode 0 ("dynamique" Java) = neutre (non reconstruit).

> ⚠️ Déviation assumée vs Java : on applique l'oscillation **brute** (pas le low-pass `j.j/12`
> du `bodyLean` slot Java, non entièrement reconstruit). Conforme à la pseudo-code de l'étape 5.
> Si trop "nerveux" sur robot, réintroduire un blend par-tick.

---

## 0. Contexte hardware & ce qui change avec l'Orin Nano

Le code C++ (walk engine, IK, gait, mode manager, TCP) et la GUI Python (PySide6) sont
**plateforme-agnostiques** modulo quelques détails. L'analyse des modes/gaits ci-dessous
s'applique tel quel.

### Ce qui carry-over directement (pas de portage)
- `src/` et `include/` C++ — pure cinématique, série, TCP. Aucun appel RPi-spécifique.
- `gui/` Python PySide6 — Qt fonctionne identiquement sur Orin.
- `controller/gamepad.py` — evdev fonctionne sur tout Linux.
- `chica-servo2040_release.uf2` — firmware Pico/Servo2040 inchangé.
- Protocole binaire série (SET 0xD3 / GET 0xC7) — inchangé.
- `tests/` — unit tests C++ portables.

### Ce qui devra être ajusté pour Orin Nano
| Composant | Sur RPi5 | Sur Orin Nano | Action |
|---|---|---|---|
| **GUI 3D OpenGL** | `HEXAPOD_GUI_NO_GL=1` forcé (V3D non exposé à Qt → fallback llvmpipe gourmand) | GPU Ampere CUDA dispo, OpenGL natif | Retirer la variable d'env du `hexapod-gui.service` ; tester la vue 3D OpenGL native |
| **Caméra CSI** | `rpicam-vid` (libcamera-apps Pi) | `nvarguscamerasrc` (Argus pour caméra CSI Sony IMX) | Réécrire le pipeline GStreamer dans `gui/camera.py` — voir section 9 |
| **udev rule** | `99-servo2040.rules` → `/dev/servo2040` | Identique (udev standard Linux) | Copier la rule telle quelle |
| **systemd units** | `hexapod.service` + `hexapod-gui.service` | Identiques | Copier `deploy/*.service` |
| **Build** | `cmake -B build && cmake --build build -j$(nproc)` | Idem | Aucun changement |
| **CUDA / TensorRT** | Pas dispo (AI HAT+ 2 séparé) | Natif sur Orin | **Bonus** : peut héberger directement les modèles vision (YOLO, etc.) sans hardware externe |

### À vérifier au boot Orin
- `lsusb` → confirmer Servo2040 (VID 2e8a, PID 000a)
- `ls -l /dev/servo2040` → udev rule active
- `glxinfo | grep "OpenGL renderer"` → GPU Ampere détecté (pas llvmpipe)
- `gst-launch-1.0 nvarguscamerasrc ! 'video/x-raw(memory:NVMM)' ! nvvidconv ! xvimagesink` → caméra CSI fonctionnelle

---

## 1. Objectif du refactor

Avant ce refactor, le walk engine fonctionnait mais avec des **artefacts** :

1. Stick snappé à fond → marche démarre en saut brutal (pas de smoothing vélocité)
2. Mode quad → L2/R2 désactivées dans la phase table mais physiquement plantées au sol (visuellement cassé)
3. Changements de mode (standard ↔ race ↔ offroad) → géométrie change instantanément, pas de transition smoothe
4. Aucune oscillation du corps pendant la marche (le robot a l'air "raide" comparé à l'app Java)
5. Pas de gestion des collisions entre pieds en swing (cas rare mais possible)

**Goal global** : matcher visuellement le comportement de l'app Java MakeYourPet originale,
en portant les mécanismes documentés dans le bytecode décompilé.

---

## 2. Analyse Java exhaustive (sources jadx)

Tout est dans `/home/will/Applications/Hexapod/jadx_extracted/jadx_folder/sources/`
et `/home/will/Applications/Hexapod/chica_java/`.

### 2.1 Phase tables des gaits (a2/r5.java)

Chaque gait est un `static double[6][2]` (swing_start, swing_end par patte).
Indices : 0=L1, 1=L2, 2=L3, 3=R1, 4=R2, 5=R3.

| Mode | ID | Champ | Duty | Source |
|---|---|---|---|---|
| Tripod | 5 | r5.f293a:11 | 0.5 | 3 pattes au sol simultanément |
| Ripple | 6 | r5.f294b:14 | 1/3 | Stagger 3-phases |
| Wave | 7 | r5.f295c:17 | 1/6 | Une patte à la fois |
| Amble | 8 | r5.f296d:20 | 1/4 | Wraps R3:[0.833, 0.083] |
| Ripple_ext | 9 | r5.f297e:23 | 5/12 | - |
| Sequential | 10 | r5.f298f:26 | 1/6 | L1→L2→L3→R1→R2→R3 ordre strict |
| Quadruped | 20 | r5.f299g:29 | ≈0.183 | L2/R2 disabled `[-0.1, -0.1]` |

**Margin = 0.03** hardcoded dans les appels r5.c().

### 2.2 Swing trajectory (r5.d() lignes 92-114)

Blend 50/50 d'une trapézoïdale et d'un arc sinusoïdal :

```
te = sin(t * π / 2)                          # easing front-loaded (lift up vite)
liftFraction = liftHeight / (2*liftHeight + dist)
liftFraction = min(liftFraction, 0.5)

# Phase trapézoïdale (lift / cruise / lower) :
if te < liftFraction:                        # LIFT
    pos.z = lerp(z_from, z_from + lift, te / liftFraction)
elif te < 1 - liftFraction:                  # CRUISE at height
    pos.xy = lerp(from.xy, to.xy, (te - lift) / (1 - 2*lift))
    pos.z = z_max
else:                                        # LOWER
    pos.z = lerp(z_to + lift, z_to, (te - (1-lift)) / lift)

# Arc sinusoïdal :
arc.xy = lerp(from.xy, to.xy, te)
arc.z  = lerp(z_from, z_to, te) + sin(π * te) * lift

# Final : 50/50 blend (line 112: m.f(traj, arc, 0.5, traj))
result = 0.5 * trapezoidal + 0.5 * arc
```

### 2.3 Phase advance & periodScale

Source : runGait() Java reconstruit (chica_java/.../GaitThread.java:88-92).

```
velMag      = clamp(sqrt(vx² + vy² + vrot²), 0, 1)
periodScale = lerp(2.0, 0.5, velMag)         # vel=0 → 2s/cycle, vel=1 → 0.5s/cycle
duty        = swingFraction(gaitMode)         # 0.5 tripod, 1/3 ripple, etc.
phaseStep   = (dt_ms / (periodScale / duty)) / 1000
phase       = wrap(phase + phaseStep, 0, 1)
```

### 2.4 Velocity smoothing (z0/e.java case 0, ligne ~58)

```java
m.f(mVar2, mVar3, 0.05, mVar2);  // mVar2 = lerp(mVar2, mVar3, 0.05)
```
Filtre passe-bas 1er ordre, **5% par tick** appliqué à la vélocité d'entrée du gait
engine. À 100Hz Java → time constant ~200ms. À 142Hz nous → alpha 0.05 donne 140ms.

### 2.5 Pose transitions (p3/a.java)

Trois primitives :

| Méthode | Lignes | Rôle |
|---|---|---|
| `l(targetPose, duration_ms)` | 816-853 | Lerp linéaire wall-clock du body 6DOF + 6 pieds vers cible. Tick 10ms (`L(10.0)` ligne 846). Synchrone bloquant dans son thread. |
| `k(body_z, duration_ms)` | 805-814 | Translate uniquement body.z, pieds figés. Appelle `l()` derrière. |
| `C(legs, radius, foot_z, corner, elongation, duration_ms)` | 161-168 | Calcule positions radiales via `w8.e()` puis appelle `l()`. |

**Important** : l() est **linéaire** (pas exponentiel). Si appelée pendant qu'une autre
l() tourne, **last one wins** via `synchronized(robotState)` lock — pas de cancel/queue
explicite côté Java. Notre C++ implémente une vraie queue FIFO, plus propre.

### 2.6 Foot radial placement (e2/w8.java:103-196, méthode `e()`)

```c
cos = cos(corner_rad)
sin = sin(corner_rad)
# Vecteurs radiaux unitaires par patte :
unit[L1] = (-cos, +sin, 0)    unit[L2] = (-1, 0, 0)    unit[L3] = (-cos, -sin, 0)
unit[R1] = (+cos, +sin, 0)    unit[R2] = (+1, 0, 0)    unit[R3] = (+cos, -sin, 0)

for each leg:
    foot = unit * radius
    if leg not in {L2, R2}:
        foot *= elongation       # pattes coins étirées
    foot.z = foot_z              # Z direct (pas d'offset hip)
```

### 2.7 Mode manager (z0/o.java méthode i() lignes 273-351)

Pseudo-code complet de la transition de mode :

```
if newMode == currentMode or transitionInProgress: return

duration = 700 / phaseSpeed

# 1. Si on QUITTE quad : stand up + replacer L2/R2 à la radiale du nouveau mode
if currentMode == 4:
    standUp()
    relayOn()
    raisedLegs = robotState.raisedLegs  # = [L2, R2]
    enableLeg(raisedLegs)
    # Replace L2/R2 à la radiale du nouveau mode :
    pose.C(raisedLegs, newMode.radius, LEG_SITTING_Z, newMode.corner, newMode.elong, duration)

# 2. Si on VA vers quad : raise L2/R2 en position haute
if newMode == 4:
    standUp()
    relayOn()
    iArr3 = [L2, R2]
    disableLeg(iArr3)  # marquer comme inactives
    # Position haute : radius+40, Z = 120·speed_factor + LEG_CONNECTION_Z
    pose.C(iArr3, STD.radius + 40, j.f7124c * 120 + LEG_CONN_Z, 80°, 1.0, duration)
    robotState.setRaisedLegs(iArr3)

# 3. Update constantes globales du gait engine
currentMode = newMode
activeLegs = robotState.activeLegs
w8.e(newMode.radius, LEG_SITTING_Z, newMode.corner, newMode.elong, defaultFeet, activeLegs)
j.f7129h = newMode.step_lift   # liftScale
j.f7130i = newMode.speed_factor # phaseSpeed (divisor durations)
j.f7131j = newMode.anim_factor  # tiltRate (osc body)

# 4. Si debout → translation Z du corps vers nouveau body_lift en 400ms
if standing:
    pose.k(newMode.body_lift, 400 / phaseSpeed)

# 5. Re-stabilisation
if previousMode == UNINIT_9: bounceInit()
else: centerBody(-1.0)  # = g(-1.0) → recentrer pieds via M(legs, -1.0, 15mm, 0, 650ms)
```

### 2.8 Block mode (z0/o.java méthode c() lignes 115-156)

**Entrée** (`c(true)`) :
1. Phase 1 (800ms / phaseSpeed) — pré-pose étendue grande ouverte :
   `C(allLegs, BLOCK.radius + 80, 100 + BLOCK.body_lift, BLOCK.corner, BLOCK.elong, 800/sf)`
2. Phase 2 (1200ms / phaseSpeed) — curl :
   - Java original : tous joints `coxa=0°, femur=90°, tibia=90°` → éventail hexagonal
   - **Notre déviation** : tibias parallèles à L2/R2 (plus esthétique). Coxa auto-calculée
     via `hip_angle - target` où target=180° (gauches) ou 0° (droites).
     Femur=170°, tibia=15° (constantes `BLOCK_CURL_FEMUR_DEG`/`BLOCK_CURL_TIBIA_DEG`).

**Sortie** (`c(false)`) : miroir → pré-pose étendue 800ms → géométrie radiale du mode courant 1200ms.

### 2.9 Body oscillation (p3/a.java méthode `s()` lignes 970-1124)

8 modes sinusoïdaux du corps pendant la marche, scale par `sf = j.f7124c` (speed factor global) :

```
angle = 2π * phase
ca = cos(angle), sa = sin(angle)

Mode 0 : dynamique (basé min/max footZ)
Mode 1 : pitch forward + lateral    : tx=(-ca*60+30)*sf, pitch=sa*15*sf
Mode 2 : pure pitch                 : tx=-ca*40*sf
Mode 3 : roll + yaw                 : ty=-ca*40*sf, yaw=-sa*15*sf
Mode 4 : lateral sway               : tx=-ca*60*sf, ty=sa*50*sf
Mode 5 : roll + yaw twist           : tx=-ca*40*sf, yaw=sa*15*sf
Mode 6 : pure lateral sway          : ty=-ca*40*sf, tx=sa*50*sf
Mode 7 : combined roll+vert+lateral : tx=-ca*12*sf, ty=sa*12*sf, roll=ca*12*sf, yaw=sa*12*sf
```

Mapping mode→oscillation pas explicite dans le source, mais inféré depuis amplitudes :
Standard probablement mode 1, Race mode 0 (rien), Offroad mode 4, Quad mode 0, etc.

> ⚠️ **Hypothèse non vérifiée** : le champ `j.f7131j` / `anim_mode` (index 0-7) n'a
> pas été retrouvé en écriture dans les sources jadx (seulement en lecture dans
> `p3/a.java::s()`). Le mapping ci-dessus est du pattern matching sur les amplitudes
> visibles en vidéo, pas du port de code.
> **À réanalyser / revoir en profondeur avant changement de code** : re-grep les
> sources pour `f7131j =` ou `setAnimMode(`, ou identifier où le mode est setté
> par `init_modes()` Java. Si introuvable après recherche sérieuse, conserver le
> mapping comme hypothèse à itérer et ne PAS en faire un critère de succès figé.

### 2.10 Constantes Java résolues

| Symbole obfusqué | Sens |
|---|---|
| `f7149a` | walking flag |
| `f7150b` | block animation actif |
| `f7151c` | flag block (in-block ou not) |
| `f7152d` | crouching/standing flag |
| `f7155g` | face tracking actif |
| `f7158j` | walk actif |
| `f7159k` | gait mode courant (5-20) |
| `f7161n` | ride mode courant (0-5) |
| `j.f7124c` | speedFactor global = `(FEMUR_LEN+80)/2/80` = 1.0 par défaut |
| `j.f7129h` | liftScale (mm — step_lift du mode) |
| `j.f7130i` | phaseSpeed (multiplicateur, divise les durations) |
| `j.f7131j` | tiltRate (anim_factor du mode) |
| `h.f7099h` | LEG_SITTING_Z = -40 mm |
| `h.f7098g` | LEG_CONNECTION_Z = -10 mm |

### 2.11 Heartbeat thread (z0/e.java case 0)

Loop ~100Hz Java (sleep 10ms via L(10.0) dans p3.a). Notre C++ tourne à 142Hz (7ms) pour
décorrelation 50Hz PWM. Chaque tick :
1. Read joystick → blend filtré (m.f(.., .05))
2. Compute phase advance
3. Per leg : check swing window, update swing/stance state
4. Compute swing trajectory (r5.d) ou stance position
5. IK solve → PWM
6. Write servos
7. Sleep 10ms

---

## 3. État C++ actuel — audit (au commit `e64aee6`)

### Modules implémentés et leur statut

| Module | Fichier | État |
|---|---|---|
| `IKSolver` | `src/ik_solver.cpp` | ✅ 3-DOF complète, FK incluse, PWM calib, radial feet, signe FK/IK vérifié |
| `GaitEngine` | `src/gait_engine.cpp` | ✅ 7 gaits, swing trajectory blend 50/50 piecewise+arc, periodScale lerp 2→0.5, margin 0.03 |
| `WalkEngine` | `src/walk_engine.cpp` | ✅ tick 142Hz, foot targets, queue PoseStep, enter/exit_block, apply_mode_smooth, GET rotatif touch/power. **Velocity smoothing 5% : OK depuis étape 1.** |
| `ModeManager` | `src/mode_manager.cpp` | ✅ 6 modes paramétrés (radius/corner/elong/body_lift/step_lift/speed/anim/gait), **PASSIF** (pas de propagation auto, command_parser pull) |
| `CommandParser` | `src/command_parser.cpp` | ✅ Tous commands TCP wirés (walk1-25, walkwave, standard/race/offroad/custom/quad/block, body, raw_pwm). Bounce/jump/level/crab/keep/autosit = log only. |
| `SerialComm` | `src/serial_comm.cpp` | ✅ Protocole binaire SET 0xD3 / GET 0xC7 |
| `TCPServer` | `src/tcp_server.cpp` | ✅ Multi-clients, callback, broadcast télémétrie |
| `SensorMonitor` | `src/sensor_monitor.cpp` | ✅ Cache snapshot, alarmes (pas d'actions auto) |
| `main.cpp` | - | ✅ Init, wiring, telemetry thread 10Hz, cleanup shutdown |

### Code constants pertinents

- `WalkEngine::UPDATE_RATE_MS = 7.0` (142Hz)
- `WalkEngine::INPUT_FILTER_ALPHA = 0.05` (étape 1)
- `WalkEngine::DEADZONE = 0.03`
- `WalkEngine::MAX_REACH = 30.0`, `PUSH_FACTOR = 4.0`, `SPREAD_FACTOR = 1.5`, `STEP_TIME_MS = 1000.0`
- `WalkEngine::BLOCK_CURL_FEMUR_DEG = 170.0`, `BLOCK_CURL_TIBIA_DEG = 15.0`
- `IKSolver::LEG_SITTING_Z = -40.0`, `LEG_CONNECTION_Z = -10.0`
- `GaitEngine::SWING_MARGIN = 0.03`

---

## 4. Les 9 gaps Java→C++ identifiés

| # | Écart | Criticité | Localisation actuelle | Statut |
|---|---|---|---|---|
| **G1** | Body oscillation 8 modes (Java p3/a.java:970-1124) | Haute (visuel "vie") | `body_oscillation.cpp` + `walk_engine.cpp tick()` | 🟡 code fait étapes 5+6 (2026-06-22), à valider/tuner robot |
| **G2** | Velocity smoothing — Java `m.f(.., 0.05)` chaque tick | Haute | `walk_engine.cpp:166-174` | ✅ done étape 1 |
| **G3** | Mode→Quad : raise L2/R2 (radius+40, z=120·sf+LEG_CONN_Z, corner=80°, dur 700ms/sf) | Haute (quad cassé) | `gait_engine.cpp:234-242` (table seulement) | 🟡 code fait étape 3 (ex-2) |
| **G4** | Quad→Mode : drop L2/R2 à la radiale du nouveau mode avant gait change | Haute | `command_parser.cpp:232-272` | 🟡 code fait étape 3 (ex-2) |
| **G5** | center_body(-1) / g(-1) Java : recentrage pieds 650ms après update constantes mode | Moyenne | manquant | ⏳ étape 4 (ex-3) |
| **G6** | k(body_lift, 400ms) sur mode change si standing : translation Z corps SEUL (pieds figés) | Moyenne | manquant (queue actuelle lerp aussi les pieds) | ⏳ étape 4 (ex-3) |
| **G6b** | Snap feet→home au relâché stick : stance positions calculées depuis vel décroissant → pattes "rétractent" au lieu de rester en place. Découverte étape 1. | Moyenne | `walk_engine.cpp::compute_stance_position` | ✅ done étape 1.8 (extrait de l'ex-3) |
| **G7** | Collision avoidance 70mm entre pied swing et pieds grounded (Java : if dx²+dy²<4900, garder Z, clamp XY) | Basse | manquant | ⏳ étape 7 (ex-6) |
| **G8** | Smooth gait transitions : Java aussi instant. **Pas un vrai gap.** | Très basse | - | Skip |

> G9 retiré (review 2026-04-21) : « Préservation walking/crouching à travers mode
> change » — déjà OK via `sending_active_`, converti en critère de succès de
> l'étape 2 plutôt qu'en gap à corriger.

---

## 5. Plan en 8 étapes (statut courant — réordonné 2026-04-26 v4)

### ✅ Étape 1 — Velocity smoothing (G2) — **DONE & VALIDATED (avec addendum)**

Fait dans cette session, validé par utilisateur sur robot.

**Changements** :
- `include/walk_engine.h:64-69` : constante `INPUT_FILTER_ALPHA = 0.05`
- `include/walk_engine.h:195-200` : champ `JoystickInput filtered_input_`
- `src/walk_engine.cpp:27` : init filtered_input_={0,0,0}
- `src/walk_engine.cpp:166-174` : filtre passe-bas 5%/tick au début de tick()
- `src/walk_engine.cpp:191-217` : `vel_mag` depuis filtré, gate `allow_new_lifts` depuis raw, plancher 0.15 si swings actifs
- `src/walk_engine.cpp:732` : reset `filtered_input_` dans stop_sending()

**Validation utilisateur** : "ca a l'air correct, je pense qu'en améliorant plus tard la
manière de se déplacer ce sera plus smooth mais c'est déjà un peu mieux qu'avant."

**Addendum (2026-04-21, post-fix étape 1.5)** — incohérence détectée : le filtre
ne s'appliquait qu'à `vel_mag` (cadence du gait) mais pas à l'**amplitude des
pas** (`compute_foot_positions` et `compute_stance_position` utilisaient l'input
RAW). Résultat : au snap à fond, amplitude max instantanée + cadence qui ramp
sur 140ms → ressenti "très lent puis brusquement à pleine vitesse".

**Fix addendum** : `compute_foot_positions` et `compute_stance_position` utilisent
désormais `filtered_input_` (au lieu de `input_`) pour `jx/jy/jr`. Amplitude
et cadence accélèrent ensemble selon la même rampe → vraie accélération
progressive smoothe.

**Découverte secondaire** (à traiter étape 3) : au relâché du stick, les pattes
vont rétracter progressivement vers home pendant ~140ms (filtered_input_ decay).
Avant l'addendum c'était un snap instantané vers home (raw=0 immédiat) ; après
l'addendum c'est une rétraction lente. À découpler dans G6b/étape 3 pour que
les pattes restent figées en place au release au lieu de rétracter.

### 🟡 Étape 1.5 — Fix swing trajectory XY jump (code fait, robot à valider)

**Contexte** : lors de la validation d'étape 1 sur robot (2026-04-21), l'utilisateur
a confirmé que l'accélération au stick snap est smoothe (filtre 5%/tick OK) MAIS
a identifié un **bug visuel pendant la marche** :

> Quand la patte est en position finale de stance (vers l'arrière) et qu'elle
> doit repasser devant pour la prochaine pose (swing → landing target), cette
> transition est **instantanée** côté XY. Visible particulièrement sur le coxa
> qui claque d'arrière à avant à chaque transition stance→swing.

Normalement, pendant la phase swing (patte en l'air), le pied doit interpoler
smoothly en XY depuis `swing_from` (position fin de stance) vers la cible
d'atterrissage en décrivant un arc vertical (blend 50/50 trapèze + sinusoïdal,
cf. section 2.2). Si XY saute, le coxa saute avec.

**Pourquoi c'est critique** : ce bug dénature tout le ressenti de la marche.
Impossible de juger visuellement si l'étape 2 (transitions quad) et les
suivantes (body oscillation, etc.) fonctionnent correctement tant que la
marche de base a des à-coups à chaque cycle.

**Sous-tâches** :
1. Lire `compute_swing_position`, `compute_landing_target`, et la logique de
   snapshot de `swing_from` dans `src/walk_engine.cpp`.
2. Comparer à la spec Java `r5.d()` (CLAUDE.md ligne 162-180, plan section 2.2).
3. Identifier la cause racine parmi les hypothèses :
   - (a) `swing_from` est re-snapshotté à chaque tick au lieu d'au liftoff seul
     → lerp redémarre constamment, XY ne progresse jamais.
   - (b) La trajectoire trapézoïdale est appliquée seule (pas de blend avec
     l'arc sinusoïdal) → XY ne bouge que pendant la phase "cruise" centrale,
     avec des sauts aux limites.
   - (c) `landing_target` est recalculé chaque tick depuis `vel_mag` et change
     continuellement → le pied poursuit une cible mobile et n'arrive jamais.
   - (d) La progression `t` du swing (0→1) est calculée incorrectement,
     sautant de 0 à ~1 instantanément.
4. Fixer + ajouter/ajuster tests dans `tests/test_walk_engine.cpp` pour
   vérifier la continuité XY pendant un swing.
5. Validation sur robot : marche tripod standard, observer le coxa pendant
   un cycle complet — doit traverser smoothly, pas claquer.

**Diagnostic final (investigation 2026-04-21)** — 3 bugs combinés identifiés
dans `walk_engine.cpp` :

- **Bug A — direction stance inversée** ([walk_engine.cpp:699-703](src/walk_engine.cpp#L699-L703)
  avant fix) : `push_t * PROGRESS_FACTOR` avec signe `-` faisait que le pied
  partait au backward pour aller au forward pendant la stance (devrait être
  l'inverse — le corps avance donc le pied recule en repère corps).
- **Bug B — amplitude désaccordée landing vs stance** : landing utilisait
  `MAX_REACH * SPREAD_FACTOR = 45mm` mais stance utilisait
  `MAX_REACH * PUSH_FACTOR * PROGRESS_FACTOR = 40mm`, avec sens inversé.
  Résultat : saut XY de 85mm au moment landing→stance, visible comme un
  claquement instantané du coxa.
- **Bug C — z landing en mauvais frame** : `foot_targets_[i].z = IKSolver::LEG_SITTING_Z`
  mettait −40 (world), alors que notre body frame utilise home.z =
  `LEG_SITTING_Z - body_lift` (ex : −80 pour STANDARD). Pop z de 40mm à
  chaque landing.

**Fix appliqué** :
- Stance et landing utilisent tous deux `MAX_REACH * SPREAD_FACTOR` →
  amplitude unifiée, pas de saut XY.
- Stance inversée : `coef = 1 - 2*stance_progress` avec signe `+` →
  stance_progress=0 (landing) = `home + move*K`, stance_progress=1 (liftoff)
  = `home - move*K`. Swing_from capturé au liftoff = `home - move*K` matche
  le landing précédent.
- Landing z = `home.z` (body frame) au lieu de `LEG_SITTING_Z` (world frame).
- Constantes `PUSH_FACTOR = 4.0` et `PROGRESS_FACTOR = 0.333` retirées de
  `include/walk_engine.h` (inutilisées après unification amplitude).

**Impact stride** : 2·MAX_REACH·SPREAD_FACTOR = 90mm par cycle. À velMag=1
et cycle=1s → body ~90mm/s. Tuner MAX_REACH/SPREAD_FACTOR si trop lent.

**Addendum (2e itération, 2026-04-21)** — bug résiduel détecté sur robot
après le premier fix : à chaque landing, le pied "téléporte à l'autre bout"
pendant ~21ms puis revient. Cause : `LegPhase::swing_progress()` utilise
margin=0.03 (port Java r5.c) → la fenêtre swing effective est
`[ph.start+0.03, ph.end-0.03]`. Pendant les marges pré/post-swing,
`swing_active=false` mais cycle est en dehors de la fenêtre stance
`[ph.end, ph.start]`, donc `stance_progress` saturait à 1 → coef=-1 →
foot téléportait à `home - move*K` (l'autre bout) avant de revenir au
landing au cycle suivant.

**Fix addendum** : étendre la fenêtre stance dans `compute_stance_position`
pour couvrir les marges. Stance window = `[ph.end - 0.03, ph.start + 0.03]`
(wrap). Désormais :
- cycle = ph.end - 0.03 (juste après landing) → stance_progress = 0 →
  pos = home + move*K = position de landing (pas de saut).
- cycle = ph.start + 0.03 (juste avant liftoff) → stance_progress = 1 →
  pos = home - move*K = swing_from au liftoff suivant (cohérence parfaite).

**État** : code fait (avec addendum margin), build vert, 9/9 tests passent.
Bloque la validation d'étape 2 tant que non validé physiquement sur robot.

---

### 🔁 Réordonnancement (décision 2026-04-21, post-tests robot)

Suite aux tests robot après étape 1.5, l'utilisateur a constaté que la
marche basique 6-pattes a encore des défauts (acceleration non smoothe au
start, retraction au release) qui ne sont PAS adressés par les étapes 2-7
du plan original. On ne peut pas valider la complexité ajoutée par étape 2
(transitions quad) tant que la marche de base n'est pas solide.

**Nouveau ordre des étapes** (étape 2 décalée après 1.7 + 1.8) :

| # | Étape | Statut |
|---|---|---|
| 1   | Velocity smoothing (G2) + addendum filter consistency | ✅ done |
| 1.5 | Swing trajectory fix (Bug A+B+C + margin gap) | 🟡 code fait, robot OK |
| 1.7 | Polish acceleration smoothness | 🟡 code fait, validé |
| 1.8 | Release fix G6b (extrait d'étape 3) | 🟡 code fait, validé |
| 1.9 | Auto-stand en fin de mouvement | 🟠 code fait, **NON VALIDÉ** — éléments à régler |
| **2** | **Pilotage via manette PS4 DualShock (NOUVELLE — décale 2-7 en 3-8)** | ⏳ à faire (réflexion en cours) |
| 3   | Transitions Quadruped (G3+G4) — code livré, à valider après basics + DS4 | 🟡 code fait, attente 1.9+2 |
| 4   | Polish mode change (G5+G6) — G6b déplacé en 1.8 | ⏳ à faire |
| 5   | Body oscillation 0-1 (G1a) | ⏳ à faire |
| 6   | Body oscillation 2-7 (G1b) | ⏳ à faire |
| 7   | Collision avoidance (G7) | ⏳ à faire |
| 8   | Doc CLAUDE.md | ⏳ à faire |

**Rationale** : valider toute la marche 6-pattes (start, release, swing,
stance, directions, oscillations potentielles) AVANT d'introduire la
complexité quad. Sinon impossible de distinguer "le quad est OK" de
"le quad serait OK si la marche était OK".

---

### 🟡 Étape 1.7 — Polish acceleration smoothness (validé robot, à re-vérifier avec DS4)

**Contexte** : après étape 1 + addendum (filter consistency), l'utilisateur
constate au snap stick à fond : "l'hexapod bouge très lentement (départ
progressif souhaité), puis passe à sa vitesse de mouvement d'un coup. La
transition n'est pas progressive mais abrupte."

**Diagnostic** : la formule `period_scale = lerp(2.0, 0.5, velMag)` (port
Java r5.runGait) cause une non-linéarité forte de la vitesse du corps :

```
body_v(filtered) = 2 · amp · filtered / (2 - 1.5 · filtered)
                 = 90 · filtered / (2 - 1.5 · filtered)   (mm/s)

filtered = 0.25 → body_v = 13.85 mm/s   (invisible)
filtered = 0.50 → body_v = 36 mm/s      (faible)
filtered = 0.75 → body_v = 77 mm/s      (visible)
filtered = 1.00 → body_v = 180 mm/s     (full speed)
```

La vitesse double presque entre filtered=0.75 et filtered=1.0 (soit les
~150 derniers ms de la rampe filtre 5%/tick). User perçoit "rien" puis
"d'un coup full speed".

**Choix de fix (Option B validée par utilisateur)** : period_scale FIXE.
Seule l'amplitude des pas scale avec filtered → body_v parfaitement
linéaire vs filtered → ressenti d'accélération naturel et progressif.

**Sous-tâches** :
1. Dans `gait_engine.cpp` : modifier `period_scale()` pour retourner une
   valeur constante (ex : 0.7s/cycle) indépendamment de velMag. Documenter
   la déviation Java + le rationale UX.
2. Garder le passage de velMag à `gait_.update(dt, velMag)` pour que
   la fonction reste polymorphe et qu'on puisse réintroduire la modulation
   plus tard si on veut tester. Juste ignorer velMag dans period_scale().
3. Vérifier que `compute_landing_target` et `compute_stance_position`
   continuent de scaler l'amplitude avec `filtered_input_` (déjà fait
   dans étape 1 addendum).
4. Tuner la constante period (0.7s par défaut, ajuster si trop lent/rapide
   sur robot). À velMag=1 et period=0.7s : body_v = 2·45/0.7 = 128 mm/s.
5. Tester sur robot : snap stick à fond → accélération doit être visible
   et progressive de t=0 à ~300ms.

**Critères de succès** :
- Stick snap à fond : accélération continue et fluide, pas de "rien puis
  d'un coup full speed".
- Tenue stick à fond : vitesse stable, marche normale.

**Référence** : Java `r5.runGait()` ligne ~88-92 utilise `lerp(2.0, 0.5, velMag)`.
On dévie volontairement pour UX. Documenter ce choix dans `gait_engine.cpp`.

---

### 🟡 Étape 1.8 — Release fix G6b (validé robot, à re-vérifier avec DS4)

**Contexte** : avec étape 1 addendum (amplitude scalée par filtered), au
release du stick, `filtered_input_` decay sur ~140ms et l'amplitude des
pas se contracte → les pattes "rétractent" lentement vers home au lieu de
rester figées en place. Avant l'addendum c'était un snap instantané ;
maintenant c'est une rétraction lente. Ni l'un ni l'autre n'est correct.

**Sous-tâches** :
1. Dans `compute_foot_positions` / `compute_stance_position` : si
   `user_pressing=false` (input RAW relâché, gate déjà calculé dans tick),
   freeze les `foot_targets_` à leur dernière valeur au lieu d'utiliser
   `filtered_input_` qui decay. Les swings en cours laissent finir leur
   trajectoire (via swing_active_), puis tout reste figé.
2. Alternative : passer `user_pressing` à `compute_foot_positions` (déjà
   fait via `allow_new_lifts`) et l'utiliser pour gating amplitude.
3. Tester sur robot : marche → release → swings finissent → tout reste
   en place. Pas de retraction, pas de snap.

**Critères de succès** :
- Release stick brutal : swings en l'air atterrissent normalement, puis
  les pattes restent figées exactement où elles sont. Pas de mouvement
  visible.
- Re-snap stick après release : reprise smoothe (le filtre filtered_input_
  recommence sa rampe depuis 0).

**Note** : G6b était initialement sous-tâche 4 d'étape 3. Extrait ici
parce qu'il fait partie du polish marche basique 6-pattes.

---

### ⏳ Étape 1.9 — Transition smooth freeze → home au clic bouton Home (REDÉFINIE 2026-04-28)

**Historique** : la version précédente de l'étape 1.9 était un auto-stand
**automatique** au release du stick. Elle a été désactivée 2026-04-26
suite à des essais robot peu concluants (latence perçue ~500ms au
re-press, et le user préfère que le robot garde sa position figée par
défaut). Le freeze 1.8 reste actif : au release, foot_targets restent à
leur dernière valeur. Au re-press depuis idle, le mécanisme `stance_frozen_`
+ `snap filtered = input` (ajouté en complément de 1.8) garantit un
démarrage smooth depuis la position figée sans saut "position mid".

**Nouvelle 1.9 — décision user 2026-04-28** : ne plus déclencher de
retour à home automatiquement au release. À la place, le retour à home
se fait **uniquement quand l'utilisateur clique le bouton Home** (= mise
en standby explicite). Actuellement la commande `home` (= `walk.go_home()`)
fait un snap brutal vers la position home : il faut une **transition
smooth** entre la position figée courante et home_positions.

**Sous-tâches** :
1. Modifier `WalkEngine::go_home()` :
   - Si `foot_targets_` est déjà à home (ou très proche), garder le
     comportement actuel (snap immédiat — pas de transition utile).
   - Sinon, queuer une `queue_pose_transition(home_positions_, body_pose_.z=0,
     duration_ms=500, preempt=true)`. Pendant la transition, les pattes
     interpolent linéairement depuis leur position figée vers home.
2. Veiller à ce que la transition ne soit pas interrompue par un re-press
   du joystick : pendant la transition home, ignorer set_walk_input
   (ou clear l'input pour ne pas qu'il soit pris en compte au prochain tick).
   Optionnel : laisser le user preempt avec un nouveau input — à voir UX.
3. Vérifier que les commandes `stand` / `sit` / `posclear` qui partagent
   le mécanisme reset / sending_active n'introduisent pas de double
   transition (déjà queue_pose_transition dans certains cas, vérifier).
4. Tester sur robot : marche → release (freeze) → clic Home → transition
   smooth 500ms vers home_positions → robot stable en stand.

**Critères de succès** :
- Marche → release → freeze (étape 1.8 préservée).
- Clic Home → les pattes glissent smoothement vers home_positions sur
  500ms, pas de saut visible.
- Re-press joystick pendant la marche : démarrage smooth depuis position
  figée (mécanisme stance_frozen_ + snap filtered, déjà en place).

**Différence avec l'ancienne 1.9** : déclenchée explicitement par bouton
Home, pas automatiquement au release. Le release garde la position figée
indéfiniment (= comportement étape 1.8 pur).

**État (2026-04-28)** : à coder. Le code de l'ancienne 1.9 (auto-stand
au release) est désactivé dans `tick()` mais le mécanisme de queue
`transition_queue_` reste en place. La nouvelle 1.9 réutilise ce
mécanisme depuis `go_home()`.

---

### ⏳ Étape 2 — Pilotage via manette PS4 DualShock (NOUVELLE — réflexion en cours)

**Contexte** : la GUI virtuelle au touch/souris rend la validation des
étapes 1.x laborieuse (release brutal pas naturel à reproduire en touch,
direction control imprécis, latence GUI). Une manette PS4 DS4 connectée
en USB ou Bluetooth permettrait :
- Joysticks analogiques pour walk + body avec feedback haptique précis
- Gâchettes (R2/L2) analogiques pour deadman / vitesse modulée
- Boutons pour modes / gaits / actions ponctuelles
- Pad tactile éventuellement pour interactions custom (futur)

**État existant** :
- `controller/gamepad.py` existe déjà avec un mapping JSON pour 8BitDo/DS4
- Il a un bug d'axes (walk_x/walk_y mal mappés post-fix sens stance étape 1.5,
  cf. CLAUDE.md commit message 2026-04-26)
- Le mapping DS4 spécifique n'est pas testé sur robot

**Décisions (réflexion 2026-04-26)** :
1. **Connexion** : **Bluetooth** (libre mouvement, pairing initial à gérer).
2. **Architecture** : **Python `controller/gamepad.py`** via TCP d'abord
   (latence acceptable a priori). Si trop lent à l'usage, on portera en
   C++ direct evdev plus tard.
3. **Mapping** : à la fois (a) un mapping JSON par défaut pour DS4 (corrigé
   du bug walk_x/walk_y inversé post-1.5) ET (b) un **menu de remapping
   dans la GUI** style "key bindings" de jeu vidéo : visualisation live
   des axes/boutons + click-to-bind pour assigner une action à un control.
4. **Priorité** : **DS4 prioritaire si connecté**. Détection auto :
   DS4 présent → joystick GUI désactivé (grisé). DS4 déconnecté →
   joystick GUI réactivé.
5. **Sécurité** : **PAS de deadman pour démarrer**. Le robot répond aux
   sticks immédiatement. Le maintien (e.g. R2) sera utilisé pour
   **switch dynamique vers mode RACE** : R2 enfoncé → race, relâché →
   retour au mode précédent (logique mode-button avec hold).
6. **Live-tuning** : **OUI mais en phase 6 (pas prioritaire)**. Permettra
   d'ajuster en direct des params (period_scale, alpha filter, amplitude,
   auto_stand_ms…) via boutons manette pendant que robot tourne, sans
   recompil. **Exigence** : affichage live obligatoire dans la GUI de la
   sélection courante (param sélectionné + valeur actuelle + valeur par
   défaut + range).
7. **Features DS4 visuelles (rumble + LED + accéléromètre)** : prévoir
   l'**ouverture** dans le code mais implémenter en **dernier**. Idées :
   - LED couleur selon mode (bleu=standard, rouge=race, etc.)
   - Rumble sur alertes (batterie, collision...)
   - Choix couleur par defaut dans la GUI (panel paramètres)
   - Accéléromètre : potentielle utilisation pour body tilt (futur)

**Sous-tâches (phases d'implémentation, à valider)** :

- **Phase 1 — DS4 BT pairing + mapping basique** :
  - Pairing DS4 sur Jetson Orin via bluetoothctl, doc de la procédure
  - Vérifier le device node créé (`/dev/input/eventX`)
  - Étendre `controller/gamepad_mapping.json` avec un preset DS4 spécifique
    (axes ABS_*, boutons BTN_*, vendor ID Sony 0x054C)
  - Fixer le bug walk_x/walk_y inversés (héritage post-étape 1.5)
  - Tester la lecture des inputs en standalone (`gamepad.py --list`)
- **Phase 2 — GUI mapping editor (key bindings style)** :
  - Nouvel onglet/panel GUI "Manette" : preview live de l'état des axes
    (jauges horizontales) et boutons (LEDs vert/rouge), à 30Hz
  - Liste des actions du robot (walk_x, walk_y, body_rotate, mode_standard,
    gait_tripod, etc.) avec un control assigné à chacune
  - Click sur une action → "presse le control que tu veux assigner" →
    detect le prochain input, sauve le mapping
  - Save/load des mappings (preset par défaut + presets user)
- **Phase 3 — DS4 priority + GUI joystick coexistence** :
  - GUI watchdog qui détecte la présence du DS4 (poll `lsusb` ou udev event)
  - Si DS4 présent : désactive `VirtualJoystickWidget` (greyed) + indicateur
    "Manette connectée" dans la barre d'état GUI
  - Si DS4 déconnecté : ré-active le joystick virtuel automatiquement
- **Phase 4 — Race trigger (R2 maintien = race) — REDÉFINIE 2026-04-26** :
  - **Problème UX identifié post-phase 1** : envoyer la commande `race`
    déclenche `apply_mode_smooth(...)` côté serveur qui queue une
    transition lerp ~700ms. Pendant qu'une transition est en queue, le
    walk engine ignore l'input walk (cf. CLAUDE.md). Résultat : si on
    marche et qu'on tient R2, la marche fait une **pause** le temps de
    la transition body_lift 40→35, puis reprend en mode race. Au release,
    pareil dans l'autre sens. Pas fluide pour un "trigger to run".
  - **Comportement souhaité** : R2 = boost temporaire style FPS. Pas de
    pause walk, accélération immédiate au push, décélération immédiate
    au release. Pas de transition de pose visible — juste les
    `speed_factor` (×2.0) et `anim_factor` (0.0) qui changent en live.
  - **Solution** : commande TCP dédiée côté serveur, ex. `race_hold:1`
    et `race_hold:0`. Implémentation `WalkEngine::apply_speed_boost(active)` :
    - active=true : sauvegarde speed_factor/anim_factor courants, applique
      ceux du mode race en live (sans transition_queue_).
    - active=false : restore les valeurs sauvegardées.
    - Optionnel V2 : transition smooth de body_z (40→35) en parallèle
      avec un simple lerp sur 200-300ms qui ne bloque PAS le walk
      (modifier `body_pose_.z` en interpolant chaque tick, pas via la queue).
  - Côté manette (`controller/gamepad.py` + `gui/gamepad_thread.py`) :
    R2 push → `race_hold:1`, R2 release → `race_hold:0`. La logique
    `previous_mode` mémorisé est supprimée — pas un mode change.
  - **Le bouton GUI Race reste un vrai mode change** (transition complète
    via `apply_mode_smooth`). Click bouton = changement permanent. Hold
    sur la manette = boost temporaire. Deux UX différentes pour deux
    sources d'input différentes. Cohérent.
- **Phase 5 — Features DS4 visuelles** :
  - Wrapper Python pour DS4 (DualShock4 module ou ds4drv) pour LED/rumble
  - LED couleur configurable dans la GUI (color picker + mapping mode→couleur)
  - Rumble triggers : alerte batterie, collision, mode change confirmé
  - (Optionnel) Accéléromètre DS4 pour body tilt (PoC plus tard)
- **Phase 6 (dernier) — Live-tuning des params walk** :
  - Liste limitée de params tunables dans le WalkEngine : MAX_REACH,
    SPREAD_FACTOR, period_scale (constant en GaitEngine), INPUT_FILTER_ALPHA,
    AUTO_STAND_DURATION_MS (et qq autres si pertinents)
  - Setters thread-safe dans WalkEngine pour chacun
  - Mapping manette : D-pad gauche/droite cycle entre params, L1/R1
    decrement/increment de la valeur sélectionnée (step adaptatif selon
    la magnitude du param), bouton spécial pour "save current as default"
  - **GUI panel "Live tuning"** (exigence user) : affiche en temps réel
    le param actuellement sélectionné + valeur courante + valeur par défaut
    + range autorisé (slider visuel ou jauge). Mise à jour 30Hz.
  - Optionnel : sauvegarde des valeurs tunées dans un JSON de config
    pour persistance entre sessions

**Critères de succès** (post phase 1-4) :
- DS4 BT pairing une fois au setup, reconnexion auto au boot Jetson
- Sticks → walk/body avec ressenti naturel et latence < 30ms perceptible
- Boutons modes/gaits réactifs, instant
- R2 hold = race mode dynamique (release = retour mode précédent)
- GUI joystick auto-désactivé si DS4 connecté, réactivé si déconnecté
- Menu GUI key-bindings fonctionnel : remap any control en 5 secondes
- Pas de régression du flux GUI quand DS4 absent

**Bénéfice secondaire** : permettra de re-valider proprement les étapes
1.5/1.7/1.8/1.9 et de débloquer la validation d'étape 3 (transitions quad)
qui est code-livrée depuis 2026-04-21.

---

### ⏳ Étape 3 — Transitions Quadruped (G3 + G4) — code livré, validation après 1.9 + 2

**Objectif** : à l'entrée du mode quad, lever physiquement L2/R2 en position haute
visible. À la sortie, les replacer en position radiale standard avant que le gait
reprenne.

**Sous-tâches** :

> ⚠️ **Pré-requis : politique de queue à décider avant de coder** (étapes 2 et 3
> empilent plusieurs transitions). Cas limite : que se passe-t-il si une transition
> tourne déjà (p.ex. sortie de block 2000ms) quand un mode change arrive ?
> Options : preempt (clear queue + replace), append (FIFO — attendre la fin de la
> précédente), ou reject (ignorer la nouvelle).
> **À réanalyser / revoir en profondeur avant changement de code** — inspecter le
> comportement Java : `p3/a.java` ne queue rien explicitement, `synchronized(robotState)`
> donne un "last one wins" implicite. Notre C++ a déjà une `deque<PoseStep>`, donc le
> choix est à nous. Recommandation initiale : **preempt** pour mode changes (commande
> user explicite) et append pour compound transitions internes (step 2 raise + step 3
> body_z).

0. Décider politique de queue (cf. encadré ci-dessus), puis documenter le choix
   dans `include/walk_engine.h` au-dessus de `queue_pose_transition`.
1. Ajouter `WalkEngine::queue_radial_transition(legs_subset, radius, footZ, corner, elong, duration_ms)` — port de `p3.a.C()`. Calcule via `IKSolver::compute_radial_feet` mais ne touche QUE les `legs_subset` (les autres pieds restent à leur foot_target courant).
2. Modifier `command_parser.cpp` : détecter transition `* → QUADRUPED` → avant `apply_mode_smooth`, queue la transition raise L2/R2 (radius+40, z = 120·speed_factor + LEG_CONNECTION_Z = 110mm, corner=80°, elong=1.0, duration=700/speed_factor).
3. Détecter transition `QUADRUPED → *` → queue la transition drop L2/R2 (radius=newMode.radius, z=LEG_SITTING_Z, corner=newMode.corner, elong=newMode.elong, duration=700/sf) AVANT `apply_mode_smooth`.
4. Vérifier que L2/R2 restent désactivées dans la phase table pendant qu'elles sont raised (déjà OK via `gait_engine.cpp:234-242`).

**Critères de succès** :
- Standard→Quad en stance : L2/R2 montent visuellement avant que le gait change.
- Quad→Standard en stance : L2/R2 redescendent puis walk reprend normalement avec 6 pattes.
- En GUI 3D : voir L2/R2 en l'air en mode quad (au lieu d'être planquées au sol comme actuellement).

**Référence Java** : `z0/o.java:285-330` (méthode `i()`).

### ⏳ Étape 4 — Polish mode change (G5 + G6) — G6b déjà fait en 1.8

**Objectif** : transitions de mode visuellement smoothes (body Z-only,
center_body recentrage). G6b (release fix) a été extrait en étape 1.8.

**Sous-tâches** :
1. Ajouter `WalkEngine::queue_body_z_only_transition(target_z, duration_ms)` qui interpole UNIQUEMENT body_pose_.z, pieds figés à leur foot_target courant. Différent de `queue_body_z_transition` actuel qui figeait les target_feet=foot_targets (snapshot au queue) mais lerpait quand même vers eux.
2. Dans `apply_mode_smooth` : si standing (sending_active mais pas walking), queue `k(new_body_lift, 400ms/sf)` après recalcul des homes.
3. Implémenter `center_body(-1)` (port de `g(-1)` Java) : recentrage des 6 pattes vers les nouvelles home_positions du mode courant en 650ms/sf. Lift léger 15mm pendant la transition.

**Critères de succès** :
- Standard→Race en stance → body descend/monte graduellement 400ms.
- Mode change pendant marche → nouvelles homes utilisées par le gait dès le prochain cycle, pas de glitch.

### ⏳ Étape 5 — Body oscillation architecture + modes 0-1 (G1a)

**Objectif** : poser l'architecture, implémenter mode 0 (dynamique) et mode 1 (pitch forward + lateral) qui sont les plus visibles.

**Sous-tâches** :
1. Créer `include/body_oscillation.h` :
   ```cpp
   struct OscOutput { double tx, ty, tz, pitch, roll, yaw; };
   namespace BodyOscillation {
       OscOutput compute(int mode, double phase, double speed_factor,
                         const std::array<Vec3D, 6>& foot_targets);
   }
   ```
2. Implémenter modes 0 et 1 dans `src/body_oscillation.cpp` (formules section 2.9 ci-dessus).
3. Ajouter dans `WalkEngine::tick()`, après `compute_foot_positions`, avant `solve_and_send` :
   ```cpp
   OscOutput osc = BodyOscillation::compute(osc_mode_, gait_.phase(), speed_factor_, foot_targets_);
   // Appliquer osc au body_pose_ en ABSOLU depuis body_pose_base_ — PAS d'accumulation.
   // Si on fait `body_pose_.x += ...` chaque tick, l'offset s'accumule et le corps
   // dérive visiblement au bout de quelques secondes. L'oscillation est une onde
   // autour d'une pose neutre : on doit réassigner chaque tick depuis un baseline.
   body_pose_.x     = body_pose_base_.x     + osc.tx    * anim_factor_;
   body_pose_.y     = body_pose_base_.y     + osc.ty    * anim_factor_;
   body_pose_.z     = body_pose_base_.z     + osc.tz    * anim_factor_;
   body_pose_.pitch = body_pose_base_.pitch + osc.pitch * anim_factor_;
   body_pose_.roll  = body_pose_base_.roll  + osc.roll  * anim_factor_;
   body_pose_.yaw   = body_pose_base_.yaw   + osc.yaw   * anim_factor_;
   // body_pose_base_ est settée à chaque mode change (pose neutre du mode courant)
   // et reste fixe tant que le mode ne change pas. Ajouter ce champ dans WalkEngine.
   ```
4. Modifier `solve_all_legs_update_last_pulses` (ou compute_stance) pour que body_pose_ rotation soit appliquée aux foot_targets via la matrice ZYX (cf. CLAUDE.md ligne 142-152).
5. Mode 0 par défaut, mode 1 hardcodé pour STANDARD pour valider.
6. **Ajouter `tests/test_body_oscillation.cpp`** : `BodyOscillation::compute()` est une
   fonction pure (input : mode, phase, speed_factor, foot_targets ; output : OscOutput).
   Tests faciles à écrire — phase 0/0.25/0.5/0.75, chaque mode 0-7, asserts sur les
   signes/amplitudes attendus. Wire dans `CMakeLists.txt` comme les autres `test_*`.

**Critères de succès** :
- Marcher en standard tripod → balancement visible en 3D et sur robot (subtle pitch + roll).
- Race mode (anim_factor=0.0) → aucun balancement.

### ⏳ Étape 6 — Body oscillation modes 2-7 (G1b)

**Sous-tâches** :
1. Implémenter modes 2-7 dans `body_oscillation.cpp`.
2. Ajouter `int anim_mode` au `ModeParams` struct (`include/mode_manager.h`).
3. Initialiser dans `mode_manager.cpp::init_modes()` :
   ```
   STANDARD: anim_mode = 1   (pitch + lateral)
   RACE:     anim_mode = 0   (dynamique min, anim_factor=0 → invisible)
   OFFROAD:  anim_mode = 4   (lateral sway)
   CUSTOM:   anim_mode = 1   (idem standard)
   QUAD:     anim_mode = 0   (minimal)
   BLOCK:    anim_mode = 0   (pas en marche de toute façon)
   ```
4. WalkEngine reçoit `anim_mode` via `apply_mode_smooth` (ajouter param).

**Critères de succès** :
- Cycler chaque mode → observer pattern d'oscillation correspondant.
- Tuner empiriquement les amplitudes (multiplicateurs *60, *40, etc.) si trop forts/faibles.

### ⏳ Étape 7 — Collision avoidance 70mm (G7)

**Objectif** : éviter qu'un pied en swing ne traverse un pied grounded en cas de pas serré.

> ⚠️ **Stratégie anti-collision Java non vérifiée en profondeur**. Le pseudocode
> ci-dessous est une simplification : clamper XY à `swing_from_` défigure la
> trajectoire (casse le blend 50/50 trapèze+arc) et fait atterrir le pied au même
> endroit qu'au décollage, ce qui peut faire piétiner sur place. Le vrai Java fait
> probablement plus subtil : slow-down de phase, retreat progressif vers le milieu
> du corps, ou skip du swing.
> **À réanalyser / revoir en profondeur avant changement de code** : chercher dans
> les sources Java la constante `4900.0` (ou `70.0`, ou `DISTANCE_THRESHOLD`),
> identifier la fonction qui la consomme, et porter la vraie logique. Ne PAS
> partir sur le clamp-simple tel quel.
>
> Étape de toute façon de criticité **basse** (G7) : à reporter tant qu'aucune
> collision concrète n'est observée sur le robot.

**Sous-tâches** :
1. (Après ré-analyse Java ci-dessus) Implémenter la vraie stratégie anti-collision
   dans `compute_foot_positions`. Pseudo-code indicatif uniquement — **ne pas coller tel quel** :
   ```cpp
   // SIMPLIFICATION — à remplacer par le port Java vérifié.
   for (int swing_leg = 0; swing_leg < 6; ++swing_leg) {
       if (!swing_active_[swing_leg]) continue;
       for (int ground_leg = 0; ground_leg < 6; ++ground_leg) {
           if (swing_active_[ground_leg] || swing_leg == ground_leg) continue;
           double dx = foot_targets_[swing_leg].x - foot_targets_[ground_leg].x;
           double dy = foot_targets_[swing_leg].y - foot_targets_[ground_leg].y;
           if (dx*dx + dy*dy < 4900.0) {  // 70² mm²
               // Placeholder : clamp XY. À remplacer.
               foot_targets_[swing_leg].x = swing_from_[swing_leg].x;
               foot_targets_[swing_leg].y = swing_from_[swing_leg].y;
           }
       }
   }
   ```
2. Tester en demandant un pas serré (joystick à fond + rotation à fond).

**Critères de succès** :
- Aucune collision visible entre pattes en mouvement extrême.
- Pas de régression sur démarche normale (collision check inactif quand pieds éloignés).

### ⏳ Étape 8 — Documentation CLAUDE.md

**Sous-tâches** :
1. Ajouter section "Architecture modes & gaits (C++ port)" dans CLAUDE.md décrivant :
   - Le filtre passe-bas 5% (pourquoi, où, time constant)
   - L'architecture body_oscillation (où et comment)
   - Les transitions quadruped (raise/drop L2/R2)
   - center_body et k() ports
2. Mettre à jour le tableau "source unique" (CLAUDE.md ligne 27-32) avec `body_oscillation.h`.
3. Marquer les étapes 1-6 comme complétées dans CLAUDE.md "Conventions d'implémentation".
4. Archiver/supprimer ce fichier `PLAN_MODES_GAITS.md` ou le garder en historique.

---

## 6. Comportement attendu post-refactor (résumé visuel)

Pour valider sur robot après les 7 étapes :

| Action | Comportement attendu |
|---|---|
| Stick à fond instant | Marche démarre en accélération douce ~140ms (pas de saut) |
| Stick relâché brutalement | Décélération douce, swings finissent leur trajectoire, puis pattes restent figées (pas de snap vers home) |
| Standard → Race en stance | Body monte/descend 400ms smoothement |
| Standard → Quad | L2/R2 se lèvent visuellement 700ms, puis le robot peut marcher sur 4 pattes |
| Quad → Standard | L2/R2 redescendent 700ms, puis tripod reprend |
| * → Block | Pré-pose étendue 800ms puis curl 1200ms (déjà OK) |
| Marche tripod en standard | Léger balancement pitch+lateral pendant le cycle |
| Marche tripod en race | Aucun balancement (anim_factor=0) |
| Pas serré + rotation | Aucune collision entre pieds (étape 6) |

---

## 7. Notes pour reprendre sur Orin Nano

### Ordre de mise en route
1. Cloner ce repo, copier `deploy/99-servo2040.rules` dans `/etc/udev/rules.d/`
2. `cmake -B build && cmake --build build -j$(nproc)` (devrait builder sans changement)
3. Lancer les unit tests : `cd build && ctest` ou `./test_*`
4. Brancher Servo2040 → vérifier `/dev/servo2040`
5. `./build/hexapod` (mode interactif TCP) ou `sudo ./deploy/install.sh` pour systemd
6. Lancer `python3 gui/app.py` (si Orin a un display) ou depuis machine cliente

### Points spécifiques Orin à investiguer
- **GUI 3D OpenGL** : retirer `HEXAPOD_GUI_NO_GL=1` du `deploy/hexapod-gui.service` et tester. Si OK, supprimer aussi le placeholder fallback dans `gui/main_window.py`.
- **Caméra** : `gui/camera.py` utilise `rpicam-vid` subprocess. Sur Orin il faut `nvarguscamerasrc` GStreamer. Le pipeline H264 actuel `fdsrc ! h264parse ! avdec_h264` peut être remplacé par `nvarguscamerasrc ! 'video/x-raw(memory:NVMM)' ! nvv4l2h264enc ! h264parse ! avdec_h264`. Garder le fallback OpenCV.
- **Performance** : Orin est plus puissant, devrait permettre des features lourdes (vision IA native, pas besoin d'AI HAT+ 2). Le walk engine 142Hz reste largement sous la capacité.

### Reprise du refactor modes/gaits
- Ce fichier contient tout. Lire section par section.
- L'étape 1 est dans le code (commit après `e64aee6`). Vérifier `git log` pour identifier le commit exact.
- Continuer depuis l'étape 2 (transitions Quadruped) — c'est le plus impactant visuellement.
- Pour chaque étape : implémenter, build (`cmake --build build`), unit tests, valider sur robot avant de passer à la suivante.

### Fichiers d'analyse Java à conserver
- `ANALYSE_APP_CHICASERVER.md` — analyse haut-niveau de l'APK Android originale
- `ANALYSE_FIRMWARE_SERVO2040.md` — analyse du firmware Pico
- `jadx_extracted/` — sources décompilées (zippé : `jadx_folder.zip`)
- `chica_java/` — sources reconstruites manuellement (gait_reconstructed)
- Servo_Calibration.ods + servo_calibration.json — calibration servos

---

**Dernière mise à jour** : 2026-04-28 (v6) — Étape 1.9 **redéfinie** :
ancien auto-stand au release → désactivé. Nouvelle 1.9 = transition smooth
freeze → home déclenchée par le bouton Home (mise en standby explicite).
Re-press depuis idle smoothé via `stance_frozen_` + `snap filtered = input`
(complément étape 1.8, livré sans nouveau numéro d'étape).

**Ordre de bataille validé user 2026-04-28 (v6)** :
1. **Étape 1.9 nouvelle** (transition smooth go_home depuis freeze) — court,
   à coder avant les phases 2 plus lourdes.
2. **Étape 2 toutes phases** (dans l'ordre) :
   - Phase 1 : DS4 BT pairing + mapping ✅ commit e8df5d8
   - Phase 3 : intégration GUI (priority + coexistence) ✅ commit 0aeebdd
   - **Phase 4** : Race trigger smooth (cf. redéfinition section étape 2)
   - Phase 2 : GUI key-bindings editor (remap visuel des inputs)
   - Phase 5 : Features DS4 visuelles (LED/rumble/accéléromètre)
   - Phase 6 : Live-tuning des params walk via manette + GUI live
3. **Étape 3** transitions Quadruped (validation du code livré commit 5fbe8d5)
4. **Étapes 4-8** : polish mode change, body oscillation, collision, doc.

**Dernière mise à jour précédente** : 2026-04-26 (v5) — Étape 2 phases 1+3
livrées (commits e8df5d8, ce628b7, 0aeebdd) : DS4 BT pairing + mapping +
intégration GUI dans onglet "Manette" + sync MODE/GAIT/STANCE/INPUT/EVENT.
Phase 4 **redéfinie** suite identification UX : R2 hold doit être un boost
en live (pas un mode change complet). Phase 2 (GUI key-bindings editor),
5 (LED/rumble), 6 (live-tuning) à faire.

**Dernière mise à jour précédente** : 2026-04-26 (v4) — décale les étapes 2-7 en 3-8
pour insérer une **nouvelle étape 2 : pilotage via manette PS4 DualShock**
(en réflexion, pas encore implémentée). Étape 1.7 et 1.8 marquées validées
robot. Étape 1.9 (auto-stand) marquée "code fait NON validé, éléments à
régler après validation manette". Le contrôle manette permettra de re-tester
les étapes 1.x dans de meilleures conditions (ressenti naturel vs touch GUI).

**Dernière mise à jour précédente** : 2026-04-26 (v3) — réordonnancement
post-tests robot : ajout de **étape 1.7** (polish acceleration smoothness,
Option B period_scale fixe) et **étape 1.8** (release fix G6b extrait
d'étape 3), insérées entre étape 1.5 et étape 2. Étape 2 (transitions
quad — devenue étape 3 en v4) attendait la validation robot de 1.7 + 1.8.

**Dernière mise à jour antérieure** : 2026-04-21 (v2) — ajout de **étape 1.5**
(fix swing trajectory XY jump) après validation partielle d'étape 1 sur
robot : bug visible de claquement XY au passage stance→swing identifié
par l'utilisateur, bloque la validation d'étape 2 tant que non résolu.

Changements antérieurs (2026-04-21) : (a) étape 4 pseudocode corrigé —
assignation absolue depuis `body_pose_base_` au lieu d'accumulation (évite
dérive) ; (b) section 2.9 et étape 5 flaggées « hypothèse non vérifiée »
pour le mapping mode→anim_mode ; (c) étape 2 prefixée par décision de
politique de queue (preempt vs append) « à réanalyser avant code » ;
(d) étape 6 flaggée comme simplification — la vraie stratégie Java
anti-collision est à re-grepper ; (e) étape 4 enrichie d'une sous-tâche
`test_body_oscillation.cpp` ; (f) G9 retiré du tableau (converti en critère
de succès étape 2) ; (g) chemin `Applications/hexapod` → `Applications/Hexapod`
(casse Jetson).
