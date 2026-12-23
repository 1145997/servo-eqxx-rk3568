// walk_engine_transitions.cpp
//
// Définitions des méthodes WalkEngine liées aux transitions de pose lissées et
// aux actions de pose discrètes. Scindé de walk_engine.cpp pour la lisibilité ;
// toutes ces fonctions restent membres de WalkEngine (déclarées dans
// walk_engine.h) et sont compilées dans la même bibliothèque (hexapod_lib).
//
// Modèle de transitions : WalkEngine maintient une file std::deque<PoseStep>
// (transition_queue_) traitée step par step par process_transition() — qui, lui,
// vit dans walk_engine.cpp car appelé à chaque tick du heartbeat. Les primitives
// poussent des PoseStep dans cette file :
//   - queue_pose_transition()         : lerp des positions des pieds + body z
//   - queue_body_z_transition()       : translation body z seule (pieds figés)
//   - queue_radial_transition()       : cible radiale (compute_radial_feet) masquée
//   - queue_tripod_phases_to_target() : 2 phases tripod (3 pattes par phase, arc)
// Le paramètre preempt fixe la sémantique : true = clear la file puis push,
// false = append FIFO derrière les steps déjà en cours.
//
// Les actions de pose discrètes (go_home/stand/sit/bounce/jump/enter_block/
// exit_block/apply_mode_smooth/apply_mode_quad_*) construisent leurs séquences à
// partir de ces primitives.
//
// === INVARIANTS (à respecter pour toute nouvelle transition / mode) ===
//
//  1. foot_targets_ reflète TOUJOURS la pose réelle des pieds (repère corps).
//     Garanti même après une pose verrouillée : process_transition (walk_engine.cpp)
//     rafraîchit foot_targets_ = FK(locked_angles_) au moment du lock. Donc une
//     transition peut toujours partir de foot_targets_ sans risque de pose périmée
//     (c'était LE bug du stand/exit_block : foot_targets_ figé à la pose d'avant).
//
//  2. pose_locked_ (sit/block) : tant qu'il est true, tick()/solve_and_send sortent
//     locked_angles_ et IGNORENT l'IK et foot_targets_. Pour reprendre un contrôle
//     IK (exit_block, go_home, changement de mode), il faut le repasser à false
//     AVANT de queuer la transition. foot_targets_ étant déjà correct (cf. 1), la
//     transition démarre de la bonne pose.
//
//  3. pose_curl_active_ : étend le clamp PWM (block/sit curl, femur ~170°). Le
//     remettre false dès qu'on quitte la pose curl.
//
//  4. Symétrie sit<->stand : sit utilise un lerp d'ANGLES + lock ; le miroir exact
//     (stand fluide) reste à faire via record+replay de la descente, PAS du
//     hand-tuning de phases (cf. mémoire stand-inverse-descente-dur).

#include "walk_engine.h"

#include <chrono>
#include <cmath>
#include <algorithm>
#include <cstdio>

void WalkEngine::queue_pose_transition(const std::array<Vec3D, 6>& target_feet,
                                       double target_body_z,
                                       double duration_ms,
                                       bool preempt) {
    std::lock_guard<std::mutex> lock(mutex_);
    // Option B — preempt sélectif : si preempt=true, on clear la queue
    // existante avant de push. Sinon on append FIFO derrière les steps déjà
    // en cours (utile pour les séquences compound type block enter 2 phases,
    // ou raise L2/R2 suivi d'apply_mode_smooth). Cf. doc dans walk_engine.h.
    if (preempt) transition_queue_.clear();
    PoseStep step{};
    step.target_feet    = target_feet;
    step.target_body_z  = target_body_z;
    step.duration_ms    = duration_ms;
    step.started        = false;
    transition_queue_.push_back(step);
    // Activer l'envoi aux servos pendant la transition
    sending_active_ = true;
    // Interrompre un éventuel walk en cours
    input_ = {0.0, 0.0, 0.0};
    gait_.reset_cycle();
    swing_active_.fill(false);
    // Étape 1.9 — toute transition externe (mode change, block, etc.)
    // supersede l'auto-stand. retract_active_ false → set_walk_input ne
    // touchera pas à la queue par erreur. was_active_ false évite un
    // false retract après cette transition.
    retract_active_ = false;
    was_active_ = false;
}

