#pragma once

#include "vec3d.h"
#include "ik_solver.h"
#include "gait_engine.h"
#include "serial_comm.h"
#include "body_oscillation.h"

#include <array>
#include <atomic>
#include <chrono>
#include <deque>
#include <vector>
#include <mutex>
#include <thread>
#include <functional>

// Entrée joystick normalisée [-1.0, 1.0]
// Sémantique réelle (utilisée dans compute_landing_target/compute_stance_position) :
//   x = composante "droite/gauche" du push appliqué au pied (positif → foot pousse
//       à droite → body avance à droite après inversion stance).
//   y = composante "avant/arrière" (positif → body avance).
//   rotation = yaw (positif = rotation horaire vue de dessus).
// Convention alignée avec le repère corps (X=droite, Y=avant). Les commandes TCP
// walk1:X,Y placent le 1er argument dans .x et le 2ème dans .y.
struct JoystickInput {
    double x;        // gauche/droite (body frame X)
    double y;        // avant/arrière (body frame Y)
    double rotation; // rotation yaw
};

// Pose du corps (translations en mm, rotations en radians)
struct BodyPose {
    double x;     // translation X
    double y;     // translation Y
    double z;     // translation Z (hauteur)
    double roll;  // rotation X
    double pitch; // rotation Y
    double yaw;   // rotation Z
};

// État complet pour télémétrie
struct WalkState {
    std::array<Vec3D, 6> foot_positions;
    std::array<LegAngles, 6> leg_angles;
    std::array<int, 18> servo_pulses;
    std::array<bool, 6> swing_active; // true = patte en l'air
    BodyPose body;
    GaitType gait;
    double cycle_pos;
    bool walking;
    bool torque_on;
};

// Snapshot capteurs mis à jour par le heartbeat (SET + GET rotatif interleaved
// comme le thread z0/e de l'app Java — voir chica_java/.../GaitThread.java).
struct SensorSnapshot {
    double voltage;                      // Volts
    double current;                      // Amps (valeur absolue)
    std::array<bool, 6> touch;           // L1,L2,L3,R1,R2,R3
    std::array<int, 18> servo_positions; // PWM us lus (registres 0-17)
    bool valid;                          // au moins une lecture completee
};

class WalkEngine {
public:
    // Constantes du walk engine (CLAUDE.md)
    // Heartbeat a 142Hz (7ms) — calque exact du thread z0/e de l'app Java
    // (chica_java/.../GaitThread.java:runHeartbeat). Decorrelle de la periode
    // PWM 50Hz (20ms) pour eviter le hachage de pulses audible.
    static constexpr double UPDATE_RATE_MS     = 7.0;     // ~142 Hz
    static constexpr double DEADZONE           = 0.03;
    // Filtre passe-bas 1er ordre sur l'input joystick, applique par tick.
    // Port exact de m.f(mVar2, mVar3, 0.05, mVar2) dans z0/e case 0 (Java),
    // Filtre passe-bas symétrique sur l'input joystick (acc + dec).
    // Port Java m.f(.., 0.05). Time constant ~140ms à 142Hz.
    static constexpr double INPUT_FILTER_ALPHA = 0.05;
    static constexpr double SWING_MARGIN       = 0.12;
    static constexpr double LIFT_BLEND         = 12.0;
    // Amplitude d'un pas : stance et landing utilisent tous deux
    // MAX_REACH * SPREAD_FACTOR = 45mm → stride total ~90mm par cycle.
    // Les anciens PUSH_FACTOR (4.0) et PROGRESS_FACTOR (0.333) ont été retirés
    // (étape 1.5) : ils provoquaient une désynchronisation landing/stance
    // (amplitudes 45mm vs 40mm, sens stance inversé) → saut XY 85mm à chaque
    // landing et coxa qui claque visuellement.
    static constexpr double MAX_REACH          = 30.0;    // mm
    static constexpr double SPREAD_FACTOR      = 1.5;
    static constexpr double STEP_TIME_MS       = 1000.0;
    static constexpr double DISTANCE_THRESHOLD = 4900.0;  // mm²
    // Étape 1.9 — durée de la transition auto-stand (retour à home_positions
    // en fin de mouvement). Déclenchée quand walk + swings + filtre input
    // sont tous redescendus à zéro après un release. Preempt-able par un
    // re-press du joystick (set_walk_input clear la queue dans ce cas).
    static constexpr double AUTO_STAND_DURATION_MS = 500.0;

