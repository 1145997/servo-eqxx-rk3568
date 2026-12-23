#include "walk_engine.h"

#include <chrono>
#include <cmath>
#include <algorithm>
#include <cstdio>

// --- Helpers ---

double WalkEngine::smooth_step(double t) {
    t = std::clamp(t, 0.0, 1.0);
    return t * t * (3.0 - 2.0 * t);
}

double WalkEngine::apply_deadzone(double val, double dz) {
    if (std::fabs(val) < dz) return 0.0;
    double sign = (val > 0.0) ? 1.0 : -1.0;
    return sign * (std::fabs(val) - dz) / (1.0 - dz);
}

// --- Construction ---

WalkEngine::WalkEngine()
    : serial_(nullptr)
    , input_{0.0, 0.0, 0.0}
    , filtered_input_{0.0, 0.0, 0.0}
    , body_pose_{0.0, 0.0, 0.0, 0.0, 0.0, 0.0}
    , step_height_(40.0)   // STANDARD mode
    , speed_mult_(1.0)
    , step_time_ms_(STEP_TIME_MS)
    , torque_on_(false)
    , sending_active_(false)
    , block_active_(false)
    , was_active_(false)
    , retract_active_(false)
    , home_offset_t_(0.0)
    , home_offset_active_(false)
    , running_(false)
{
    for (auto& o : home_offset_) o = {0.0, 0.0, 0.0};
    stance_frozen_.fill(false);
    // Stance initiale = mode STANDARD (radius=220, corner=55°, elong=1.15, body_lift=40)
    // Convention Java : foot_world.z = LEG_SITTING_Z = -40, body_world.z = body_lift.
    // Dans notre repère corps : foot_body.z = foot_world.z - body_world.z
    //                         = LEG_SITTING_Z - body_lift = -40 - 40 = -80
    home_positions_ = IKSolver::compute_radial_feet(
        220.0, IKSolver::LEG_SITTING_Z - 40.0, 55.0, 1.15);
    foot_targets_ = home_positions_;
    for (int i = 0; i < 6; ++i) swing_from_[i] = {0, 0, 0};
    for (int i = 0; i < 6; ++i) swing_landing_[i] = {0, 0, 0};
    swing_active_.fill(false);
    last_angles_ = {};
    last_servo_angles_ = {};

    // Calculer les PWM de la position stand (debout) via IK
    compute_stand_pulses();
}

WalkEngine::~WalkEngine() {
    stop();
}

// --- Boucle principale ---

void WalkEngine::start(SerialComm* serial) {
    if (running_) return;
    serial_ = serial;
    running_ = true;

    {
        std::lock_guard<std::mutex> lock(mutex_);
        foot_targets_ = home_positions_;
    }

    loop_thread_ = std::thread(&WalkEngine::loop, this);
}

void WalkEngine::stop() {
    running_ = false;
    if (loop_thread_.joinable()) {
        loop_thread_.join();
    }
}

void WalkEngine::loop() {
    using clock = std::chrono::steady_clock;

    auto next_tick = clock::now();
    const auto interval = std::chrono::microseconds(
        static_cast<int>(UPDATE_RATE_MS * 1000.0));

    while (running_) {
        // Reconnexion auto : apres un reset ou un rebranchement USB du
        // Servo2040, le fd pointe sur un noeud supprime et n'en guerira jamais.
        // try_reconnect() s'auto-limite a un essai par seconde, donc on peut
        // l'appeler a chaque tick sans cout.
        if (serial_ && serial_->link_lost() && serial_->try_reconnect()) {
            // Le Servo2040 redemarre relais coupe : on realigne le materiel sur
            // l'etat logiciel, sinon TORQUE=1 mentirait dans la telemetrie.
            std::lock_guard<std::mutex> lk(mutex_);
            serial_->send_relay(torque_on_);
        }

        double dt = UPDATE_RATE_MS / 1000.0;

        tick(dt);

        // Failsafe : fraîcheur du pilote annoncé (battements "beat").
        check_pilot_freshness();

        // GET rotatif interleave (port de runHeartbeat de z0/e):
        // tick pair → un seul petit GET, type rotatif (touch → power).
        // NOTE: on NE LIT PLUS les positions servo via GET — c'est la reponse
        // la plus lourde (39 octets) et son header byte-par-byte bloque le
        // write_mutex_ assez longtemps pour creer des gaps de SET visibles
        // (femurs qui sagent sous gravite apres ~2s). L'app Java ne lisait
        // jamais cette trame non plus — elle affichait ce qu'elle envoyait.
        // get_latest_sensors() remplit servo_positions depuis last_pulses_.
        if (serial_ && serial_->is_open() && (tick_count_ % 2) == 0) {
            switch (sensor_rotor_) {
                case 0: {
                    auto touch = serial_->read_touch_sensors();
                    if (touch.size() == 6) {
                        std::lock_guard<std::mutex> lk(sensors_mutex_);
                        for (int i = 0; i < 6; ++i) latest_sensors_.touch[i] = touch[i];
                        latest_sensors_.valid = true;
                    }
                    break;
                }
                case 1: {
                    auto power = serial_->read_power_sensors();
                    if (power.size() == 2) {
                        const int current_raw = power[0];
                        const int voltage_raw = power[1];
                        double v = voltage_raw * 0.00339;
                        double c = (current_raw - 512) * 0.04;
                        if (c < 0) c = -c;
                        std::lock_guard<std::mutex> lk(sensors_mutex_);
                        latest_sensors_.voltage = v;
                        latest_sensors_.current = c;
                        latest_sensors_.valid = true;
                    }
                    break;
                }
            }
            sensor_rotor_ = (sensor_rotor_ + 1) % 2;
        }
        ++tick_count_;

        if (update_callback_) {
            update_callback_(get_state());
        }

        next_tick += interval;
        if (next_tick < clock::now()) {
            next_tick = clock::now();
        } else {
            std::this_thread::sleep_until(next_tick);
        }
    }
}

SensorSnapshot WalkEngine::get_latest_sensors() const {
    SensorSnapshot snap;
    {
        std::lock_guard<std::mutex> lk(sensors_mutex_);
        snap = latest_sensors_;
    }
    // Remplit servo_positions depuis last_pulses_ (ce que le walk engine envoie
    // reellement). Le firmware n'est plus interroge via GET pour ca — cela
    // evitait de bloquer le serie trop longtemps entre deux SET.
    {
        std::lock_guard<std::mutex> lk(mutex_);
        for (int i = 0; i < 18; ++i) snap.servo_positions[i] = last_pulses_[i];
    }
    return snap;
}