void WalkEngine::queue_body_z_transition(double target_body_z, double duration_ms,
                                         bool preempt) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (preempt) transition_queue_.clear();
    PoseStep step{};
    // Feet inchangés : on capture la valeur courante au moment du start
    // (dans process_transition) — ici on met foot_targets_ comme placeholder
    // qui sera réécrit si d'autres transitions modifient foot_targets_ avant.
    // Pour être safe : target_feet = foot_targets_ actuels.
    step.target_feet    = foot_targets_;
    step.target_body_z  = target_body_z;
    step.duration_ms    = duration_ms;
    step.started        = false;
    transition_queue_.push_back(step);
    sending_active_ = true;
    input_ = {0.0, 0.0, 0.0};
    gait_.reset_cycle();
    swing_active_.fill(false);
    // Étape 1.9 — voir queue_pose_transition pour la justification.
    retract_active_ = false;
    was_active_ = false;
}

void WalkEngine::queue_radial_transition(const std::array<bool, 6>& leg_mask,
                                          double radius, double foot_z,
                                          double corner_deg, double elong,
                                          double duration_ms, bool preempt) {
    // Calcule les positions radiales cibles pour toutes les pattes via
    // IKSolver::compute_radial_feet, puis construit un target_feet où seules
    // les pattes masquées reçoivent la nouvelle position ; les autres
    // conservent leur foot_target courant.
    auto radial = IKSolver::compute_radial_feet(radius, foot_z, corner_deg, elong);
    std::array<Vec3D, 6> target;
    double body_z_snapshot;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        target = foot_targets_;
        body_z_snapshot = body_pose_.z;
    }
    for (int i = 0; i < 6; ++i) {
        if (leg_mask[i]) target[i] = radial[i];
    }
    queue_pose_transition(target, body_z_snapshot, duration_ms, preempt);
}

bool WalkEngine::has_pending_transitions() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return !transition_queue_.empty();
}

// --- Mode block (port z0/o.java:115-156 o.c(boolean)) ---