    // --- Failsafe pilote (PLAN_DEPORT_VIDEO étape 1) ---
    // Le "pilote" est le dernier client TCP à avoir envoyé une commande de
    // mouvement/pose (note_pilot_command). Deux coupures → walkclear+setclear :
    //   1. déconnexion TCP du pilote (note_client_disconnect) — corrige le 2.5 ;
    //   2. watchdog de fraîcheur : coupé après PILOT_TIMEOUT_MS sans signe de
    //      vie, armé UNIQUEMENT si le pilote s'annonce par des battements
    //      "beat" (note_pilot_beat). Piège 2.6 : les clients existants
    //      (gamepad.py, GUI) dédupliquent — stick à fond = plus aucun paquet —
    //      donc un watchdog non gaté les couperait précisément en ligne
    //      droite. Eux ne battent pas → jamais armé → jamais coupés.
    static constexpr double PILOT_TIMEOUT_MS = 600.0;  // 3 battements manqués à 5 Hz

    // --- Pose corps (stick droit + body oscillation) ---
    // body_pose_.roll/pitch/yaw sont des valeurs de stick NORMALISÉES [-1, 1]
    // (la manette/joystick envoient l'axe brut deadzoné — cf. controller/gamepad.py
    // `setrotate:{rot}` / `setdive:{pitch}`). On les convertit en radians via ces
    // max-angles avant l'IK : roll_rad = body_pose_.roll * MAX_BODY_ROLL_DEG·π/180.
    // Conservateurs au départ (pied doit rester atteignable par l'IK, servos pas
    // en butée) — augmenter si on veut un body tilt plus marqué. Le signe d'un
    // axe se renverse en passant le max en négatif (tuning robot).
    static constexpr double MAX_BODY_ROLL_DEG  = 18.0;
    static constexpr double MAX_BODY_PITCH_DEG = 18.0;
    static constexpr double MAX_BODY_YAW_DEG   = 22.0;

    // Calibration GLOBALE de l'amplitude de la body oscillation. Les amplitudes
    // portées du Java (60/50/40 mm de translation, 12-15° de rotation dans
    // BodyOscillation::compute) sont calées pour le robot d'origine et BEAUCOUP
    // trop fortes pour le nôtre : à 1.0 le corps lurche ~90mm/cycle = autant que
    // toute la foulée → le robot "danse" sur place au lieu de marcher. Ce gain
    // multiplie le scale passé à compute (en plus de l'anim_factor du mode, qui
    // reste l'intention relative : standard vivant, race=0 plat). Monter vers
    // ~0.3 pour plus de vie, descendre si encore trop. UN seul bouton global.
    static constexpr double OSC_AMPLITUDE_GAIN = 0.15;

    // Callback appelé après chaque update (pour télémétrie)
    using UpdateCallback = std::function<void(const WalkState&)>;

    WalkEngine();
    ~WalkEngine();

    // Démarrer/arrêter la boucle 100Hz
    void start(SerialComm* serial = nullptr);
    void stop();
    bool is_running() const { return running_; }

    // Commandes de mouvement (thread-safe)
    void set_walk_input(double x, double y);
    void set_rotation(double r);
    void set_walk_input_rotation(double x, double y, double r);
    void clear_walk();

    // Contrôle du corps (thread-safe)
    void set_body_xy(double x, double y);
    void set_body_z(double z);
    void set_body_dive(double pitch, double roll);
    void set_body_rotate(double yaw);
    void clear_body();

    // Failsafe pilote (thread-safe, appelées depuis les threads TCP — cf.
    // main.cpp et le bloc PILOT_TIMEOUT_MS plus haut pour la sémantique).
    void note_pilot_command(int client_id);     // commande de mouvement reçue
    void note_pilot_beat(int client_id);        // battement "beat" reçu
    void note_client_disconnect(int client_id); // déconnexion d'un client

    // Gait
    void set_gait(GaitType type);

    // Mode
    void set_mode_params(double step_height, double speed_mult, double step_time_ms);