// --- Tick unique ---

void WalkEngine::tick(double dt) {
    std::lock_guard<std::mutex> lock(mutex_);

    // Si le walk engine n'est pas actif, ne rien envoyer
    // (le torque controle juste le relay, pas l'envoi de positions)
    if (!sending_active_) return;

    // --- Replay : la sortie (stand/exit_block) rejoue l'entrée INVERSÉE ---
    // replay_ contient les frames d'angles déjà inversés. On sort une frame par
    // tick (bypass IK + logique walk) → exact reverse de l'entrée smooth.
    if (replay_active_) {
        if (replay_idx_ < replay_.size()) {
            last_angles_ = replay_[replay_idx_++];
            solve_and_send();                    // sort last_angles_ (cf. replay_active_)
        }
        if (replay_idx_ >= replay_.size()) {
            replay_active_ = false;
            foot_targets_ = replay_final_feet_;  // l'IK reprend depuis la pose finale
        }
        return;
    }

    // --- Filtre passe-bas 1er ordre sur l'input joystick ---
    // Port exact de m.f(vCur, vTarget, 0.05) dans z0/e case 0 (Java) :
    // blende chaque tick la velocite filtree vers l'input brut a 5%.
    // Resultat : acceleration/deceleration smoothes, pas de saccade quand
    // le stick est snappe a fond ou relache brutalement.
    // Time constant ~= 1/alpha ticks = 20 ticks ≈ 140ms a 142Hz.
    filtered_input_.x        += (input_.x        - filtered_input_.x)        * INPUT_FILTER_ALPHA;
    filtered_input_.y        += (input_.y        - filtered_input_.y)        * INPUT_FILTER_ALPHA;
    filtered_input_.rotation += (input_.rotation - filtered_input_.rotation) * INPUT_FILTER_ALPHA;

    // --- Priorité aux transitions de pose en queue ---
    // Port de p3.a.l() : pendant une transition, on ignore l'input walk et on
    // interpole smoothly foot_targets + body_pose.z vers la cible.
    if (process_transition()) {
        solve_and_send();
        // Enregistrement : capture la trajectoire d'angles de l'entrée en cours
        // (sit/enter_block) pour pouvoir la rejouer inversée à la sortie.
        if (record_dst_) record_dst_->push_back(last_angles_);
        return;
    }
    // Transition terminée ce tick : clôt l'enregistrement SI des frames ont été
    // capturées (buffer non vide). Le test non-vide évite une course : record_dst_
    // peut être armé juste avant que la transition soit poussée (queue momentanément
    // vide) — on ne le désarme pas tant qu'on n'a rien enregistré.
    if (record_dst_ && !record_dst_->empty()) record_dst_ = nullptr;

    // Advance le blend home_offset (graceful start au re-press depuis idle).
    // Cf. setters d'input : à la transition idle → non-idle, on capture
    // l'offset foot_courant - home. compute_foot_positions utilise
    // effective_home = home + offset * (1-t) qui blend vers home sur 500ms.
    if (home_offset_active_) {
        home_offset_t_ += dt / HOME_OFFSET_BLEND_DURATION_S;
        if (home_offset_t_ >= 1.0) {
            home_offset_t_ = 1.0;
            home_offset_active_ = false;
            for (auto& o : home_offset_) o = {0.0, 0.0, 0.0};
        }
    }

    // Port de GaitThread.runGait (chica_java/.../GaitThread.java:105-165) :
    //   - le filtre ci-dessus donne deja une deceleration smoothe apres release
    //   - on continue a faire tourner le gait jusqu'a ce que toutes les pattes
    //     soient au sol (anySwinging == false), permettant aux swings en cours
    //     de finir leur atterrissage
    //   - une fois toutes au sol et velocite quasi nulle, on fige le gait
    //     (phase ne bouge plus) mais on CONTINUE a recalculer IK + envoyer
    //     les servos chaque tick → les femurs ne sagent plus sous charge

    // Vel_mag utilise l'input FILTRE (accelerations smoothes)
    double jx = apply_deadzone(filtered_input_.x,        DEADZONE);
    double jy = apply_deadzone(filtered_input_.y,        DEADZONE);
    double jr = apply_deadzone(filtered_input_.rotation, DEADZONE);

    double vel_mag = std::sqrt(jx * jx + jy * jy + jr * jr);
    if (vel_mag > 1.0) {
        jx /= vel_mag; jy /= vel_mag; jr /= vel_mag;
        vel_mag = 1.0;
    }

    // Gate allow_new_lifts = stick physiquement tenu (RAW, pas filtre) — pour
    // qu'au relache, la decay du filtre ne redeclenche pas de nouveaux liftoffs
    // fantomes ("marching in place"). Les swings deja en cours continuent via
    // le filtre qui maintient vel_mag > 0 pendant ~140ms.
    const bool user_pressing = std::fabs(input_.x)        > DEADZONE
                            || std::fabs(input_.y)        > DEADZONE
                            || std::fabs(input_.rotation) > DEADZONE;

    bool has_input = vel_mag > 0.0;
    bool any_swinging = false;
    for (int i = 0; i < 6; ++i) if (swing_active_[i]) { any_swinging = true; break; }

    // Plancher de velocite pendant un swing en cours : si le filtre descend
    // sous 0.15 mais qu'il reste des pattes en l'air, on maintient une vitesse
    // minimale pour que la phase avance et que l'atterrissage se termine
    // proprement (sinon la patte peut rester figee en l'air). Remplace l'ancien
    // hack `if !has_input && any_swinging: vel_mag=0.15` — meme effet, plus
    // robuste car le filtre fait deja la decay naturelle jusqu'a ce plancher.
    if (any_swinging && vel_mag < 0.15) vel_mag = 0.15;

    // Avancer le gait si on a de l'input (filtre OU raw) OU des pattes en vol.
    // (Sinon on fige la phase : pas de "marche sur place" en mode stand idle.)
    if (has_input || any_swinging) {
        gait_.update(dt * speed_mult_, vel_mag);
        compute_foot_positions(dt, user_pressing);
    }

    // Étape 1.9 — auto-stand DÉSACTIVÉE 2026-04-26 (décision user).
    // Le retract automatique vers home_positions au release créait une
    // anim "retour debout" qu'il fallait attendre pour redémarrer la
    // marche. User préfère que le robot garde sa position figée post-
    // release (étape 1.8) et redémarre une marche depuis cette position.
    // L'état logique was_active_ reste maintenu pour les autres
    // utilisations potentielles (mode change qui pourrait checker).
    const bool is_active = user_pressing || any_swinging || has_input;
    was_active_ = is_active;

    // --- Pose corps appliquée aux pieds (stick droit + body oscillation) ---
    // Rotation manuelle : body_pose_.roll/pitch/yaw sont des valeurs de stick
    // NORMALISÉES [-1,1] (cf. walk_engine.h MAX_BODY_*) → radians via max-angles.
    // Translation manuelle XY en mm (setxy / face tracking). L'oscillation
    // (port WalkGait.s()) s'ajoute UNIQUEMENT pendant la marche, indexée sur la
    // phase du gait et scalée par anim_factor_ (0 en race → invisible).
    // On NE réécrit PAS body_pose_ : la pose effective est transitoire — sinon
    // l'oscillation s'accumulerait et le corps dériverait (PLAN étape 5).
    constexpr double DEG2RAD = M_PI / 180.0;
    double body_roll  = body_pose_.roll  * MAX_BODY_ROLL_DEG  * DEG2RAD;
    double body_pitch = body_pose_.pitch * MAX_BODY_PITCH_DEG * DEG2RAD;
    double body_yaw   = body_pose_.yaw   * MAX_BODY_YAW_DEG   * DEG2RAD;
    double body_tx = body_pose_.x;
    double body_ty = body_pose_.y;
    if (has_input || any_swinging) {
        OscOutput osc = BodyOscillation::compute(
            osc_mode_, gait_.cycle_position(),
            anim_factor_ * OSC_AMPLITUDE_GAIN, foot_targets_);
        body_roll  += osc.roll  * DEG2RAD;
        body_pitch += osc.pitch * DEG2RAD;
        body_yaw   += osc.yaw   * DEG2RAD;
        body_tx += osc.tx;
        body_ty += osc.ty;
    }

    // IK + MAJ last_pulses_ a CHAQUE tick (pas seulement avec input).
    // Port du comportement Java : la commande servo est reassertee en continu
    // meme en idle, ce qui empeche les femurs de saguer.
    // Si pose_locked_ : utiliser les angles verrouillés (bypass IK inverse
    // pour les poses curl où l'IK choisirait une solution équivalente mais
    // visuellement différente — la pose corps ne s'applique pas à un curl).
    if (pose_locked_) {
        last_angles_ = locked_angles_;
    } else {
        for (int i = 0; i < 6; ++i) {
            const Vec3D foot_ik = apply_body_transform(
                foot_targets_[i], body_roll, body_pitch, body_yaw, body_tx, body_ty);
            last_angles_[i] = ik_.solve(i, foot_ik);
        }
    }
    // Cf. solve_and_send : utilise angle_to_pwm avec clamp_margin étendu en
    // block (le femur curl=170° demande un pwm hors calib standard, le margin
    // de 250 le permet). Sans le margin ici, le tick après pop de la queue
    // re-clampait le femur à la position calib normale → "femur se relève
    // d'un coup" visible à la fin de la transition curl.
    const int clamp_margin = pose_curl_active_ ? 250 : 0;
    for (int i = 0; i < 6; ++i) {
        const LegConfig& leg = ik_.leg(i);
        if (last_angles_[i].valid) {
            int pwm_coxa  = IKSolver::angle_to_pwm(i, 0, last_angles_[i].coxa,  clamp_margin);
            int pwm_femur = IKSolver::angle_to_pwm(i, 1, last_angles_[i].femur, clamp_margin);
            int pwm_tibia = IKSolver::angle_to_pwm(i, 2, last_angles_[i].tibia, clamp_margin);
            last_pulses_[leg.servo_coxa]  = pwm_coxa;
            last_pulses_[leg.servo_femur] = pwm_femur;
            last_pulses_[leg.servo_tibia] = pwm_tibia;
        }
    }

    send_to_servos();
}