void WalkEngine::enter_block(double radius, double corner_deg, double elong,
                              double body_lift, double speed_factor) {
    // Phase 1 — pré-pose étendue : pattes grandes ouvertes, pieds vers le haut
    //   p3.a.C(all_legs, radius+80, 100+body_lift, corner, elong, 800/speed)
    auto prep_feet = IKSolver::compute_radial_feet(
        radius + 80.0, 100.0 + body_lift, corner_deg, elong);
    // Enregistre l'entrée block (prep + curl) pour la rejouer INVERSÉE à la sortie
    // (exit_block) → block->mode aussi smooth que mode->block. Armé AVANT le 1er
    // push pour capturer dès la 1ère frame.
    {
        std::lock_guard<std::mutex> lock(mutex_);
        record_dst_ = &block_record_;
        block_record_.clear();
    }
    queue_pose_transition(prep_feet, body_pose_.z, 800.0 / std::max(0.1, speed_factor),
                          /*preempt=*/true);

    // Phase 2 — curl "aligned" :
    //   Coxa calculée pour pointer le tibia en -X (gauches) / +X (droites),
    //   parallèles à L2/R2. Formule vérifiée sur le robot :
    //     - Pattes gauches : direction physique = hip_angle - coxa_software
    //       → coxa = hip_angle - target (target = 180° pour -X)
    //     - Pattes droites : direction physique = hip_angle + coxa_software
    //       → coxa = target - hip_angle (target = 0° pour +X)
    //   Résultat (valeurs testées par l'utilisateur) :
    //     L1 -52.9°  L2 0°  L3 +52.9°   R1 -52.9°  R2 0°  R3 +52.9°
    std::array<LegAngles, 6> curl_angles;
    for (int leg = 0; leg < 6; ++leg) {
        const Vec3D& hip = ik_.leg(leg).hip_position;
        const double target_angle_deg = ik_.leg(leg).right_side ? 0.0 : 180.0;
        const double hip_angle_deg = std::atan2(hip.y, hip.x) * 180.0 / M_PI;
        double coxa = hip_angle_deg - target_angle_deg;
        if (ik_.leg(leg).right_side) coxa = -coxa;
        while (coxa > 180.0) coxa -= 360.0;
        while (coxa < -180.0) coxa += 360.0;

        curl_angles[leg] = {coxa, BLOCK_CURL_FEMUR_DEG, BLOCK_CURL_TIBIA_DEG, true};
    }
    auto curl_feet = ik_.forward_kinematics(curl_angles);
    // Phase 2 s'enchaîne après la phase 1 (preempt=false → append FIFO).
    // À la fin de la phase 2, on verrouille les angles à curl_angles via
    // pose_locked_ → l'IK inverse ne sera plus appelée → le femur reste
    // à BLOCK_CURL_FEMUR_DEG (170°) tel quel, sans redressement causé par
    // le choix d'une autre solution IK équivalente.
    {
        std::lock_guard<std::mutex> lock(mutex_);
        PoseStep curl_step{};
        curl_step.target_feet      = curl_feet;
        curl_step.target_body_z    = body_pose_.z;
        curl_step.duration_ms      = 1200.0 / std::max(0.1, speed_factor);
        curl_step.started          = false;
        curl_step.lock_angles_after = true;
        curl_step.lock_angles_data  = curl_angles;
        transition_queue_.push_back(curl_step);
        block_active_ = true;
        pose_curl_active_ = true;  // active clamp_margin étendu (pour femur 170°)
    }
}

void WalkEngine::exit_block(double target_radius, double target_corner,
                             double target_elong, double target_body_lift,
                             double speed_factor) {
    // Record+replay : si l'entrée block a été enregistrée, on la rejoue INVERSÉE
    // → sortie aussi smooth que l'entrée (zéro tuning, pas de frottement/à-coup).
    // Fin du replay = 1er frame de l'entrée (= la pose d'où on a basculé en block).
    // apply_mode_smooth (appelé après par command_parser) enchaîne ensuite vers la
    // stance du mode cible si elle diffère.
    {
        std::lock_guard<std::mutex> lock(mutex_);
        record_dst_ = nullptr;
        if (block_record_.size() >= 2) {
            pose_locked_ = false;
            pose_curl_active_ = false;
            transition_queue_.clear();
            replay_ = block_record_;
            std::reverse(replay_.begin(), replay_.end());
            replay_idx_ = 0;
            replay_active_ = true;
            replay_final_feet_ = ik_.forward_kinematics(block_record_.front());
            sending_active_ = true;
            block_active_ = false;
            return;
        }
    }

    // Fallback (entrée block non enregistrée) : transition arc historique.
    // Phase 1 — repasser par la pré-pose étendue (mêmes params que l'entrée)
    //   Note : l'app Java utilise *toujours* les params block pour cette phase,
    //   pas ceux du mode cible (o.java:126).
    const double block_radius = 185.0;
    const double block_body_lift = -40.0;
    const double block_corner = 30.0;
    const double block_elong = 1.07;

    auto prep_feet = IKSolver::compute_radial_feet(
        block_radius + 80.0, 100.0 + block_body_lift, block_corner, block_elong);
    // Phase 1 — dé-curl vers la pré-pose AVEC un arc qui LÈVE les pieds, pour que
    // les bouts de pattes ne frottent pas par terre pendant le redéploiement (le
    // "départ brusque" observé). Même mécanisme que le swing de marche (lift +
    // traverse + lower). EXIT_BLOCK_LIFT_MM = hauteur de dégagement (réglable).
    {
        std::lock_guard<std::mutex> lock(mutex_);
        pose_locked_ = false;        // reprendre le contrôle IK
        pose_curl_active_ = false;   // retour au clamp_margin standard
        transition_queue_.clear();   // preempt
        PoseStep p1{};
        p1.target_feet   = prep_feet;
        p1.target_body_z = body_pose_.z;
        p1.duration_ms   = 800.0 / std::max(0.1, speed_factor);
        p1.use_arc       = true;
        p1.arc_lift_mm   = 50.0;     // lève les pieds → tips ne frottent pas
        p1.started       = false;
        transition_queue_.push_back(p1);
        sending_active_ = true;
        input_ = {0.0, 0.0, 0.0};
        gait_.reset_cycle();
        swing_active_.fill(false);
        retract_active_ = false;
        was_active_ = false;
    }

    // Phase 2 — retour à la géométrie du mode courant.
    //   Java : foot_z = LEG_SITTING_Z = -40 dans w8.e, et body.tz = target_body_lift.
    //   Nous : foot.z = LEG_SITTING_Z - target_body_lift.
    auto stance_feet = IKSolver::compute_radial_feet(
        target_radius, IKSolver::LEG_SITTING_Z - target_body_lift,
        target_corner, target_elong);
    // Phase 2 s'enchaîne après la phase 1 (preempt=false → append FIFO).
    queue_pose_transition(stance_feet, 0.0, 1200.0 / std::max(0.1, speed_factor));

    {
        std::lock_guard<std::mutex> lock(mutex_);
        block_active_ = false;
    }
}