    // --- Transitions de pose lissées (port de jadx/p3/a.java) ---
    //
    // Trois primitives modelées sur p3.a.l(), p3.a.C(), p3.a.k() :
    //   - queue_pose_transition() : porte les 6 pieds + body Z vers une cible
    //     sur une durée fixée (lerp wall-clock linéaire). Port de p3.a.l().
    //   - queue_body_z_transition() : translate uniquement body Z (feet fixes).
    //     Port de p3.a.k().
    //   - enter_block() / exit_block() / apply_mode_smooth() : séquences
    //     prédéfinies construites à partir des deux primitives ci-dessus.
    //
    // Tant qu'une transition est en cours, le walk est désactivé (input ignoré).
    //
    // --- Politique de queue (Option B — preempt sélectif) ---
    //
    // Le Java (p3/a.java + z0/o.java) utilise une sémantique "preempt avec
    // guards" : une nouvelle transition interrompt la précédente (d() appelle
    // explicitement c(false)/a(false, false) pour annuler block_enter /
    // block_animation avant de procéder). Le lock synchronized est uniquement
    // utilisé pour snapshot court, pas comme FIFO implicite.
    //
    // Notre port C++ expose le choix via le param `preempt` :
    //   - preempt=true  → clear() la queue existante puis push_back. Utilisé
    //                     pour les commandes user externes (apply_mode_smooth,
    //                     1ère phase de enter_block / exit_block, raise/drop
    //                     L2/R2 lors d'une transition quad).
    //   - preempt=false → push_back simple (append FIFO). Utilisé pour
    //                     enchaîner des steps compound internes (2ème phase
    //                     d'un block enter/exit, apply_mode_smooth chaîné
    //                     derrière un raise/drop quad).
    //
    // Raison de ne PAS faire preempt partout : certains flows sont compound
    // atomiques (raise L2/R2 700ms puis apply_mode_smooth 400ms pour une
    // transition quad), et un preempt systématique casserait l'enchaînement
    // (le 2ème push clearerait le 1er). Le split preempt-first / append-next
    // préserve à la fois la réactivité user-facing et les séquences compound.

    void queue_pose_transition(const std::array<Vec3D, 6>& target_feet,
                               double target_body_z,
                               double duration_ms,
                               bool preempt = false);
    void queue_body_z_transition(double target_body_z, double duration_ms,
                                 bool preempt = false);

    // Port de p3.a.C(legs, radius, foot_z, corner, elong, duration_ms) :
    // calcule la position radiale (via IKSolver::compute_radial_feet) puis
    // queue une transition où SEULES les pattes dont leg_mask[i]=true bougent
    // vers leur cible. Les autres pattes gardent leur foot_target courant.
    // Utilisé pour raise/drop sélectif L2/R2 lors d'une transition quad.
    void queue_radial_transition(const std::array<bool, 6>& leg_mask,
                                 double radius, double foot_z,
                                 double corner_deg, double elong,
                                 double duration_ms, bool preempt = false);

    // Séquence block (port de jadx/z0/o.java:115-156 c(true/false))
    // is_in_block() est utilisé par command_parser pour décider s'il faut exit_block
    // avant de changer de mode.
    //
    // Note : l'app Java utilise (coxa=0, femur=90°, tibia=90°) pour toutes les
    // pattes, ce qui donne un "éventail hexagonal" — chaque patte pointe
    // radialement depuis son hip. L'utilisateur souhaite plutôt que les tibias
    // soient parallèles au tibia central (L2/R2) et plus repliés. Pour obtenir
    // cela, on utilise une coxa par patte qui annule la direction du hip, et
    // un tibia plus petit (plus replié).
    //
    // Constantes de la pose curl — modifier pour tuning visuel.
    // BLOCK_CURL_FEMUR_DEG : angle femur en degrés (90 = femur vertical).
    // BLOCK_CURL_TIBIA_DEG : angle interior knee en degrés (petit = replié).
    // La coxa est auto-calculée à partir de la géométrie (hip_y/hip_x) pour
    // aligner chaque patte avec le plan central (tibias parallèles entre eux).
    static constexpr double BLOCK_CURL_FEMUR_DEG = 170.0;  // Past vertical, clamp etendu +250 PWM
    static constexpr double BLOCK_CURL_TIBIA_DEG = 15.0;   // Tibia replie (interior 30deg)

    void enter_block(double radius, double corner_deg, double elong,
                     double body_lift, double speed_factor);
    void exit_block(double target_radius, double target_corner, double target_elong,
                    double target_body_lift, double speed_factor);
    bool is_in_block() const;

    // Changement de mode smooth (port de jadx/z0/o.java:273-351 i())
    // - Met à jour les constantes globales (step_lift, speed_factor, anim_factor)
    // - Recalcule les home_positions via compute_radial_feet
    // - Si le robot est debout (stand), queue une transition body Z vers body_lift
    // preempt=true (défaut) : commande user directe (ex: standard→race sans
    // intermédiaire quad). Clear la queue + push la transition stance.
    // preempt=false : chaînée derrière une transition radiale déjà queued
    // (ex: quad→standard drop L2/R2 puis apply_mode_smooth pour la nouvelle
    // géométrie). Append FIFO.
    void apply_mode_smooth(double radius, double corner_deg, double elong,
                           double body_lift, double step_lift,
                           double speed_factor, double anim_factor,
                           int anim_mode, GaitType gait,
                           bool preempt = true);