// --- Transitions de pose (port p3.a.l / p3.a.C / p3.a.k) ---

bool WalkEngine::process_transition() {
    if (transition_queue_.empty()) return false;

    PoseStep& step = transition_queue_.front();
    const auto now = std::chrono::steady_clock::now();

    if (!step.started) {
        step.start_feet = foot_targets_;
        step.start_body_z = body_pose_.z;
        if (step.use_angle_lerp) step.start_angles = last_angles_;
        step.t0 = now;
        step.started = true;
    }

    const double elapsed_ms = std::chrono::duration<double, std::milli>(now - step.t0).count();
    const double t = std::min(1.0, elapsed_ms / std::max(1.0, step.duration_ms));

    if (step.use_angle_lerp) {
        // Lerp directement les angles servo (pas les positions foot). Évite
        // les solutions IK transitoires où une articulation passe par une
        // position extrême avant de revenir à la cible. last_angles_ est
        // alimenté ici directement → IK inverse skippée pour le tick.
        for (int i = 0; i < 6; ++i) {
            last_angles_[i].coxa  = step.start_angles[i].coxa  + (step.target_angles[i].coxa  - step.start_angles[i].coxa)  * t;
            last_angles_[i].femur = step.start_angles[i].femur + (step.target_angles[i].femur - step.start_angles[i].femur) * t;
            last_angles_[i].tibia = step.start_angles[i].tibia + (step.target_angles[i].tibia - step.start_angles[i].tibia) * t;
            last_angles_[i].valid = true;
        }
    } else {
        // Pieds : lerp ou arc selon use_arc, masqué par animate_leg
        for (int i = 0; i < 6; ++i) {
            if (!step.animate_leg[i]) continue;  // patte figée à start_feet
            if (step.use_arc) {
                // Trajectoire swing-like : lift + traverse + lower (réutilise la
                // formule du gait pour cohérence visuelle).
                foot_targets_[i] = GaitEngine::swing_trajectory(
                    step.start_feet[i], step.target_feet[i], t, step.arc_lift_mm);
            } else {
                foot_targets_[i] = Vec3D::lerp(step.start_feet[i], step.target_feet[i], t);
            }
        }
    }
    body_pose_.z = step.start_body_z + (step.target_body_z - step.start_body_z) * t;

    if (t >= 1.0) {
        if (step.use_angle_lerp) {
            // Snap angles finaux (déjà très proche, mais idempotent)
            last_angles_ = step.target_angles;
        } else {
            // Snap final pour les pattes animées (les autres restent à start)
            for (int i = 0; i < 6; ++i) {
                if (step.animate_leg[i]) foot_targets_[i] = step.target_feet[i];
            }
        }
        body_pose_.z = step.target_body_z;
        // Verrouille les angles si demandé par la step (poses curl
        // explicites comme BLOCK, sit replié) → l'IK inverse ne sera
        // plus appelée tant que pose_locked_ reste true.
        const bool lock = step.lock_angles_after;
        const auto lock_data = step.lock_angles_data;
        transition_queue_.pop_front();
        if (lock) {
            locked_angles_ = lock_data;
            pose_locked_ = true;
            // INVARIANT foot_targets_ : il doit TOUJOURS refléter la pose réelle
            // des pieds. Une step lock+angle-lerp (sit/block) ne met PAS à jour
            // foot_targets_ (c'est un lerp d'ANGLES) → sans ce refresh il resterait
            // périmé (= pose d'AVANT le lock), et toute transition suivante qui part
            // de foot_targets_ (go_home, exit_block, apply_mode_quad_*) démarrerait
            // d'une fausse pose (snap du stand, glitch exit_block...). On le
            // reconstruit depuis les angles verrouillés via FK → fix racine global.
            foot_targets_ = ik_.forward_kinematics(lock_data);
        }
    }
    // Étape 1.9 — quand la queue se vide après pop, reset les flags
    // d'auto-stand. Évite qu'une transition externe qui se termine déclenche
    // une fausse retract au prochain tick (parce que was_active_ stale).
    if (transition_queue_.empty()) {
        retract_active_ = false;
        was_active_ = false;
        home_transition_active_ = false;  // libère set_walk_input
    }
    return true;
}