bool WalkEngine::is_in_block() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return block_active_;
}

// --- Changement de mode smooth (port z0/o.java:273-351 o.i()) ---

void WalkEngine::apply_mode_smooth(double radius, double corner_deg, double elong,
                                    double body_lift, double step_lift,
                                    double speed_factor, double anim_factor,
                                    int anim_mode, GaitType gait, bool preempt) {
    // Calcule la stance radiale pour le nouveau mode.
    //
    // Convention Java :
    //   pose.feet[i].z_world = LEG_SITTING_Z = -40  (pieds au sol)
    //   body_world.z = body_lift                   (hauteur corps)
    //   hauteur_totale = body_lift - LEG_SITTING_Z = body_lift + 40
    //
    // Notre IK solve(foot) reçoit foot dans le repère corps et lui soustrait
    // hip. On encode donc :
    //   foot_target.z = LEG_SITTING_Z - body_lift (= -40 - body_lift)
    //
    // Exemples (hauteur corps au-dessus du sol) :
    //   STANDARD body_lift=40  → foot.z=-80  → corps ~70mm au-dessus sol (70 = 80 - |-10 hip|)
    //   RACE     body_lift=35  → foot.z=-75  → corps ~65mm
    //   OFFROAD  body_lift=60  → foot.z=-100 → corps ~90mm
    //   QUAD     body_lift=45  → foot.z=-85  → corps ~75mm
    //   BLOCK    body_lift=-40 → foot.z=  0  → corps au niveau du hip (pieds au-dessus du sol)
    auto new_home = IKSolver::compute_radial_feet(
        radius, IKSolver::LEG_SITTING_Z - body_lift, corner_deg, elong);

    {
        std::lock_guard<std::mutex> lock(mutex_);
        home_positions_ = new_home;
        step_height_    = step_lift;
        speed_mult_     = speed_factor;
        anim_factor_    = anim_factor;  // amplitude body oscillation (0 = race → invisible)
        osc_mode_       = anim_mode;    // pattern d'oscillation du mode (cf. body_oscillation.h)
    }
    gait_.set_gait(gait);

    // Si l'envoi est actif, interpoler smoothly les pieds vers la nouvelle
    // stance radiale en 400ms/speed_factor (port de o.i() line 334 + w8.e).
    if (sending_active_) {
        queue_pose_transition(new_home, 0.0, 400.0 / std::max(0.1, speed_factor), preempt);
    }
}

// --- Transitions compound quad (port z0/o.java:i() quadruped branch) ---