    // Hauteur du pied raise pour L2/R2 pendant l'entrée quad (frame corps).
    // Java : pose.C(raisedLegs, ..., 120*j.f7124c + LEG_CONNECTION_Z, ...) =
    //   120*1.0 + (-10) = 110 en monde. Notre compute_radial_feet passe cette
    //   valeur directement dans foot_target.z (body frame). Sur robot
    //   STANDARD (body_lift=40), 110 body frame = 150 world z = pieds ~190mm
    //   au-dessus de la stance (-40 world) — visuellement bien en l'air.
    static constexpr double QUAD_RAISE_RADIUS_DELTA = 40.0;
    static constexpr double QUAD_RAISE_BODY_Z       = 110.0;
    static constexpr double QUAD_RAISE_CORNER_DEG   = 80.0;
    static constexpr double QUAD_RAISE_ELONG        = 1.0;
    static constexpr double QUAD_RAISE_DURATION_MS  = 700.0;

    // --- Transitions compound quad (port z0/o.java:i() lignes 285-330) ---
    //
    // Entrée quad (autre mode → QUADRUPED) :
    //   Phase 1 (700ms/speed_factor, preempt) : lève SEULES L2 et R2 à la
    //     position haute (radius+40, z=QUAD_RAISE_Z_BODY, corner=80°, elong=1).
    //     Java : pose.C(raisedLegs, STD.radius+40, 120*j.f7124c + LEG_CONN_Z, 80°, 1, duration).
    //   Phase 2 (400ms/speed_factor, append) : met à jour step_lift / speed /
    //     anim / gait, puis queue la transition vers le nouveau home du mode
    //     QUAD pour L1/L3/R1/R3 ; L2/R2 restent au home "raised" (home_positions_
    //     est override pour ces deux pattes, et le gait QUAD les désactive dans
    //     sa phase table, donc compute_foot_positions les laisse à home = raised).
    //
    // Sortie quad (QUADRUPED → autre mode) :
    //   Phase 1 (700ms/speed_factor, preempt) : redescend L2 et R2 vers la
    //     stance radiale du nouveau mode (Java : pose.C(raisedLegs, newMode.radius,
    //     LEG_SITTING_Z, newMode.corner, newMode.elong, duration)).
    //   Phase 2 (400ms/speed_factor, append) : apply_mode_smooth pour toutes
    //     les pattes (L2/R2 reviennent dans le gait actif via la phase table
    //     du nouveau mode).
    //
    // Le sending_active_ doit être actif pour que les transitions soient
    // queued ; sinon on se contente de mettre à jour les constantes du mode
    // (comportement cohérent avec apply_mode_smooth).
    void apply_mode_quad_entry(double radius, double corner_deg, double elong,
                               double body_lift, double step_lift,
                               double speed_factor, double anim_factor,
                               int anim_mode, GaitType gait);
    void apply_mode_quad_exit(double radius, double corner_deg, double elong,
                              double body_lift, double step_lift,
                              double speed_factor, double anim_factor,
                              int anim_mode, GaitType gait);

    // Posture courante du robot. Mise a jour par stand/sit/stop_sending pour
    // que la GUI puisse synchroniser le bouton actif sans avoir besoin
    // d'intercepter les commandes TCP. NONE = aucune commande de pose
    // recente (posclear ou jamais set).
    enum class Stance { NONE, STAND, SIT };
    Stance current_stance() const;
    static const char* stance_name(Stance s);

    // Snapshot des inputs courants (raw, pas filtres) pour la sync GUI.
    // Permet au joystick virtuel de refleter ce que la manette envoie.
    struct InputSnapshot {
        double walk_x;     // [-1, 1] lateral (stick gauche)
        double walk_y;     // [-1, 1] forward (stick gauche)
        double walk_rot;   // [-1, 1] rotation de marche effective (input_.rotation)
        // Stick DROIT tel qu'envoyé par la manette/GUI (valeurs brutes), et non
        // body_pose_ : hors keep le stick droit est routé vers le steering, donc
        // body_pose_.yaw/pitch y sont nuls. Le pad body de la GUI doit malgré
        // tout suivre le stick physique.
        double body_yaw;   // [-1, 1] stick droit X
        double body_pitch; // [-1, 1] stick droit Y
    };
    InputSnapshot current_inputs() const;

    // Actions
    void go_home();    // Position debout (stand) via IK
    void stand();      // Alias de go_home — position debout standard
    void sit();

    // Animations one-shot construites sur la queue de transitions. body_pose_.z
    // n'agit pas sur l'IK (la hauteur corps vient de foot.z, cf. solve_and_send),
    // donc bounce/jump oscillent le Z des PIEDS. Constantes tunables ci-dessous.
    void bounce();   // Wiggle : montées/descentes rapides du corps (provocation de jeu)
    void jump();     // Accroupi puis détente verticale rapide (hop)