void WalkEngine::solve_and_send() {
    // Convention : foot_targets_ contient les positions des pieds dans le repère
    // corps. Le body_lift d'un mode est appliqué en ajustant foot.z directement
    // (pas via body_pose_.z) — ça évite une double comptabilité et matche Java.
    //
    // Pendant le block, on autorise un dépassement de ±250 unités PWM au-delà
    // de la calib ODS pour permettre au femur de se lever davantage (la calib
    // conservative limite à ~80° physique, mais le servo peut aller plus loin).
    // replay_active_ : on rejoue des angles enregistrés (pose curl possible au
    // début) → clamp étendu comme pour le curl, pour reproduire fidèlement.
    const int clamp_margin = (pose_curl_active_ || replay_active_) ? 250 : 0;
    // Si la step en cours est use_angle_lerp, last_angles_ a déjà été set
    // par process_transition (lerp angles direct, pas via IK inverse). Ne
    // pas écraser. Idem pour pose_locked_ (post-transition curl figée) et
    // replay_active_ (last_angles_ = frame rejoué, posé par tick()).
    const bool angles_externally_set = pose_locked_ || replay_active_ ||
        (!transition_queue_.empty() && transition_queue_.front().use_angle_lerp
         && transition_queue_.front().started);
    // Pose corps manuelle (stick droit) — appliquée aussi pendant les transitions
    // foot-lerp pour que l'inclinaison persiste de façon cohérente. Pas
    // d'oscillation ici (les transitions ne marchent pas). Rotation [-1,1]→rad.
    constexpr double DEG2RAD = M_PI / 180.0;
    const double body_roll  = body_pose_.roll  * MAX_BODY_ROLL_DEG  * DEG2RAD;
    const double body_pitch = body_pose_.pitch * MAX_BODY_PITCH_DEG * DEG2RAD;
    const double body_yaw   = body_pose_.yaw   * MAX_BODY_YAW_DEG   * DEG2RAD;
    for (int i = 0; i < 6; ++i) {
        if (angles_externally_set) {
            // Garde last_angles_ tel quel (set par process_transition ou pose_locked_)
            if (pose_locked_) last_angles_[i] = locked_angles_[i];
        } else {
            const Vec3D foot_ik = apply_body_transform(
                foot_targets_[i], body_roll, body_pitch, body_yaw,
                body_pose_.x, body_pose_.y);
            last_angles_[i] = ik_.solve(i, foot_ik);
        }

        const LegConfig& leg = ik_.leg(i);
        if (last_angles_[i].valid) {
            int pwm_coxa  = IKSolver::angle_to_pwm(i, 0, last_angles_[i].coxa,  clamp_margin);
            int pwm_femur = IKSolver::angle_to_pwm(i, 1, last_angles_[i].femur, clamp_margin);
            int pwm_tibia = IKSolver::angle_to_pwm(i, 2, last_angles_[i].tibia, clamp_margin);
            last_pulses_[leg.servo_coxa]  = pwm_coxa;
            last_pulses_[leg.servo_femur] = pwm_femur;
            last_pulses_[leg.servo_tibia] = pwm_tibia;
        }
    }
    send_to_servos();
}

// --- Calcul des positions des pieds ---

