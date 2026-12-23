// Test d'intégration de la pose corps (étape 1 : câbler body_pose_ → pieds) et
// du routage du stick droit (steering / observation).
//
// Schéma validé robot (2026-06-22) :
//   - hors keep (standard/race…) : stick droit X → STEERING (input_.rotation, signe
//     inversé) → le robot tourne sur lui-même à l'arrêt, courbe en marche.
//   - en keep (observation, pattes figées) : stick droit → orientation du corps
//     (yaw + pitch/roll), via apply_body_transform. Le dive (pitch/roll) n'agit
//     QUE dans keep.
//   - pose corps nulle → identité (pas de perturbation du stand/walk).
//
// require() (toujours actif) et PAS assert() : la build Release définit NDEBUG,
// qui strippe assert(). Fichier séparé de test_walk_engine.cpp (asserts hérités
// cassés qui abortent en Debug).

#include "walk_engine.h"

#include <array>
#include <cmath>
#include <cstdio>
#include <cstdlib>

static void require(bool cond, const char* msg) {
    if (!cond) {
        std::fprintf(stderr, "FAIL: %s\n", msg);
        std::abort();
    }
}

static void settle(WalkEngine& e, int n = 12) {
    for (int i = 0; i < n; ++i) e.tick(0.007);
}

static std::array<int, 18> pulses(WalkEngine& e) {
    return e.get_state().servo_pulses;
}

static bool any_differ(const std::array<int, 18>& a, const std::array<int, 18>& b) {
    for (int i = 0; i < 18; ++i) if (a[i] != b[i]) return true;
    return false;
}

// Pose corps nulle = identité : commander une rotation (en keep) puis sortir de
// keep (corps remis droit) doit ramener exactement aux PWM de base.
static void test_zero_pose_is_identity() {
    WalkEngine engine;
    engine.stand();
    settle(engine);
    auto base = pulses(engine);

    engine.toggle_keep();
    engine.set_body_rotate(0.7);
    settle(engine);
    engine.toggle_keep();   // sortie keep : pitch/roll/yaw remis à 0
    settle(engine);
    auto cleared = pulses(engine);

    for (int i = 0; i < 18; ++i)
        require(base[i] == cleared[i], "zero pose must be identity (servo PWM)");
    std::puts("  zero pose is identity OK");
}

// En keep, le yaw corps (viser) doit modifier les PWM via apply_body_transform.
static void test_keep_body_yaw_changes_servos() {
    WalkEngine engine;
    engine.stand();
    engine.toggle_keep();
    settle(engine);
    auto base = pulses(engine);

    engine.set_body_rotate(0.8);
    settle(engine);
    require(any_differ(base, pulses(engine)), "keep body yaw must change servos");
    std::puts("  keep body yaw changes servos OK");
}

// Le dive (pitch/roll, stick droit Y) est RÉSERVÉ au mode keep : ignoré sinon.
static void test_body_dive_gated_to_keep() {
    WalkEngine engine;
    engine.stand();
    settle(engine);
    auto base = pulses(engine);

    engine.set_body_dive(0.8, 0.0);     // hors keep → ignoré
    settle(engine);
    require(!any_differ(base, pulses(engine)), "dive must be ignored outside keep");

    engine.toggle_keep();
    engine.set_body_dive(0.8, 0.0);     // keep → agit
    settle(engine);
    require(any_differ(base, pulses(engine)), "dive must act in keep");
    std::puts("  body dive gated to keep OK");
}

// Routage du stick droit X :
//   hors keep → steering (input_.rotation = -yaw) ; en keep → body yaw.
static void test_right_stick_routing() {
    WalkEngine engine;
    engine.stand();

    // NB : on vérifie la pose corps RÉELLE via get_state().body (= body_pose_,
    // ce qui est appliqué à l'IK), et pas current_inputs().body_yaw qui est le
    // miroir du stick physique pour la GUI (cf. test_gui_snapshot_*).
    engine.set_body_rotate(0.8);        // hors keep → steering, signe inversé
    require(std::fabs(engine.current_inputs().walk_rot - (-0.8)) < 1e-6,
            "standard: rotate -> steering (-yaw)");
    require(std::fabs(engine.get_state().body.yaw) < 1e-6,
            "standard: no body twist (le corps ne se tord pas)");

    engine.toggle_keep();
    engine.set_body_rotate(0.8);        // keep → body yaw (viser)
    require(std::fabs(engine.get_state().body.yaw - 0.8) < 1e-6,
            "keep: rotate -> body yaw");
    require(std::fabs(engine.current_inputs().walk_rot) < 1e-6,
            "keep: no steering");
    std::puts("  right stick routing OK");
}

