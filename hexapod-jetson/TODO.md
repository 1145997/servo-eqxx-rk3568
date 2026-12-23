# TODO — Hexapod MakeYourPet

_Dernière mise à jour : 2026-08-18 (une seule caméra — stéréo abandonné)_

Liste des améliorations et fonctionnalités à implémenter, organisée par priorité.

> **Règle de tenue du fichier** : à chaque modification d'une section,
> mettre à jour la ligne "_Dernière mise à jour_" en tête (date du jour,
> format YYYY-MM-DD). Idem dans les autres fichiers de notes
> (CLAUDE.md, PLAN_MODES_GAITS.md, ANALYSE_*.md).

## Caméra — migration Jetson Orin Nano

_Dernière mise à jour : 2026-08-18_

> **Décision 2026-08-18 — une seule caméra.** Le robot n'utilise que le
> **capteur 0**, celui sur lequel tourne la détection. Le stéréo est abandonné :
> il coûtait un second pipeline Argus + son rendu dans le thread Qt principal
> (déjà le goulot d'étranglement de la GUI) pour une profondeur qu'on
> n'exploitait pas. La distance à la cible reste estimée par la **hauteur
> apparente de la boîte** (cf. `gui/follower.py`) — ce n'est plus un pis-aller
> mais la méthode retenue.

**Contexte** : le projet a basculé de la RPi5 vers la Jetson Orin Nano Super.
Le module `gui/camera.py` utilise `rpicam-vid` (RPi5-only) et doit être
réécrit pour `nvarguscamerasrc` (GStreamer Argus côté Jetson).

**État actuel** :
- [x] `gui/camera.py` : marqué comme legacy/déprécié (docstring mise à jour)
- [x] `gui/video_widget.py` : flag `CAMERA_ENABLED = False`, boutons grisés,
      placeholder "Caméra désactivée — migration Jetson en cours"
- [x] Test Pi Cam v3 Wide (IMX708) sur Orin Nano : driver ArduCam installé,
      caméra détectée sur CAM1, mais image grise (tuning ISP manquant côté NVIDIA)
- [x] Décision matériel : abandon Pi Cam v3 Wide, commande de **2x Arducam B034201**
      (IMX219, HFOV 110°, M12 low distortion, CSI 22-pin, JP6.2 explicite)
- [x] Réception des 2 caméras et branchement CAM0 + CAM1 Orin Nano (2026-06-22)
- [x] Configuration overlay "Camera IMX219 Dual" — **appliquée 2026-08-16**
      (les 2 caméras remontent : `/dev/video0` + `/dev/video1`, `imx219 10-0010`
      et `imx219 9-0010`, capture simultanée validée)
      ⚠️ **`jetson-io` est cassé sur cette machine** : il plante avec
      `No DTB found for ... Developer Kit Super` (et l'UI ncurses de `jetson-io.py`
      se ferme aussitôt, ce qui masque l'erreur). Cause : jetson-io ne cherche les
      DTB QUE dans `/boot/dtb/`, **répertoire inexistant** ici (le DTB booté vient
      d'une partition ; `extlinux.conf` n'a pas de `FDT=`). Fix vérifié :
      ```
      sudo mkdir -p /boot/dtb
      sudo cp /boot/tegra234-p3768-0000+p3767-0005-nv-super.dtb /boot/dtb/   # seul match exact
      sudo /opt/nvidia/jetson-io/config-by-hardware.py -n 2="Camera IMX219 Dual"
      ```
      Utiliser **`config-by-hardware.py`** (non interactif, OK en SSH), pas
      `jetson-io.py`. Header 2 = `Jetson 22pin CSI Connector`. L'application ajoute
      une entrée de boot `JetsonIO` (FDT+OVERLAYS) par défaut, `primary` reste
      intacte (rollback : `/boot/extlinux/extlinux.conf.bak`).
      Procédure complète : `~/Desktop/camera-imx219-setup.txt`.
      Pile logicielle déjà OK : `nvargus-daemon` actif + plugin `nvarguscamerasrc`.
- [x] Réécriture `gui/camera.py` avec backend `nvarguscamerasrc` (2026-08-16)
      - Pipeline : `nvarguscamerasrc sensor-id=N ! NVMM caps ! nvvidconv !
        BGRx ! videoconvert ! RGB ! appsink` (max-buffers=2 drop=true)
      - 1 `CameraThread` par capteur ; `frame_ready(QImage)` **sans** `cam_id` :
        chaque thread est connecté à son canvas, le routage serait redondant
      - `CameraController` pilote 1..N caméras (`start(sensor_ids=…)`,
        `get_current_frame(sensor_id)`), API haut niveau conservée
      - Défaut 1280x720@30 (modes capteur : 3280x2464@21 · 1920x1080@30 · 1280x720@60)
      - ⚠️ **Démontage Argus lent** : `set_state(NULL)` prend parfois 5-20s
        (aléatoire, ~1 arrêt sur 3) — il aboutit toujours. Donc : `stop()` attend
        peu (1.5s) pour ne pas geler l'UI, garde une **référence** sur les threads
        en retard (détruire un QThread vivant = crash du process), `start()` les
        draine avant de rouvrir les caméras, et `wait_all()` est appelé à la
        fermeture (`VideoWidget.shutdown()` ← `MainWindow.closeEvent`).
- [x] `VideoWidget` → **un seul canvas**, capteur 0 (2026-08-18). Le double
      affichage empilé (pensé pour juger l'alignement stéréo) est retiré ;
      `CameraController` sait toujours piloter N capteurs, c'est l'appelant qui
      n'en demande qu'un.
- [x] Fix micro-freezes GUI + dominante magenta (2026-08-16) :
      - **freezes** : le chemin d'affichage consommait **101 % d'un cœur** en
        1280x720 (2 flux × QImage→QPixmap→rescale), saturant le thread Qt
        principal. Défaut passé à **640x360** (mesuré 65 %) — et c'est aussi
        l'entrée de YOLO. Autres leviers documentés (fps, FastTransformation).
      - **couleurs** : l'AWB Argus `wbmode=1` (auto) donne un fort magenta avec
        ces IMX219 tiers (R=127 G=90 B=128, blanc rendu violet). Comparaison des
        modes → **`wbmode=3`** (fluorescent) le plus neutre (1.20 vs 1.43),
        vérifié visuellement. Fix propre à terme : tuning ISP Arducam dans
        `/var/nvidia/nvcam/settings/camera_overrides.isp`.
- [x] Flag `CAMERA_ENABLED = True` dans `video_widget.py` (2026-08-16)
- [ ] Valider l'affichage **dans la vraie GUI** (testé headless offscreen seulement)
- [~] ~~Calibration stéréo OpenCV (chessboard) pour depth map~~ — **abandonné** (2026-08-18)
- [x] **Intégration YOLOv8n TensorRT** (2026-08-16) — détection sur la caméra 0
      - Moteur FP16 généré par `tools/export_yolo.sh` (yolov8n.pt → ONNX →
        `trtexec --fp16`). ⚠️ Le `.engine` n'est **pas versionné** (non portable :
        lié au GPU + à la version TensorRT) → le régénérer sur toute autre machine.
      - Export via une **venv dédiée** `~/.venvs/yolo-export` (ultralytics + torch,
        5,2 Go) pour ne pas alourdir/casser le Python système. À l'exécution la GUI
        n'a besoin QUE de tensorrt + cuda-bindings + numpy + cv2 — ni torch ni
        ultralytics. `cuda-bindings` installé en user site (`~/.local`, pas dans /usr).
      - `gui/detector.py` : `YoloTRT` (letterbox → TensorRT → NMS → coordonnées
        source) + `DetectorThread` à 10 fps, **hors thread Qt** (déjà saturé).
      - **Perf mesurée : 17,6 ms/inférence (57 inf/s)** ; justesse validée sur
        l'image de référence (4 personnes + 1 bus, scores 0,84-0,89).
      - GUI : bouton « Détection », boîtes + étiquettes incrustées sur le flux 0.
- [x] Détection vérifiée sur scène réelle (validé user 2026-08-16)
- [~] **Follower** (suivi de cible) — `gui/follower.py` + câblage GUI (2026-08-16)
      - Logique PURE et testée hors robot (`tests/test_follower.py`, 7 cas) :
        choix de la cible (la plus grande = la plus proche, critère stable),
        rotation proportionnelle bornée + zone morte, distance estimée par la
        hauteur apparente de la boîte (méthode retenue — le stéréo est abandonné).
      - **Sécurité** : homme-mort obligatoire. Le module ne s'auto-autorise
        jamais ; c'est l'appelant qui décide. Vérifié : rien n'est envoyé sans
        maintien, cible perdue ou relâchement → `walkclear`+`setclear` immédiats.
      - Mode ORIENT par défaut (pivote seulement, ne se déplace pas) ; FOLLOW
        (avance/recule) implémenté et testé mais à activer après validation robot.
      - **Homme-mort sur la MANETTE : L2** (fait 2026-08-16). Les 13 boutons du
        DS4 étaient tous pris → réaffectation raisonnée : une gâchette se
        maintient (homme-mort), un clic suffit à une bascule. Donc L2 (ex-`keep`)
        → homme-mort, `keep` → R3 (ex-`beep`), `beep` → clic du TOUCHPAD.
        Le touchpad est un device evdev distinct : le thread l'ouvre en plus et
        l'ajoute à son `select()` (facultatif — son absence ne casse rien).
        Le bouton « SUIVI (maintenir) » de la GUI reste disponible en parallèle.
      - **NON VALIDÉ SUR ROBOT** : à tester robot surélevé/pattes en l'air d'abord.
- [ ] Éventuel : panel listant les détections

**Placement physique** : une caméra à l'avant de l'hexapod (IMX219, HFOV 110°).
La seconde reste montée mais n'est ni ouverte ni alimentée par la GUI.

## Immédiat

- [x] **Lecture `servo_calibration.json` côté C++** au démarrage ✅ (2026-06-22, commits abbd781 + cf529e4)
  - `IKSolver::load_calibration()` parse le JSON au boot (parser maison, fallback sur défauts compilés)
  - Bonus : hot-reload à chaud via commande TCP `reloadcalib` + bouton GUI « Appliquer au moteur » (sans restart)
- [ ] **Walk engine complet** (la version actuelle est basique)
  - [x] **Body transform `body_pose_` → pieds** (2026-06-22) — `apply_body_transform` n'est
        plus un stub : applique l'inverse de la pose corps aux foot_targets avant l'IK
        (`R^T·(foot − T)`, rotation [-1,1]→rad via `MAX_BODY_*_DEG`, translation XY en mm,
        Z exclu = convention foot.z). Débloque le **stick droit** (orientation corps). Nouveau
        helper `Vec3D::rotated_euler_inv` + tests (test_vec3d, test_body_transform). **À valider robot.**
  - [x] **Body oscillation (8 modes)** (2026-06-22) — `BodyOscillation::compute` (pure, testée :
        test_body_oscillation) port de `WalkGait.computeBodyOscillation`. Câblée dans `tick()` :
        ajoutée à la pose corps pendant la marche, scalée par `anim_factor * OSC_AMPLITUDE_GAIN`,
        indexée par `osc_mode_`. **Itéré robot** : amplitudes Java (60-90mm) beaucoup trop fortes
        → gain global `OSC_AMPLITUDE_GAIN=0.15` (walk_engine.h). **Décision user : oscillation OFF
        sur STANDARD/CUSTOM** (`anim_factor=0`) — le standard marche plus propre sans (cosmétique
        qui gêne la foulée) ; réservée aux modes terrain (OFFROAD garde 1.0). Reste à tuner
        l'amplitude sur offroad. Mode 0 "dynamique" Java non reconstruit (= neutre).
  - [x] Transitions de pose lissées : sit/stand + block via **record+replay** (2026-06-22, commits f2f1c30 + ed717db) — enregistre l'entrée smooth, rejoue inversée pour la sortie
  - [ ] Utilisation des touch sensors en mode offroad (lift+ si pas de contact)
  - [ ] Vraie implementation des gaits ripple, wave, amble, ripple_ext, sequential
- [ ] **Actions manquantes** de l'app originale :
  - [x] `bounce` — wiggle "provocation" (oscillation Z sinusoïdale), validé robot (2026-06-22, c98bdbb)
  - [ ] `jump` — saut : ébauche reportée (risque méca, non validé)
  - [ ] `level` — mise à niveau du corps (nécessite IMU)
  - [ ] `crab` — déplacement latéral
  - [ ] `keep` — maintien de position (désactive toute commande)
  - [~] `autosit` — abandonné (contredit la décision "V/I purement indicatifs, pas d'action auto")
- [x] **Joystick droit** (2026-06-22, câblé + routé + validé robot) — `body_pose_` appliqué aux
      pieds via `apply_body_transform` (Euler inverse), **fix d'axes** (yaw→rx, roll→ry, pitch→rz)
      et **routage contextuel** (cf. CLAUDE.md "Routage du stick droit") :
      - standard/race : stick droit X = **steering** (`-yaw`, signe inversé validé) → tourne sur
        soi à l'arrêt, courbe en marche. Lever/pencher = ignoré.
      - keep (observation) : stick droit = orientation corps (yaw + haut/bas) pour viser.
      Reste à tuner : vitesse de rotation sur place ; `MAX_BODY_*_DEG` (amplitude viser en keep).
      TODO séparé : re-router le stick droit en mode crab (latéral).

## Améliorations GUI

- [ ] **Charger les positions servo** quand on ouvre l'onglet Test Servos
  - Actuellement les sliders partent toujours au mid
  - Devrait lire les PWM actuels via GET et initialiser les sliders
- [ ] **Presets de poses** personnalisables (sauvegarde/chargement JSON)
- [ ] **Indicateur de connexion gamepad** (icône + nom de la manette)
- [ ] **Vue 3D améliorée** :
  - Charger un vrai mesh STL/OBJ du robot au lieu des boxes
  - Ombres dynamiques
  - Skybox ou environnement plus travaillé
- [ ] **Graphiques temps réel** tension/courant (QChart ou pyqtgraph)
- [ ] **Mode tactile / tablette** : boutons plus gros, optimisé touch
- [ ] **Raccourcis clavier** : flèches pour marche, espace pour stand, etc.
- [ ] **Traduction** : FR/EN selon préférence

## Capteurs futurs

- [ ] **IMU LSM6DS3** (accéléro + gyro 6 axes)
  - Lecture I2C depuis la RPi
  - Calcul roll/pitch/yaw
  - Action `level` (mise à niveau automatique)
  - Compensation terrain pour la marche offroad
- [ ] **Radar HLK-LD2450** mmWave
  - Lecture UART (9600 bauds)
  - Tracking jusqu'à 3 cibles (position, vitesse, distance)
  - Détection de présence/mouvement
- [ ] **AI HAT+ 2** (Raspberry Pi AI Kit)
  - Détection visage/objets
  - Comportements autonomes (suivre, patrouiller)
  - Face tracking (commande `delta=` déjà dans le protocole)
- [ ] **LoRa** pour contrôle longue portée
  - Module via commandes AT (9600 bauds)
  - Protocole allégé pour bande passante limitée

## Fiabilité

- [ ] **Watchdog walk engine** : détecter si la boucle 100Hz se plante
- [ ] **Reconnexion série auto** si le Servo2040 se déconnecte/rebranche
- [ ] **Shutdown propre GUI** sur Ctrl+C / fermeture fenêtre
- [ ] **Tests unitaires Python** (pytest sur gui/, controller/)
- [ ] **CI GitHub Actions** : compilation C++ + tests + lint Python
- [ ] **Gestion d'erreurs** : serial timeout, TCP disconnect, etc.
- [ ] **Logs persistants** : fichier rotatif avec niveau (INFO/WARN/ERROR)

## Nice-to-have

- [ ] **LEDs WS2812** du Servo2040 (6 LEDs adressables)
  - Indicateur de statut coloré (mode, batterie, erreur)
  - Animation au démarrage
- [ ] **Interface web** légère (FastAPI + websockets) en alternative au Qt
  - Contrôle depuis smartphone sans app
  - Visualisation capteurs/caméra dans navigateur
- [ ] **Commande vocale** via micro RPi (speech-to-text local)
- [ ] **Enregistrement de sessions** : trajectoire, capteurs, vidéo
- [ ] **Mode autonome** :
  - Patrouille programmée
  - Évitement d'obstacles (avec radar/capteurs)
  - Recharge automatique (détection station)
- [ ] **Écran OLED** sur le robot (I2C, status local)
- [ ] **Simulateur** : physique simple pour tester sans hardware
- [ ] **Mobile app** : Android/iOS pour contrôle à distance

## Bugs connus

- [ ] **Mode QUAD incorrect** (constaté 2026-06-22, non bloquant) : en quadrupède, mauvaise
      patte levée, mauvaise position, et pas de déplacement. Les TRANSITIONS vers/depuis quad
      sont OK ; c'est le mode/gait quad lui-même (L2/R2 désactivées, marche à 4 pattes) qui est
      faux. À reprendre.
- [ ] L'onglet Test Servos ne met pas à jour les sliders quand on reçoit les positions
      depuis le C++ (elles sont affichées dans la vue 3D mais pas dans les sliders)
- [~] ~~Le walk engine envoie des positions à ~142Hz même sans input~~ — VOULU désormais
      (recalcul IK/SET à chaque tick pour empêcher les femurs de saguer sous charge ; phase
      gateée sur has_input OR any_swinging pour éviter la marche sur place — cf. CLAUDE.md)

## Documentation

- [ ] Schéma de câblage complet (au-delà de wiring-diagram-servo2040.png)
- [ ] Tutoriel calibration servos pas à pas
- [ ] Guide de déploiement sur RPi5 vierge
- [ ] Vidéo démo