    // Bounce (wiggle) — trajectoire sinusoïdale échantillonnée (smooth), réglable.
    static constexpr double BOUNCE_AMPLITUDE_MM    = 6.0;   // ampli Z (doux — validé)
    static constexpr double BOUNCE_CYCLE_MS        = 90.0;  // durée d'un cycle (plus rapide)
    static constexpr int    BOUNCE_CYCLES          = 3;     // nb d'oscillations
    static constexpr int    BOUNCE_STEPS_PER_CYCLE = 6;     // échantillons sinus / cycle (≥~2 ticks/pas)
    // Jump — accroupi (corps bas) → détente (corps haut) → réception.
    static constexpr double JUMP_CROUCH_MM = 20.0;
    static constexpr double JUMP_EXTEND_MM = 35.0;
    static constexpr double JUMP_CROUCH_MS = 200.0;
    static constexpr double JUMP_PUSH_MS   = 100.0;  // détente rapide
    static constexpr double JUMP_SETTLE_MS = 220.0;

    void toggle_torque();
    void toggle_crab();   // mode crabe (toggle) : stick gauche → latéral SEUL (pas d'avant/arrière)
    void toggle_keep();   // maintien (toggle) : stick gauche figé (pattes), seul le stick droit (body) actif
    // Force l'etat torque (relay ON/OFF + flag interne). Utilise par les
    // commandes TCP directes "torque_on"/"torque_off" pour que l'etat interne
    // reste synchronise avec le relay quand on bypasse toggle_torque().
    void set_torque_state(bool on);
    bool is_torque_on() const;
    void stop_sending();   // Arrete l'envoi de positions (posclear)
    bool has_pending_transitions() const;

    // Recharge la calibration servo depuis servo_calibration.json a chaud (sans
    // restart). Thread-safe : execute sous mutex_, donc aucune course avec le
    // heartbeat qui lit SERVO_CALIB. Recalcule les PWM de la pose courante pour
    // que le changement soit visible immediatement (telemetrie + servos si
    // actifs). Renvoie false si le fichier est absent/illisible (la calib
    // precedente est conservee).
    bool reload_calibration();

    // État (thread-safe)
    WalkState get_state() const;
    void set_update_callback(UpdateCallback cb);

    // Snapshot capteurs mis a jour par le heartbeat (GET rotatif, ~24Hz par type).
    // Thread-safe. Retourne valid=false tant qu'aucune lecture n'a reussi.
    SensorSnapshot get_latest_sensors() const;

    // Accès direct aux sous-modules
    const IKSolver& ik_solver() const { return ik_; }
    const GaitEngine& gait_engine() const { return gait_; }

    // Un seul tick (pour les tests, pas thread-safe)
    void tick(double dt);

private:
    IKSolver ik_;
    GaitEngine gait_;
    SerialComm* serial_;

    // État protégé par mutex
    mutable std::mutex mutex_;
    JoystickInput input_;
    // Entree filtree (passe-bas 5%/tick) — port du m.f(v, vTarget, 0.05)
    // du Java. vel_mag et foot targets utilisent filtered_input_ pour des
    // accelerations/decelerations smoothes. Le gate allow_new_lifts et la
    // detection "user presse le stick" utilisent `input_` brut (pour eviter
    // de nouveaux liftoffs pendant la decay du filtre apres release).
    JoystickInput filtered_input_;
    BodyPose body_pose_;
    // Valeurs BRUTES du stick droit (setrotate / setdive) telles que reçues.
    // Servent UNIQUEMENT à la sync GUI (joystick virtuel) : elles ne pilotent
    // rien. Nécessaires parce que le stick droit est routé selon le contexte
    // (steering → input_.rotation hors keep ; pose corps → body_pose_ en keep),
    // donc body_pose_.yaw/pitch valent 0 hors keep et le pad body de la GUI
    // resterait figé au centre alors que l'utilisateur bouge bien le stick.
    double body_input_yaw_   = 0.0;
    double body_input_pitch_ = 0.0;
    // Failsafe pilote : client dont l'input est actuellement latché (-1 = aucun),
    // watchdog armé si ce pilote s'est annoncé par battement, et date du dernier
    // signe de vie du pilote (commande de mouvement OU battement).
    int pilot_client_ = -1;
    bool pilot_watchdog_armed_ = false;
    std::chrono::steady_clock::time_point pilot_last_sign_{};
    Stance stance_ = Stance::NONE;
    double step_height_;     // mm, hauteur de levée des pattes
    double speed_mult_;      // multiplicateur de vitesse
    double step_time_ms_;    // durée d'un pas
    // Body oscillation (port WalkGait.computeBodyOscillation, cf. body_oscillation.h).
    // anim_factor_ = multiplicateur d'amplitude du mode (j.f7131j) : 1.0 standard,
    //   0.0 race (oscillation invisible). Passé comme `scale` à BodyOscillation::compute.
    // osc_mode_ = index 0-7 du pattern d'oscillation du mode (ModeParams::anim_mode).
    // Mis à jour à chaque changement de mode (apply_mode_smooth/quad_*).
    double anim_factor_ = 1.0;   // STANDARD par défaut
    int    osc_mode_    = 1;     // STANDARD = pitch + lateral
    bool torque_on_;         // relay alimentation servos (ne controle PAS l'envoi)
    bool sending_active_;    // true = le walk engine envoie des positions
    bool block_active_;      // flag "en mode block" (port de z0.o.f7151c)
    bool crab_active_ = false;  // mode crabe : stick gauche → latéral (X) seul, Y/rotation ignorés
    bool keep_active_ = false;  // maintien : stick gauche (walk) ignoré, pattes figées ; body (stick droit) libre
    // Étape 1.9 — flags pour l'auto-stand (retour smooth à home_positions
    // en fin de mouvement). was_active_ tracke (user_pressing || any_swinging
    // || has_input) au tick précédent pour détecter le front descendant.
    // retract_active_ marque la transition auto-stand comme telle pour que
    // set_walk_input puisse la preempt si user re-press.
    bool was_active_;
    bool retract_active_;