// Sync GUI : le snapshot d'inputs doit refléter le stick droit PHYSIQUE, même
// hors keep où il est routé vers le steering (sinon le pad body de la GUI reste
// figé au centre quand on bouge la manette — constaté 2026-06-22).
static void test_gui_snapshot_mirrors_right_stick() {
    WalkEngine engine;
    engine.stand();

    engine.set_body_rotate(0.6);
    engine.set_body_dive(-0.4, 0.0);
    auto s = engine.current_inputs();
    require(std::fabs(s.body_yaw - 0.6) < 1e-6, "snapshot must mirror right stick X (hors keep)");
    require(std::fabs(s.body_pitch - (-0.4)) < 1e-6, "snapshot must mirror right stick Y (hors keep)");

    // En keep aussi (là le stick pilote réellement la pose corps).
    engine.toggle_keep();
    engine.set_body_rotate(-0.5);
    engine.set_body_dive(0.7, 0.0);
    s = engine.current_inputs();
    require(std::fabs(s.body_yaw - (-0.5)) < 1e-6, "snapshot must mirror right stick X (keep)");
    require(std::fabs(s.body_pitch - 0.7) < 1e-6, "snapshot must mirror right stick Y (keep)");

    // Relâchement → le pad revient au centre.
    engine.clear_body();
    s = engine.current_inputs();
    require(std::fabs(s.body_yaw) < 1e-6 && std::fabs(s.body_pitch) < 1e-6,
            "snapshot must recenter on release");
    std::puts("  GUI snapshot mirrors right stick OK");
}

// Relâchement du stick droit : les clients envoient "setclear" (jamais
// "setrotate:0") → clear_body() doit AUSSI couper le steering, sinon le robot
// tourne en boucle indéfiniment (bug constaté robot 2026-06-22).
static void test_clear_body_stops_steering() {
    WalkEngine engine;
    engine.stand();

    engine.set_body_rotate(0.8);        // hors keep → steering
    require(std::fabs(engine.current_inputs().walk_rot - (-0.8)) < 1e-6,
            "steering must be armed before clear");

    engine.clear_body();                // = commande TCP "setclear" (stick lâché)
    require(std::fabs(engine.current_inputs().walk_rot) < 1e-6,
            "clear_body must stop steering (no endless spin)");

    // Et le gait doit finir par se figer (plus d'input) : on laisse retomber
    // le filtre + les swings en cours, puis on vérifie que le cycle ne bouge plus.
    for (int i = 0; i < 400; ++i) engine.tick(0.007);
    const double c1 = engine.get_state().cycle_pos;
    for (int i = 0; i < 60; ++i) engine.tick(0.007);
    require(std::fabs(engine.get_state().cycle_pos - c1) < 1e-9,
            "gait must stop advancing after release");
    std::puts("  clear_body stops steering OK");
}

// Ré-appui du stick droit après un relâchement : les pattes doivent repartir de
// leur pose FIGÉE, pas se remettre en position de base d'abord (bug constaté
// robot 2026-06-22 : "les moteurs se remettent en position 0 avant de repartir").
// Mécanisme : handle_idle_to_active_transition() (snap du filtre + stance_frozen_).
static void test_repress_resumes_from_frozen_pose() {
    WalkEngine engine;
    engine.stand();

    // 1) rotation : les pieds quittent la pose home
    engine.set_body_rotate(0.8);
    for (int i = 0; i < 150; ++i) engine.tick(0.007);

    // 2) relâchement : on laisse tout se figer (swings finis, filtre retombé)
    engine.clear_body();
    for (int i = 0; i < 400; ++i) engine.tick(0.007);
    const auto frozen = engine.get_state().foot_positions;

    // 3) ré-appui : le 1er tick ne doit PAS ramener les pieds vers la pose de base
    engine.set_body_rotate(0.8);
    engine.tick(0.007);
    const auto after = engine.get_state().foot_positions;

    for (int i = 0; i < 6; ++i) {
        const double d = (after[i] - frozen[i]).length();
        if (d > 5.0) {
            std::fprintf(stderr,
                "FAIL: patte %d saute de %.1fmm au ré-appui (doit repartir de la pose figée)\n",
                i, d);
            std::abort();
        }
    }
    std::puts("  repress resumes from frozen pose OK");
}

// À l'arrêt (hors keep), tourner doit faire avancer le gait → le robot pivote
// sur lui-même (demi-tour en steppant), pas un simple twist du corps.
static void test_standstill_steering_advances_gait() {
    WalkEngine engine;
    engine.stand();
    engine.set_body_rotate(0.8);        // hors keep → steering
    for (int i = 0; i < 30; ++i) engine.tick(0.007);
    require(engine.get_state().cycle_pos > 0.0,
            "standstill steering must advance gait (turn in place)");
    std::puts("  standstill steering turns in place OK");
}

// Les PWM doivent rester dans la plage matérielle safe même avec pose corps max
// (en keep pour exercer yaw + pitch + roll).
static void test_body_pose_pulses_in_range() {
    WalkEngine engine;
    engine.stand();
    engine.toggle_keep();
    engine.set_body_dive(1.0, 1.0);
    engine.set_body_rotate(1.0);
    settle(engine, 20);
    auto p = pulses(engine);
    for (int i = 0; i < 18; ++i) {
        if (p[i] != 0) {
            require(p[i] >= 500, "servo PWM >= 500");
            require(p[i] <= 2500, "servo PWM <= 2500");
        }
    }
    std::puts("  body pose pulses in range OK");
}

int main() {
    std::puts("=== Test body transform (étape 1) ===");
    test_zero_pose_is_identity();
    test_keep_body_yaw_changes_servos();
    test_body_dive_gated_to_keep();
    test_right_stick_routing();
    test_gui_snapshot_mirrors_right_stick();
    test_clear_body_stops_steering();
    test_repress_resumes_from_frozen_pose();
    test_standstill_steering_advances_gait();
    test_body_pose_pulses_in_range();
    std::puts("=== Tous les tests body transform passent ===");
    return 0;
}