void WalkEngine::apply_mode_quad_entry(double radius, double corner_deg, double elong,
                                        double body_lift, double step_lift,
                                        double speed_factor, double anim_factor,
                                        int anim_mode, GaitType gait) {
    // Calcul des positions raised pour L2/R2 (idx 1 et 4).
    // radius raise = mode_radius + 40 — même logique que Java (STD.radius+40).
    auto raise_radial = IKSolver::compute_radial_feet(
        radius + QUAD_RAISE_RADIUS_DELTA, QUAD_RAISE_BODY_Z,
        QUAD_RAISE_CORNER_DEG, QUAD_RAISE_ELONG);
    const Vec3D raised_l2 = raise_radial[1];
    const Vec3D raised_r2 = raise_radial[4];

    // Nouveau home du mode QUAD pour L1/L3/R1/R3. Les pattes L2/R2 du home
    // sont remplacées par la position raised (elles sont désactivées dans le
    // gait QUAD, compute_foot_positions les maintient à home_positions_[i]).
    auto new_home = IKSolver::compute_radial_feet(
        radius, IKSolver::LEG_SITTING_Z - body_lift, corner_deg, elong);
    new_home[1] = raised_l2;
    new_home[4] = raised_r2;

    // Snapshot foot_targets pour la phase 1 (ne bouger que L2/R2).
    std::array<Vec3D, 6> raise_target;
    double body_z_snapshot;
    bool active;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        raise_target = foot_targets_;
        body_z_snapshot = body_pose_.z;
        active = sending_active_;
    }
    raise_target[1] = raised_l2;
    raise_target[4] = raised_r2;

    const double dur1 = QUAD_RAISE_DURATION_MS / std::max(0.1, speed_factor);
    const double dur2 = 400.0 / std::max(0.1, speed_factor);

    // Update home + constants AVANT de queue les transitions (cohérent avec
    // apply_mode_smooth : si sending_active_=false, on update juste et on skip
    // les transitions).
    {
        std::lock_guard<std::mutex> lock(mutex_);
        home_positions_ = new_home;
        step_height_    = step_lift;
        speed_mult_     = speed_factor;
        anim_factor_    = anim_factor;  // amplitude body oscillation
        osc_mode_       = anim_mode;    // pattern d'oscillation (quad → 0 = neutre)
    }
    gait_.set_gait(gait);

    if (active) {
        // Phase 1 — raise L2/R2 (preempt la queue existante).
        queue_pose_transition(raise_target, body_z_snapshot, dur1, /*preempt=*/true);
        // Phase 2 — apply new_home pour L1/L3/R1/R3, L2/R2 déjà au raised
        // donc la cible = start pour ces deux pattes (lerp sans effet).
        queue_pose_transition(new_home, 0.0, dur2, /*preempt=*/false);
    }
}

void WalkEngine::apply_mode_quad_exit(double radius, double corner_deg, double elong,
                                       double body_lift, double step_lift,
                                       double speed_factor, double anim_factor,
                                       int anim_mode, GaitType gait) {
    // Cibles stance du nouveau mode (pour drop L2/R2 + apply_mode_smooth).
    auto new_stance = IKSolver::compute_radial_feet(
        radius, IKSolver::LEG_SITTING_Z - body_lift, corner_deg, elong);

    std::array<Vec3D, 6> drop_target;
    double body_z_snapshot;
    bool active;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        drop_target = foot_targets_;
        body_z_snapshot = body_pose_.z;
        active = sending_active_;
    }
    // Phase 1 : SEULES L2/R2 redescendent vers leur stance (new_stance[1/4]).
    drop_target[1] = new_stance[1];
    drop_target[4] = new_stance[4];

    const double dur1 = QUAD_RAISE_DURATION_MS / std::max(0.1, speed_factor);

    if (active) {
        queue_pose_transition(drop_target, body_z_snapshot, dur1, /*preempt=*/true);
    }
    // Phase 2 : apply_mode_smooth pour toutes les pattes (append FIFO derrière
    // la phase 1). apply_mode_smooth met aussi à jour home + constants + gait.
    apply_mode_smooth(radius, corner_deg, elong, body_lift, step_lift,
                      speed_factor, anim_factor, anim_mode, gait, /*preempt=*/false);
}