void WalkEngine::compute_foot_positions(double dt, bool allow_new_lifts) {
    // Utilise l'input FILTRE (et non raw) pour que l'amplitude des pas (landing
    // target, stance push) ramp progressivement avec le filtre passe-bas 5%/tick,
    // en cohérence avec vel_mag (qui contrôle la cadence du cycle). Sans ça :
    // amplitude max instantanée + cadence qui ramp → ressenti "lent puis
    // brusquement rapide". Avec : amplitude et cadence accélèrent ensemble.
    double jx = apply_deadzone(filtered_input_.x, DEADZONE);
    double jy = apply_deadzone(filtered_input_.y, DEADZONE);
    double jr = apply_deadzone(filtered_input_.rotation, DEADZONE);

    // Poids du blend home_offset : 1.0 au moment du re-press, 0.0 après 500ms.
    const double offset_w = home_offset_active_ ? (1.0 - home_offset_t_) : 0.0;

    for (int i = 0; i < 6; ++i) {
        if (gait_.is_disabled(i)) {
            foot_targets_[i] = home_positions_[i];
            continue;
        }

        // effective_home : home decalee vers la position figée pré-walk au
        // moment du re-press. Blend 1→0 sur 500ms via home_offset_t_. Évite
        // que foot_targets saute de la position figée vers home au tick t0.
        const Vec3D home = home_positions_[i] + home_offset_[i] * offset_w;
        double sw = gait_.swing_progress(i);

        if (allow_new_lifts && sw >= 0.0 && sw < 0.1 && !swing_active_[i]) {
            // Liftoff : enregistrer la position actuelle du pied + snapshot
            // landing target (étape 1.8 G6b). Le snapshot sert à figer la
            // cible quand user release mid-swing : le swing complete vers
            // où il visait au liftoff au lieu de poursuivre une cible qui
            // rétrécit avec la decay de filtered_input_.
            swing_from_[i] = foot_targets_[i];
            swing_landing_[i] = compute_landing_target(i, home, jx, jy, jr);
            swing_active_[i] = true;
            stance_frozen_[i] = false;  // 1ère liftoff post re-press : libère le freeze
        } else if (sw < 0.0 && swing_active_[i]) {
            // Landing : poser le pied au sol, dans le repère corps
            // (home.z = LEG_SITTING_Z - body_lift du mode courant, pas
            // LEG_SITTING_Z brut qui serait en world frame).
            foot_targets_[i].z = home.z;
            swing_active_[i] = false;
        }

        if (swing_active_[i] && sw >= 0.0) {
            // Phase swing — trajectoire Java (piecewise + sinusoidal blend).
            // Si user_pressing (allow_new_lifts) : recompute landing fresh
            // pour permettre changements de direction mid-swing.
            // Sinon (user a release) : utiliser snapshot du liftoff → swing
            // complete vers la cible originale (étape 1.8 G6b).
            const Vec3D landing = allow_new_lifts
                ? compute_landing_target(i, home, jx, jy, jr)
                : swing_landing_[i];
            foot_targets_[i] = GaitEngine::swing_trajectory(
                swing_from_[i], landing, sw, step_height_);
        } else if (!swing_active_[i]) {
            // Phase stance — push au sol si user_pressing. Sinon (release),
            // freeze foot_targets à leur dernière valeur (étape 1.8 G6b) :
            // pas de retraction lente vers home pendant la decay de
            // filtered_input_, les pattes restent là où elles étaient.
            //
            // stance_frozen_[i] : flag set au re-press depuis idle pour
            // chaque patte au sol. Tant qu'elle n'a pas décollé (1er liftoff
            // post re-press), elle garde sa position figée. Évite le saut
            // foot_figé → home + move*coef visible au 1er tick après re-press.
            if (allow_new_lifts && !stance_frozen_[i]) {
                foot_targets_[i] = compute_stance_position(i, home);
            }
            // else : foot_targets_[i] inchangé (frozen ou stance_frozen)
        }
    }
}

Vec3D WalkEngine::compute_landing_target(int leg_id, const Vec3D& home,
                                          double jx, double jy, double jr) {
    // Cible d'atterrissage = home + offset dans la direction du mouvement.
    // Amplitude = MAX_REACH * SPREAD_FACTOR — même scale que compute_stance_position
    // pour que la fin de stance (= futur swing_from) et le landing du cycle
    // précédent s'alignent (pas de saut XY au landing→stance).
    double move_x = jx * MAX_REACH;
    double move_y = jy * MAX_REACH;

    if (std::fabs(jr) > 0.0) {
        double hx = home.x;
        double hy = home.y;
        double dist = std::sqrt(hx * hx + hy * hy);
        if (dist > 1e-6) {
            move_x += jr * MAX_REACH * (-hy / dist);
            move_y += jr * MAX_REACH * (hx / dist);
        }
    }

    return {
        home.x + move_x * SPREAD_FACTOR,
        home.y + move_y * SPREAD_FACTOR,
        home.z  // body frame — matche la z de stance au lieu de LEG_SITTING_Z (world)
    };
}

Vec3D WalkEngine::compute_swing_position(int leg_id, const Vec3D& home, double progress) {
    // Legacy — now using swing_trajectory directly in compute_foot_positions
    return home;
}

Vec3D WalkEngine::compute_stance_position(int leg_id, const Vec3D& home) {
    // Input filtré (cohérent avec compute_foot_positions) : l'amplitude du push
    // de stance suit la rampe du filtre 5%/tick au lieu de snap à fond.
    double jx = apply_deadzone(filtered_input_.x, DEADZONE);
    double jy = apply_deadzone(filtered_input_.y, DEADZONE);
    double jr = apply_deadzone(filtered_input_.rotation, DEADZONE);

    // Même move_x/move_y que compute_landing_target (MAX_REACH, sans PUSH_FACTOR)
    // pour que les amplitudes landing et stance correspondent.
    double move_x = jx * MAX_REACH;
    double move_y = jy * MAX_REACH;

    if (std::fabs(jr) > 0.0) {
        double hx = home.x;
        double hy = home.y;
        double dist = std::sqrt(hx * hx + hy * hy);
        if (dist > 1e-6) {
            move_x += jr * MAX_REACH * (-hy / dist);
            move_y += jr * MAX_REACH * (hx / dist);
        }
    }

    const LegPhase& ph = gait_.phase(leg_id);
    double cycle = gait_.cycle_position();

    double stance_progress = 0.5;
    if (!ph.is_disabled()) {
        // Bornes stance étendues pour couvrir les marges swing.
        // LegPhase::swing_progress() utilise margin=0.03 par défaut → la fenêtre
        // swing effective est [ph.start+0.03, ph.end-0.03]. La fenêtre stance
        // doit donc être [ph.end-0.03, ph.start+0.03] (wrap), pour que :
        //   - cycle = ph.end-0.03 (juste après landing) → progress=0 → pos=landing
        //   - cycle = ph.start+0.03 (juste avant liftoff) → progress=1 → pos=swing_from
        // Sans cette extension, les marges pré/post-swing tombaient dans une
        // zone où stance_progress saturait à 1 → saut visible du pied à l'autre
        // bout pendant ~21ms à chaque landing (étape 1.5 addendum).
        constexpr double MARGIN = 0.03;
        auto wrap01 = [](double p) {
            while (p < 0.0) p += 1.0;
            while (p >= 1.0) p -= 1.0;
            return p;
        };
        const double stance_start = wrap01(ph.end - MARGIN);
        const double stance_end   = wrap01(ph.start + MARGIN);

        if (stance_start <= stance_end) {
            double duration = stance_end - stance_start;
            if (duration > 1e-6)
                stance_progress = (cycle - stance_start) / duration;
        } else {
            double duration = (1.0 - stance_start) + stance_end;
            if (duration > 1e-6) {
                double elapsed = (cycle >= stance_start)
                    ? (cycle - stance_start)
                    : ((1.0 - stance_start) + cycle);
                stance_progress = elapsed / duration;
            }
        }
        stance_progress = std::clamp(stance_progress, 0.0, 1.0);
    }

    // Stance : le pied démarre au landing target (home + move*SPREAD_FACTOR)
    // et termine au backward symétrique (home - move*SPREAD_FACTOR).
    //   stance_progress=0 → coef = +1 → position = landing (forward)
    //   stance_progress=1 → coef = -1 → position = swing_from (backward)
    // Même amplitude SPREAD_FACTOR que landing → pas de saut XY au landing→stance.
    // Direction correcte : body avance → pied (repère corps) recule.
    const double coef = 1.0 - 2.0 * stance_progress;
    return {
        home.x + move_x * SPREAD_FACTOR * coef,
        home.y + move_y * SPREAD_FACTOR * coef,
        home.z
    };
}