    // Graceful start au re-press depuis état figé (post-release).
    // Sans ce mécanisme, compute_stance_position renvoie home + move(filtered≈0)
    // = home, donc foot_targets saute de la position figée à home en 1 frame
    // au re-press → "reset position de base avant repart" visible.
    // Au moment du re-press (transition input zéro → non-zéro), on capture
    // offset = foot_courant - home, et compute_foot_positions utilise
    // effective_home = home + offset * (1-t) avec t blend 0→1 sur 500ms.
    // Le pied démarre depuis sa position figée et converge naturellement
    // vers le pattern walk normal. Aucun saut visible.
    std::array<Vec3D, 6> home_offset_;
    double home_offset_t_;
    bool home_offset_active_;
    static constexpr double HOME_OFFSET_BLEND_DURATION_S = 0.5;

    // Stance frozen au re-press depuis idle. Sans ça, dès le 1er tick post
    // re-press, compute_stance_position reecrit foot_targets vers
    // home + move*coef → saut de la position figée à la position nominale
    // du cycle gait = "passage par position mid" visible. Avec stance_frozen,
    // les pattes en stance restent à leur position figée jusqu'à ce qu'elles
    // décollent (1er liftoff de la patte). Au liftoff, swing_from = foot_figé,
    // swing_landing = home + full_move, le pied fait un vrai swing vers la
    // position cycle. Après atterrissage, stance_frozen levé → cycle normal.
    std::array<bool, 6> stance_frozen_;

    // Étape 1.9 (redéfinie 2026-04-28) : transition smooth go_home depuis
    // une position figée. Pendant que ce flag est true, set_walk_input/
    // set_rotation ignorent les inputs (transition non-interruptible : si
    // user clique Home, il veut atteindre home, pas se faire interrompre
    // par un re-press accidentel). Le flag est levé à la fin de la
    // transition (process_transition après pop final).
    bool home_transition_active_ = false;
    static constexpr double GO_HOME_TRANSITION_MS = 500.0;  // durée tripod XY (sit) ; le stand utilise SIT_DESCENT_MS
    static constexpr double GO_HOME_SNAP_THRESHOLD_MM = 5.0;
    // Position sit : pieds rapprochés du corps (radius réduit) + relevés
    // (z proche de 0 dans repère corps). Le femur remonte vers le haut →
    // genoux relevés, vraie position "patte repliée" + corps qui touche
    // le sol (pas de jeu).
    // Sit pose explicite verrouillée (pose curl) : angles directs au lieu
    // de compute_radial_feet + IK inverse. Garantit femur relevé (vertical)
    // et tibia replié sans saut visible à la fin de la transition.
    //   coxa  = COXA_ATTACH[leg] → patte radiale standard, pwm = mid
    //   femur = 85° → bien relevé (presque vertical en software)
    //   tibia = 55° → replié vers l'intérieur, descend vers le sol
    // Tuner si la pose n'est pas idéale (femur trop bas, tibia coince, etc.)
    static constexpr double SIT_LOCKED_FEMUR_DEG = 170.0;  // max replié comme block
    static constexpr double SIT_LOCKED_TIBIA_DEG = 30.0;   // bien replié (block=15°)
    static constexpr double SIT_DESCENT_MS = 800.0;