void WalkEngine::go_home() {
    std::lock_guard<std::mutex> lock(mutex_);
    input_ = {0.0, 0.0, 0.0};
    filtered_input_ = {0.0, 0.0, 0.0};
    body_pose_ = {0.0, 0.0, 0.0, 0.0, 0.0, 0.0};
    gait_.reset_cycle();
    transition_queue_.clear();  // preempt toute transition en cours
    block_active_ = false;
    pose_locked_ = false;       // libère pose curl si on était en block/sit explicite
    pose_curl_active_ = false;  // retour au clamp_margin standard
    swing_active_.fill(false);
    stance_frozen_.fill(false);
    record_dst_ = nullptr;       // le lever ne s'enregistre pas (il rejoue)

    // Record+replay : se lever depuis un sit ENREGISTRÉ = rejouer la descente à
    // l'envers → lever exactement aussi smooth que la descente (zéro tuning). La
    // pose finale = 1er frame de la descente (= la pose debout d'où on est parti).
    if (stance_ == Stance::SIT && sit_record_.size() >= 2) {
        replay_ = sit_record_;
        std::reverse(replay_.begin(), replay_.end());
        replay_idx_ = 0;
        replay_active_ = true;
        replay_final_feet_ = ik_.forward_kinematics(sit_record_.front());
        sending_active_ = true;
        stance_ = Stance::STAND;
        return;
    }

    // Étape 1.9 — transition smooth depuis foot_targets courants vers
    // home_positions_ sur GO_HOME_TRANSITION_MS si on est loin de home,
    // sinon snap immédiat (cas où on est déjà en stand, pas la peine de
    // queuer 500ms de transition pour rien).
    double max_dist_sq = 0.0;
    for (int i = 0; i < 6; ++i) {
        const Vec3D d = foot_targets_[i] - home_positions_[i];
        const double d2 = d.x*d.x + d.y*d.y + d.z*d.z;
        if (d2 > max_dist_sq) max_dist_sq = d2;
    }
    const bool need_transition =
        max_dist_sq > GO_HOME_SNAP_THRESHOLD_MM * GO_HOME_SNAP_THRESHOLD_MM;

    if (need_transition) {
        queue_tripod_phases_to_target(home_positions_, GO_HOME_TRANSITION_MS / 2.0);
        home_transition_active_ = true;
    } else {
        // Déjà à home (ou très proche) : snap immédiat, pas de transition.
        foot_targets_ = home_positions_;
        compute_stand_pulses();
    }
    sending_active_ = true;
    stance_ = Stance::STAND;
}

void WalkEngine::stand() {
    go_home();
}

void WalkEngine::queue_tripod_phases_to_target(
        const std::array<Vec3D, 6>& target_feet,
        double phase_duration_ms,
        double arc_lift_mm) {
    // 2 phases tripod : pendant chaque phase, 3 pattes décollent (arc en
    // l'air) et atterrissent à target_feet, les 3 autres restent au sol
    // fixes pour soutenir le corps (polygone tripod toujours actif).
    // Indices pattes : 0=L1, 1=L2, 2=L3, 3=R1, 4=R2, 5=R3.
    // Tripod groupe A : L1, L3, R2 (= 0, 2, 4)
    // Tripod groupe B : L2, R1, R3 (= 1, 3, 5)
    PoseStep stepA{};
    stepA.target_feet   = target_feet;
    stepA.target_body_z = 0.0;
    stepA.duration_ms   = phase_duration_ms;
    stepA.use_arc       = true;
    stepA.arc_lift_mm   = arc_lift_mm;
    stepA.started       = false;
    stepA.animate_leg = {true, false, true, false, true, false};
    transition_queue_.push_back(stepA);

    PoseStep stepB{};
    stepB.target_feet   = target_feet;
    stepB.target_body_z = 0.0;
    stepB.duration_ms   = phase_duration_ms;
    stepB.use_arc       = true;
    stepB.arc_lift_mm   = arc_lift_mm;
    stepB.started       = false;
    stepB.animate_leg = {false, true, false, true, false, true};
    transition_queue_.push_back(stepB);
}