Vec3D WalkEngine::apply_body_transform(const Vec3D& foot,
                                       double roll_rad, double pitch_rad,
                                       double yaw_rad,
                                       double tx_mm, double ty_mm) const {
    // foot_ik = R^T · (foot - T) : on incline/translate le corps pendant que les
    // pieds restent plantés au sol → l'IK voit le pied dans le repère du corps
    // déplacé. R^T (inverse de la rotation corps) = rotated_euler_inv.
    // T n'a pas de composante Z : la hauteur corps est portée par foot.z
    // (cf. CLAUDE.md "Convention foot.z en body frame"), donc l'inclure ici
    // double-comptabiliserait la translation Z des transitions (bounce/jump/mode).
    //
    // ⚠️ REMAP D'AXES : les paramètres (rx, ry, rz) de rotated_euler ne sont PAS
    // (roll, pitch, yaw) malgré les noms du commentaire de vec3d. Par le calcul
    // de la matrice (repère X=droite, Y=avant, Z=haut) :
    //   rx → rotation autour de Z = YAW    (tourner sur soi-même)
    //   ry → rotation autour de Y = ROLL   (pencher gauche/droite)
    //   rz → rotation autour de X = PITCH  (regarder haut/bas)
    // On envoie donc chaque rotation physique sur le bon slot :
    //   rx=yaw_rad, ry=roll_rad, rz=pitch_rad
    // (avant ce fix, yaw partait dans rz → "tourner" produisait un "regarder
    // haut/bas" et le stick horizontal pilotait du vertical — bug confirmé robot.)
    Vec3D p{foot.x - tx_mm, foot.y - ty_mm, foot.z};
    return p.rotated_euler_inv(/*rx=*/yaw_rad, /*ry=*/roll_rad, /*rz=*/pitch_rad);
}

void WalkEngine::send_to_servos() {
    if (!serial_ || !serial_->is_open()) return;

    std::vector<int> pulses(last_pulses_.begin(), last_pulses_.end());
    serial_->send_servo_positions(pulses);
}

// --- Commandes thread-safe ---

// Helper de detection idle (input proche de zero) — Caller doit tenir mutex_.
static inline bool _is_idle(const JoystickInput& in, double dz) {
    return std::fabs(in.x) < dz && std::fabs(in.y) < dz && std::fabs(in.rotation) < dz;
}

// Helper appelé après chaque update d'input pour gérer la transition idle →
// active. Combine :
//  1. Snap filtered = input → amplitude pleine instantanée
//  2. stance_frozen_ pour chaque patte au sol → pas de saut foot_figé →
//     position nominale du cycle gait. La patte garde sa position figée
//     jusqu'à son prochain liftoff, puis cycle normalement.
void WalkEngine::handle_idle_to_active_transition() {
    if (_is_idle(input_, DEADZONE)) return;
    filtered_input_ = input_;
    for (int i = 0; i < 6; ++i)
        stance_frozen_[i] = !swing_active_[i];  // patte au sol → frozen
}

void WalkEngine::set_walk_input(double x, double y) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (home_transition_active_) return;  // étape 1.9 : home non-interruptible
    if (keep_active_) return;             // maintien : stick gauche ignoré (pattes figées)
    if (crab_active_) y = 0.0;            // crabe : latéral (x) seul, pas d'avant/arrière
    const bool was_idle = _is_idle(input_, DEADZONE);
    input_.x = std::clamp(x, -1.0, 1.0);
    input_.y = std::clamp(y, -1.0, 1.0);
    if (was_idle) handle_idle_to_active_transition();
    preempt_retract_if_input();
}

void WalkEngine::set_rotation(double r) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (home_transition_active_) return;
    if (keep_active_ || crab_active_) return;  // pas de rotation walk en maintien/crabe
    const bool was_idle = _is_idle(input_, DEADZONE);
    input_.rotation = std::clamp(r, -1.0, 1.0);
    if (was_idle) handle_idle_to_active_transition();
    preempt_retract_if_input();
}

void WalkEngine::set_walk_input_rotation(double x, double y, double r) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (home_transition_active_) return;
    if (keep_active_) return;                  // maintien : stick gauche ignoré
    if (crab_active_) { y = 0.0; r = 0.0; }    // crabe : latéral seul
    const bool was_idle = _is_idle(input_, DEADZONE);
    input_.x = std::clamp(x, -1.0, 1.0);
    input_.y = std::clamp(y, -1.0, 1.0);
    input_.rotation = std::clamp(r, -1.0, 1.0);
    if (was_idle) handle_idle_to_active_transition();
    preempt_retract_if_input();
}

void WalkEngine::preempt_retract_if_input() {
    // Caller doit déjà tenir mutex_.
    //
    // Étape 1.9 — DECISION 2026-04-26 : retract NON interruptible.
    //
    // Tentative initiale : preempt par clear de la queue + graceful start
    // (home_offset blend) → produisait des comportements chaotiques des
    // pattes (swing_from / swing_landing recalcules avec effective_home
    // qui blend, trajectoires swing dérivantes, mauvaise interaction avec
    // le filtre passe-bas qui ramp en parallele).
    //
    // Approche retenue (plus simple, port Java) : le retract dure 500ms
    // max et n'est PAS preemptable. Si user re-press pendant le retract,
    // il doit attendre la fin de l'animation. C'est ce que fait p3.a.l()
    // en Java (transition synchrone bloquante). Pour minimiser l'attente,
    // on a deja un delai de grace cote tick() : le retract ne demarre
    // que quand was_active_ tombe a false ET la queue est vide. Si user
    // re-press avant que le retract ne demarre (input >DEADZONE), il sera
    // detecte par le gate has_input/user_pressing au tick suivant et le
    // walk reprend sans retract (comportement étape 1.8 freeze).
    //
    // Cette fonction reste donc un no-op : on conserve le nom pour
    // documenter qu'on a explicitement decide de NE PAS faire le preempt.
    (void)0;
}