    // Pose curl active : true tant qu'on est en pose extrême (block ou sit
    // replié) qui demande un clamp_margin PWM étendu de ±250 unités au-delà
    // de la calib ODS. Sans ça, le femur software=170° serait clampé à la
    // calib standard ne permettant que ~80° physique. Activé par enter_block
    // et sit() avant la transition curl, désactivé par go_home/exit_block.
    bool pose_curl_active_ = false;

    // Pose locked : verrouille les angles servo, bypasse l'IK inverse.
    // Utilisé pour les poses curl (BLOCK, sit explicite) où l'IK inverse
    // peut choisir une solution équivalente mathématiquement mais visu
    // différente (ex: femur 170° → IK choisit 90° avec tibia plus replié,
    // même position foot mais visu différente). Set par les PoseStep qui
    // ont lock_angles_after=true à leur fin. Reset par exit_block, sit,
    // go_home (sortie de pose locked).
    bool pose_locked_ = false;
    std::array<LegAngles, 6> locked_angles_{};

    // Positions des pieds (repère corps — le hip est soustrait au moment de l'IK)
    std::array<Vec3D, 6> foot_targets_;
    // Positions de repos
    std::array<Vec3D, 6> home_positions_;

    // Swing state (Java: swingFeet[] — non-null = en l'air)
    std::array<Vec3D, 6> swing_from_;     // Position au liftoff
    std::array<Vec3D, 6> swing_landing_;  // Cible d'atterrissage snapshottée
                                          // au liftoff (étape 1.8 G6b) — utilisée
                                          // quand user_pressing=false pour que
                                          // le swing en cours ne rétracte pas
                                          // pendant la decay de filtered_input_.
    std::array<bool, 6>  swing_active_;   // true = patte en l'air

    // Derniers résultats
    std::array<LegAngles, 6> last_angles_;
    std::array<int, 18> last_pulses_;
    std::array<double, 18> last_servo_angles_; // Angles degrés pour envoi série

    // Cache capteurs alimente par le GET rotatif dans loop() (1 GET tous les
    // 2 ticks, 3 types rotatifs → ~24Hz par type). Protege par sensors_mutex_
    // pour eviter de bloquer le heartbeat quand la GUI/TCP lit les valeurs.
    mutable std::mutex sensors_mutex_;
    SensorSnapshot latest_sensors_{};
    int sensor_rotor_{0};     // 0=touch, 1=power, 2=servo_pos
    uint64_t tick_count_{0};  // pour alterner SET-only / SET+GET

    // --- Queue de transitions de pose (port de p3.a.l) ---
    // Chaque étape interpole linéairement start → target sur duration_ms
    // (wall-clock elapsed). Quand elapsed >= duration, passe à la suivante.
    struct PoseStep {
        std::array<Vec3D, 6> target_feet;   // positions cibles pieds
        double target_body_z;                // translation Z du corps cible
        double duration_ms;                  // durée d'interpolation

        // Masque par patte : true = lerp/arc vers target, false = freeze
        // (la patte garde sa start position pendant toute la step). Utile
        // pour les transitions où certaines pattes restent au sol pour
        // soutenir le corps pendant que d'autres swing (ex : étape 1.9
        // tripod retour à home).
        std::array<bool, 6> animate_leg{{true, true, true, true, true, true}};

        // Si true, les pattes animées suivent une trajectoire arc (lift +
        // traverse + lower) au lieu d'un lerp linéaire au sol. Évite que
        // les pieds glissent sur le sol pendant la transition (frottement
        // → corps déplacé). Hauteur de lift = arc_lift_mm.
        bool use_arc{false};
        double arc_lift_mm{30.0};

        // Si true, à la fin de cette step, verrouille les angles servo à
        // lock_angles_data → bypasse l'IK inverse (cf. pose_locked_).
        // Utilisé pour BLOCK et sit explicite pour garantir la pose curl
        // (femur très haut, tibia très replié).
        bool lock_angles_after{false};
        std::array<LegAngles, 6> lock_angles_data{};

        // Si true, lerp directement les ANGLES au lieu des positions foot.
        // Évite que l'IK inverse passe par des solutions intermédiaires
        // où une articulation prend une position extrême transitoire (ex:
        // tibia "qui descend trop" pendant la transition vers sit replié).
        // start_angles est snapshotté au démarrage de la step.
        bool use_angle_lerp{false};
        std::array<LegAngles, 6> start_angles{};
        std::array<LegAngles, 6> target_angles{};