void WalkEngine::bounce() {
    // Wiggle "provocation" : oscillation Z DOUCE du corps, plusieurs fois.
    // Trajectoire sinusoïdale échantillonnée en petits pas → mouvement smooth
    // (pas de réversion brutale comme des lerp up/down). body_pose_.z n'agissant
    // pas sur l'IK, on oscille le Z des 6 pieds (corps haut = foot.z plus
    // négatif). Nécessite d'être debout (sending_active_).
    std::array<Vec3D, 6> base;
    double body_z;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!sending_active_) return;
        base = foot_targets_;
        body_z = body_pose_.z;
    }
    const double two_pi = 6.283185307179586;
    const int total = BOUNCE_CYCLES * BOUNCE_STEPS_PER_CYCLE;
    const double step_ms = BOUNCE_CYCLE_MS / BOUNCE_STEPS_PER_CYCLE;
    for (int s = 1; s <= total; ++s) {
        const double phase = static_cast<double>(s) / BOUNCE_STEPS_PER_CYCLE;  // en cycles
        const double dz = -BOUNCE_AMPLITUDE_MM * std::sin(two_pi * phase);     // corps monte d'abord
        std::array<Vec3D, 6> p = base;
        for (int i = 0; i < 6; ++i) p[i].z = base[i].z + dz;
        queue_pose_transition(p, body_z, step_ms, s == 1);  // preempt au 1er pas
    }
    queue_pose_transition(base, body_z, step_ms, false);    // retour net à la pose
}

void WalkEngine::jump() {
    // "Saut" : accroupi (corps bas) → détente verticale rapide → réception.
    // Le robot ne quitte probablement pas le sol (limites servo) : c'est un geste
    // de hop. Tout passe par foot.z. Nécessite d'être debout.
    std::array<Vec3D, 6> base;
    double body_z;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!sending_active_) return;
        base = foot_targets_;
        body_z = body_pose_.z;
    }
    std::array<Vec3D, 6> crouch = base, extend = base;
    for (int i = 0; i < 6; ++i) {
        crouch[i].z = base[i].z + JUMP_CROUCH_MM;  // corps bas (foot.z vers 0)
        extend[i].z = base[i].z - JUMP_EXTEND_MM;  // poussée : corps haut
    }
    queue_pose_transition(crouch, body_z, JUMP_CROUCH_MS, true);   // s'accroupir
    queue_pose_transition(extend, body_z, JUMP_PUSH_MS,   false);  // détente rapide
    queue_pose_transition(base,   body_z, JUMP_SETTLE_MS, false);  // réception
}