void WalkEngine::clear_walk() {
    std::lock_guard<std::mutex> lock(mutex_);
    // Étape 1.8 G6b — clear_walk signale juste "user a lâché le stick" :
    // on remet l'input RAW à 0 → user_pressing devient false au prochain
    // tick → la logique de freeze dans compute_foot_positions prend le
    // relais (swings finissent vers leur snapshot landing, stance figée).
    //
    // ON NE FAIT PLUS :
    //   - foot_targets_ = home_positions_  (snappait à la position stand)
    //   - swing_active_.fill(false)        (coupait les swings en cours)
    //   - gait_.reset_cycle()              (perdait la position cycle)
    // …car ça court-circuitait le freeze de l'étape 1.8 en forçant les
    // pattes à retourner à home immédiatement.
    //
    // filtered_input_ continue de décay naturellement (~140ms) ; pendant
    // ce temps, has_input reste true et compute_foot_positions tourne pour
    // laisser les swings finir. Une fois filtré à 0 et swings finis, le
    // gate "has_input || any_swinging" passe à false → tout frozen.
    input_ = {0.0, 0.0, 0.0};
}

void WalkEngine::set_body_xy(double x, double y) {
    std::lock_guard<std::mutex> lock(mutex_);
    body_pose_.x = x;
    body_pose_.y = y;
}

void WalkEngine::set_body_z(double z) {
    std::lock_guard<std::mutex> lock(mutex_);
    body_pose_.z = z;
}

void WalkEngine::set_body_dive(double pitch, double roll) {
    std::lock_guard<std::mutex> lock(mutex_);
    // Copie brute pour la GUI (cf. body_input_pitch_) : le pad doit suivre le
    // stick physique même quand le dive est ignoré (hors keep).
    body_input_pitch_ = std::clamp(pitch, -1.0, 1.0);
    // Lever / pencher le corps (stick droit Y) = RÉSERVÉ au mode observation
    // (keep). En standard/race le stick droit ne sert qu'à tourner
    // (cf. set_body_rotate) ; pas de montée/descente/inclinaison du corps.
    // Choix user : statique = observation, pour viser une future caméra.
    if (!keep_active_) {
        body_pose_.pitch = 0.0;
        body_pose_.roll  = 0.0;
        return;
    }
    body_pose_.pitch = pitch;
    body_pose_.roll  = roll;
}

void WalkEngine::set_body_rotate(double yaw) {
    std::lock_guard<std::mutex> lock(mutex_);
    yaw = std::clamp(yaw, -1.0, 1.0);
    // Copie brute pour la GUI (le pad body doit suivre le stick physique quel
    // que soit le routage ci-dessous). Faite AVANT toute garde/retour anticipé.
    body_input_yaw_ = yaw;
    // Stick droit X = "tourner". Routage (validé robot 2026-06-22) :
    //   - en KEEP (observation, pattes figées) → orientation du corps : body yaw
    //     (le corps pivote sur place pieds plantés via apply_body_transform).
    //   - sinon (standard/race…) → STEERING (rotation de la démarche, input_.rotation
    //     / jr) DANS TOUS LES CAS : à l'arrêt le robot pivote sur lui-même (demi-tour
    //     en steppant), en marche il courbe sa trajectoire. (Le user veut un vrai
    //     "tourner sur soi-même", pas un twist 22° du corps.)
    // Signe inversé (-yaw) : test robot → stick à droite doit faire tourner à droite
    // (sinon inversé en avançant et sur place). NB : en marche ARRIÈRE, ça paraîtra
    // inversé = comportement "marche arrière de voiture", physiquement normal.
    // On annule l'autre canal pour ne jamais cumuler twist corps + steering.
    if (keep_active_) {
        body_pose_.yaw  = yaw;
        input_.rotation = 0.0;
        return;
    }

    // --- Branche STEERING : c'est un input de MARCHE, pas une pose corps. ---
    // Il doit donc suivre exactement le même protocole que set_walk_input /
    // set_rotation, sinon on perd le démarrage progressif :
    //   - garde home_transition_active_ (transition Home non-interruptible) ;
    //   - handle_idle_to_active_transition() au front idle→actif, qui snappe
    //     filtered_input_ ET fige les pattes au sol (stance_frozen_) jusqu'à
    //     leur prochain liftoff.
    // Sans ce dernier point, au RE-appui après un relâchement, filtered_input_
    // est retombé à ~0 et compute_stance_position réécrivait aussitôt les pieds
    // vers home → "les moteurs repassent en position 0 avant de repartir"
    // (constaté robot 2026-06-22) au lieu de repartir de la pose courante.
    if (home_transition_active_) return;
    const bool was_idle = _is_idle(input_, DEADZONE);
    input_.rotation = -yaw;
    body_pose_.yaw  = 0.0;
    if (was_idle) handle_idle_to_active_transition();
    preempt_retract_if_input();
}

void WalkEngine::clear_body() {
    std::lock_guard<std::mutex> lock(mutex_);
    body_pose_ = {0.0, 0.0, 0.0, 0.0, 0.0, 0.0};
    // Le stick droit alimente aussi le STEERING (input_.rotation) hors keep —
    // cf. set_body_rotate. Or les clients (controller/gamepad.py update_body,
    // GUI pad body) n'envoient JAMAIS "setrotate:0" au relâchement : ils
    // envoient "setclear". Sans ce reset, la rotation de marche restait à sa
    // dernière valeur → le robot tournait en boucle après avoir lâché le stick
    // (constaté robot 2026-06-22). set_body_rotate étant le seul producteur de
    // input_.rotation, ce reset ne peut rien écraser d'autre.
    input_.rotation = 0.0;
    // Stick droit relâché → le pad body de la GUI revient au centre.
    body_input_yaw_   = 0.0;
    body_input_pitch_ = 0.0;
}

// --- Failsafe pilote (PLAN_DEPORT_VIDEO étape 1) ---
// Sémantique détaillée : bloc PILOT_TIMEOUT_MS dans walk_engine.h.
// La coupure réutilise clear_walk()+clear_body() (exactement ce que fait le
// release deadman de gamepad.py : walkclear + setclear), appelés HORS mutex_
// car ils le prennent eux-mêmes.

void WalkEngine::note_pilot_command(int client_id) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (client_id != pilot_client_) {
        pilot_client_ = client_id;
        // Le nouveau pilote devra battre pour (ré)armer le watchdog : un
        // client ancien style qui reprend la main ne doit pas hériter de
        // l'armement du précédent (il déduplique, cf. 2.6).
        pilot_watchdog_armed_ = false;
    }
    pilot_last_sign_ = std::chrono::steady_clock::now();
}