        // Snapshot pris au démarrage de l'étape (pour lerp)
        std::array<Vec3D, 6> start_feet;
        double start_body_z;
        std::chrono::steady_clock::time_point t0;
        bool started;
    };
    std::deque<PoseStep> transition_queue_;

    // --- Record + replay des transitions (sortie = entrée jouée à l'envers) ---
    // L'ENTRÉE (sit / enter_block) est smooth ; on enregistre sa trajectoire
    // d'angles frame par frame, et la SORTIE (stand / exit_block) la rejoue
    // INVERSÉE → sortie exactement aussi fluide que l'entrée, sans tuning manuel.
    // record_dst_ : buffer en cours d'enregistrement (null = pas d'enregistrement).
    // Chaque initiateur de transition le (re)positionne : sit→&sit_record_,
    // enter_block→&block_record_, stand/exit→nullptr (ils rejouent, n'enregistrent pas).
    std::vector<std::array<LegAngles, 6>>* record_dst_ = nullptr;
    std::vector<std::array<LegAngles, 6>> sit_record_;
    std::vector<std::array<LegAngles, 6>> block_record_;
    std::vector<std::array<LegAngles, 6>> replay_;   // frames à rejouer (déjà inversées)
    std::size_t replay_idx_ = 0;
    bool replay_active_ = false;
    std::array<Vec3D, 6> replay_final_feet_{};       // foot_targets_ posé à la fin du replay

    // Boucle
    std::atomic<bool> running_;
    std::thread loop_thread_;
    UpdateCallback update_callback_;

    void loop();
    // Watchdog de fraîcheur du pilote annoncé, évalué à chaque tick de loop()
    // (la boucle 142Hz est le battement le plus fiable du moteur — un thread
    // TCP coincé ne peut pas l'empêcher de couper). Edge-triggered : coupe une
    // fois, se désarme, un nouveau pilote/battement réarme.
    void check_pilot_freshness();
    // allow_new_lifts = false : ne declenche PAS de nouveau liftoff dans ce
    // tick (utilise apres release joystick pour laisser finir les swings en
    // cours sans entamer de nouveaux cycles).
    void compute_foot_positions(double dt, bool allow_new_lifts = true);
    Vec3D compute_swing_position(int leg_id, const Vec3D& home, double progress);
    Vec3D compute_stance_position(int leg_id, const Vec3D& home);
    Vec3D compute_landing_target(int leg_id, const Vec3D& home,
                                  double jx, double jy, double jr);
    // Applique la pose corps à une position de pied (repère corps) avant l'IK.
    // Transforme le pied planté (monde) dans le repère du corps déplacé :
    //   foot_ik = R^T · (foot - T)
    // où R = rotation Euler(roll, pitch, yaw) et T = (tx, ty, 0). C'est l'inverse
    // de la pose corps : on incline/translate le corps pendant que les pieds
    // restent plantés au sol. rotations en RADIANS, translations en mm. Le Z de
    // translation est volontairement exclu (la hauteur corps vit dans foot.z —
    // cf. CLAUDE.md "Convention foot.z en body frame"). No-op si pose nulle.
    Vec3D apply_body_transform(const Vec3D& foot,
                               double roll_rad, double pitch_rad, double yaw_rad,
                               double tx_mm, double ty_mm) const;
    void send_to_servos();
    void compute_stand_pulses();
    // Traite la transition courante en tête de queue. Retourne true si une
    // transition a été traitée dans ce tick (auquel cas le walk est skippé).
    bool process_transition();
    // Calcule les 18 PWM depuis les foot_targets + body Z courant, envoie aux servos.
    void solve_and_send();

    // Lissage
    static double smooth_step(double t);
    static double apply_deadzone(double val, double dz);

    // Étape 1.9 — helper appelé par set_walk_input/set_rotation/set_walk_input_rotation
    // après mise à jour de input_. Si une transition retract auto-stand est
    // en cours et que l'user re-press, clear la queue → walk reprend
    // depuis la position courante (preempt par re-press).
    // Caller doit déjà tenir mutex_.
    void preempt_retract_if_input();

    // Helper transition idle → active dans les setters d'input.
    // Caller doit déjà tenir mutex_.
    void handle_idle_to_active_transition();

    // Helper privé : queue les 2 phases tripod arc qui amènent toutes les
    // pattes à target_feet (xy + z) sans glissement au sol. Réutilisé
    // par go_home() et sit() pour différentes cibles. Caller doit déjà
    // tenir mutex_ ET avoir vidé transition_queue_.
    void queue_tripod_phases_to_target(const std::array<Vec3D, 6>& target_feet,
                                        double phase_duration_ms,
                                        double arc_lift_mm = 30.0);
};