void WalkEngine::sit() {
    std::lock_guard<std::mutex> lock(mutex_);
    input_ = {0.0, 0.0, 0.0};
    filtered_input_ = {0.0, 0.0, 0.0};
    gait_.reset_cycle();
    transition_queue_.clear();
    block_active_ = false;
    record_dst_ = nullptr;      // défaut : pas d'enregistrement (réactivé si transition)
    pose_locked_ = false;       // libère pose curl si on était en block
    swing_active_.fill(false);
    stance_frozen_.fill(false);
    // Active clamp_margin étendu pour atteindre femur=170° et tibia replié
    pose_curl_active_ = true;

    // Cible sit = pose curl explicite (angles directs au lieu de
    // compute_radial_feet + IK inverse). À la fin de la transition, on
    // verrouille les angles servo aux valeurs SIT_LOCKED_* pour garantir
    // femur relevé et tibia replié sans dérive de l'IK inverse.
    std::array<LegAngles, 6> sit_angles;
    for (int leg = 0; leg < 6; ++leg) {
        sit_angles[leg] = {
            IKSolver::COXA_ATTACH[leg],   // coxa = position radiale standard (pwm mid)
            SIT_LOCKED_FEMUR_DEG,
            SIT_LOCKED_TIBIA_DEG,
            true                          // valid
        };
    }
    std::array<Vec3D, 6> sit_targets = ik_.forward_kinematics(sit_angles);

    // Distance XY courante vs sit XY (pour skip phases tripod si déjà aligné).
    // Distance totale (xyz) vs sit (pour skip total si déjà à sit).
    double max_xy_dist_sq = 0.0;
    double max_total_dist_sq = 0.0;
    for (int i = 0; i < 6; ++i) {
        const double dx = foot_targets_[i].x - sit_targets[i].x;
        const double dy = foot_targets_[i].y - sit_targets[i].y;
        const double xy2 = dx*dx + dy*dy;
        if (xy2 > max_xy_dist_sq) max_xy_dist_sq = xy2;

        const Vec3D d = foot_targets_[i] - sit_targets[i];
        const double d2 = d.x*d.x + d.y*d.y + d.z*d.z;
        if (d2 > max_total_dist_sq) max_total_dist_sq = d2;
    }

    if (max_total_dist_sq < GO_HOME_SNAP_THRESHOLD_MM * GO_HOME_SNAP_THRESHOLD_MM) {
        // Déjà à sit : snap immédiat (pas de transition utile).
        foot_targets_ = sit_targets;
        for (int i = 0; i < 6; ++i) {
            last_angles_[i] = ik_.solve(i, foot_targets_[i]);
            if (last_angles_[i].valid) {
                const LegConfig& leg = ik_.leg(i);
                LegPulses lp = ik_.angles_to_pulses(i, last_angles_[i]);
                last_pulses_[leg.servo_coxa]  = lp.coxa_us;
                last_pulses_[leg.servo_femur] = lp.femur_us;
                last_pulses_[leg.servo_tibia] = lp.tibia_us;
            }
        }
    } else {
        // Enregistre la descente COMPLÈTE (tripod + curl) pour la rejouer inversée
        // au lever (go_home) → stand exactement aussi smooth que le sit (record+replay).
        record_dst_ = &sit_record_;
        sit_record_.clear();
        // 2 phases tripod arc → sit XY (radius réduit). Pas de glissement.
        // Si XY déjà à sit (e.g. déjà en sit, juste re-clic), on skip et
        // on fait juste la descente (mais ce cas est déjà géré par le
        // snap juste au-dessus).
        if (max_xy_dist_sq > GO_HOME_SNAP_THRESHOLD_MM * GO_HOME_SNAP_THRESHOLD_MM) {
            // Cible XY = sit_xy mais Z = current_z (pas de descente pendant
            // les tripod, ça créerait un tilt). On utilise sit_targets.xy
            // mais avec foot_targets_[i].z (z courant).
            std::array<Vec3D, 6> tripod_targets;
            for (int i = 0; i < 6; ++i) {
                tripod_targets[i].x = sit_targets[i].x;
                tripod_targets[i].y = sit_targets[i].y;
                tripod_targets[i].z = foot_targets_[i].z;  // pas de descente ici
            }
            queue_tripod_phases_to_target(tripod_targets, GO_HOME_TRANSITION_MS / 2.0);
        }
        // Phase descente : lerp ANGLES directement (pas foot positions) pour
        // éviter les solutions IK transitoires où le tibia "descend trop bas"
        // avant de remonter à la cible. start_angles snapshotté au démarrage
        // (= last_angles_ courants), target_angles = sit_angles. Trajectoire
        // angles continue, prévisible, pas de dérive intermédiaire.
        PoseStep descent{};
        descent.use_angle_lerp    = true;
        descent.target_angles     = sit_angles;
        descent.duration_ms       = SIT_DESCENT_MS;
        descent.started           = false;
        descent.lock_angles_after = true;
        descent.lock_angles_data  = sit_angles;
        transition_queue_.push_back(descent);

        home_transition_active_ = true;  // non-interruptible (sémantique générique)
    }
    sending_active_ = true;
    stance_ = Stance::SIT;
}