void WalkEngine::note_pilot_beat(int client_id) {
    std::lock_guard<std::mutex> lock(mutex_);
    // Battement d'un non-pilote : ignoré. Il n'arme rien (sinon il pourrait
    // faire couper un pilote ancien style silencieux) et ne rafraîchit pas la
    // fraîcheur du pilote (sinon un spectateur qui bat masquerait la perte du
    // vrai pilote).
    if (client_id != pilot_client_) return;
    pilot_watchdog_armed_ = true;
    pilot_last_sign_ = std::chrono::steady_clock::now();
}

void WalkEngine::note_client_disconnect(int client_id) {
    bool was_pilot = false;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (client_id == pilot_client_) {
            was_pilot = true;
            pilot_client_ = -1;
            pilot_watchdog_armed_ = false;
        }
    }
    // Seule la déconnexion de CELUI QUI PILOTAIT coupe (règle §9 du plan) :
    // un client télémétrie qui part ne doit pas stopper le robot.
    if (was_pilot) {
        std::printf("[FAILSAFE] client %d (pilote) déconnecté → walkclear\n",
                    client_id);
        clear_walk();
        clear_body();
    }
}

void WalkEngine::check_pilot_freshness() {
    bool expired = false;
    int lost_id = -1;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (pilot_watchdog_armed_) {
            const double silence_ms =
                std::chrono::duration<double, std::milli>(
                    std::chrono::steady_clock::now() - pilot_last_sign_).count();
            if (silence_ms > PILOT_TIMEOUT_MS) {
                expired = true;
                lost_id = pilot_client_;
                // Edge-triggered : on coupe une fois puis on se désarme (pas
                // de walkclear en rafale). Pour reprendre la main après la
                // coupure, le client doit renvoyer une commande de mouvement
                // (redevient pilote), puis son prochain beat réarme.
                pilot_client_ = -1;
                pilot_watchdog_armed_ = false;
            }
        }
    }
    if (expired) {
        std::printf("[FAILSAFE] pilote %d silencieux > %.0f ms → walkclear\n",
                    lost_id, PILOT_TIMEOUT_MS);
        clear_walk();
        clear_body();
    }
}

void WalkEngine::set_gait(GaitType type) {
    std::lock_guard<std::mutex> lock(mutex_);
    gait_.set_gait(type);
}

void WalkEngine::set_mode_params(double step_height, double speed_mult, double step_time_ms) {
    std::lock_guard<std::mutex> lock(mutex_);
    step_height_ = step_height;
    speed_mult_ = speed_mult;
    step_time_ms_ = step_time_ms;
}

void WalkEngine::compute_stand_pulses() {
    // Calculer les PWM de la position debout via IK (home_positions)
    last_pulses_ = ik_.solve_all(home_positions_);
}

bool WalkEngine::reload_calibration() {
    std::lock_guard<std::mutex> lock(mutex_);
    bool ok = IKSolver::load_calibration();
    // Recalcule les PWM de la pose courante avec la nouvelle calib : le
    // changement est visible tout de suite dans la telemetrie (et sur les servos
    // si sending_active_), meme au repos.
    last_pulses_ = ik_.solve_all(foot_targets_);
    return ok;
}

void WalkEngine::toggle_torque() {
    std::lock_guard<std::mutex> lock(mutex_);
    torque_on_ = !torque_on_;
    // Torque = juste le relay (alimentation servos)
    // Ne force PAS de position, ne demarre PAS l'envoi
    if (serial_ && serial_->is_open()) {
        serial_->send_relay(torque_on_);
    }
}

void WalkEngine::toggle_crab() {
    std::lock_guard<std::mutex> lock(mutex_);
    crab_active_ = !crab_active_;
    if (crab_active_) {
        keep_active_ = false;        // exclusif avec keep
        input_.y = 0.0;              // plus d'avant/arrière : latéral seul
        input_.rotation = 0.0;
    }
}

void WalkEngine::toggle_keep() {
    std::lock_guard<std::mutex> lock(mutex_);
    keep_active_ = !keep_active_;
    if (keep_active_) {
        crab_active_ = false;        // exclusif avec crab
        input_ = {0.0, 0.0, 0.0};    // pattes figées : on stoppe le walk en cours
        filtered_input_ = {0.0, 0.0, 0.0};
    } else {
        // Sortie d'observation : on remet le corps droit, pas de tilt/yaw résiduel
        // qui traînerait en standard/race (où le stick droit ne tilte plus).
        body_pose_.pitch = 0.0;
        body_pose_.roll  = 0.0;
        body_pose_.yaw   = 0.0;
    }
}

bool WalkEngine::is_torque_on() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return torque_on_;
}

void WalkEngine::set_torque_state(bool on) {
    std::lock_guard<std::mutex> lock(mutex_);
    torque_on_ = on;
    if (serial_ && serial_->is_open()) {
        serial_->send_relay(on);
    }
}

void WalkEngine::stop_sending() {
    std::lock_guard<std::mutex> lock(mutex_);
    sending_active_ = false;
    input_ = {0.0, 0.0, 0.0};
    filtered_input_ = {0.0, 0.0, 0.0};
    gait_.reset_cycle();
    swing_active_.fill(false);
    stance_ = Stance::NONE;
}

WalkEngine::Stance WalkEngine::current_stance() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return stance_;
}

const char* WalkEngine::stance_name(Stance s) {
    switch (s) {
        case Stance::STAND: return "stand";
        case Stance::SIT:   return "sit";
        default:            return "none";
    }
}

WalkEngine::InputSnapshot WalkEngine::current_inputs() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return InputSnapshot{
        input_.x, input_.y, input_.rotation,
        // Stick droit BRUT (pas body_pose_) : hors keep il est routé vers le
        // steering, donc body_pose_.yaw/pitch sont nuls et le pad body de la
        // GUI resterait figé au centre. Cf. body_input_yaw_/body_input_pitch_.
        body_input_yaw_, body_input_pitch_
    };
}

// --- État ---

WalkState WalkEngine::get_state() const {
    std::lock_guard<std::mutex> lock(mutex_);
    WalkState state;
    state.foot_positions = foot_targets_;
    state.leg_angles = last_angles_;
    state.servo_pulses = last_pulses_;
    state.swing_active = swing_active_;
    state.body = body_pose_;
    state.gait = gait_.current_gait();
    state.cycle_pos = gait_.cycle_position();
    state.walking = (std::fabs(input_.x) > DEADZONE ||
                     std::fabs(input_.y) > DEADZONE ||
                     std::fabs(input_.rotation) > DEADZONE);
    state.torque_on = torque_on_;
    return state;
}

void WalkEngine::set_update_callback(UpdateCallback cb) {
    std::lock_guard<std::mutex> lock(mutex_);
    update_callback_ = std::move(cb);
}
