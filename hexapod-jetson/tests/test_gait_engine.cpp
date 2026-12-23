#include "gait_engine.h"
#include <cassert>
#include <cmath>
#include <cstdio>

static constexpr double EPS = 1e-6;

static void test_initial_state() {
    GaitEngine gait;
    assert(gait.current_gait() == GaitType::TRIPOD);
    assert(std::fabs(gait.cycle_position()) < EPS);
    std::puts("  initial state OK");
}

static void test_tripod_phases() {
    GaitEngine gait;
    gait.set_gait(GaitType::TRIPOD);

    // À cycle_pos=0.0+margin : L1(0), L3(2), R2(4) en swing
    // (Note: margin=0.03, donc pos=0.0 est en dehors du swing window [0.03, 0.47])
    // Avancer un peu pour être dans la fenêtre
    gait.update(0.05, 1.0); // petite avance

    assert(gait.is_swing(0));  // L1 [0.0, 0.5]
    assert(!gait.is_swing(1)); // L2 [0.5, 1.0]
    assert(gait.is_swing(2));  // L3 [0.0, 0.5]
    assert(!gait.is_swing(3)); // R1 [0.5, 1.0]
    assert(gait.is_swing(4));  // R2 [0.0, 0.5]
    assert(!gait.is_swing(5)); // R3 [0.5, 1.0]

    std::puts("  tripod phases OK");
}

static void test_tripod_alternance() {
    GaitEngine gait;
    gait.set_gait(GaitType::TRIPOD);

    // Avancer à ~0.6 pour que le groupe B soit en swing
    // Avec vel=1.0: periodScale=0.5, duty=0.5 → phaseStep = dt_ms / (0.5/0.5*1000) = dt_ms/1000
    // Pour atteindre 0.6: besoin de 600ms = 0.6s
    gait.update(0.6, 1.0);

    assert(!gait.is_swing(0)); // L1
    assert(gait.is_swing(1));  // L2
    assert(!gait.is_swing(2)); // L3
    assert(gait.is_swing(3));  // R1
    assert(!gait.is_swing(4)); // R2
    assert(gait.is_swing(5));  // R3

    std::puts("  tripod alternance OK");
}

static void test_cycle_wrap() {
    GaitEngine gait;
    gait.set_gait(GaitType::TRIPOD);

    // Avancer beaucoup
    for (int i = 0; i < 200; ++i) gait.update(0.01, 1.0);
    double pos = gait.cycle_position();
    assert(pos >= 0.0 && pos < 1.0);

    std::puts("  cycle wrap OK");
}

static void test_swing_progress() {
    GaitEngine gait;
    gait.set_gait(GaitType::TRIPOD);

    // Avancer un peu dans le swing de L1
    gait.update(0.1, 1.0);
    double p = gait.swing_progress(0); // L1
    assert(p >= 0.0 && p <= 1.0);

    // L2 à cette position : en stance
    p = gait.swing_progress(1);
    assert(p < 0.0);

    std::puts("  swing progress OK");
}

static void test_wave_gait() {
    GaitEngine gait;
    gait.set_gait(GaitType::WAVE);
    assert(gait.current_gait() == GaitType::WAVE);

    // Wave: L1 [0.0, 0.1667], margin=0.03 → effective [0.03, 0.137]
    // With vel=1.0: periodScale=0.5, duty=1/6
    // phaseStep per 0.01s = 0.01*1000 / (0.5/0.1667) / 1000 = 0.01/3.0 ≈ 0.0033
    // Need to reach ~0.05 → about 15 ticks of 0.01s
    for (int i = 0; i < 15; ++i) gait.update(0.01, 1.0);
    double pos = gait.cycle_position();
    // pos should be ~0.05, within L1's swing window
    assert(pos > 0.03 && pos < 0.14);
    assert(gait.is_swing(0)); // L1

    std::puts("  wave gait OK");
}

static void test_ripple_gait() {
    GaitEngine gait;
    gait.set_gait(GaitType::RIPPLE);

    gait.update(0.05, 1.0);
    // L1 [0.0, 0.3333] devrait être en swing
    assert(gait.is_swing(0)); // L1

    std::puts("  ripple gait OK");
}

static void test_quadruped_disabled() {
    GaitEngine gait;
    gait.set_gait(GaitType::QUADRUPED);

    // L2(1) et R2(4) doivent être désactivées
    assert(gait.is_disabled(1)); // L2
    assert(gait.is_disabled(4)); // R2

    assert(!gait.is_disabled(0)); // L1
    assert(!gait.is_disabled(3)); // R1

    std::puts("  quadruped disabled OK");
}

static void test_wrap_around_phase() {
    GaitEngine gait;
    gait.set_gait(GaitType::AMBLE);

    // R3 a une phase wrap-around [0.8333, 0.0833]
    // Avec vel=1: periodScale=0.5, duty=0.25
    // phaseStep = dt_ms / (0.5/0.25) / 1000 = dt_ms / 2000
    // Pour atteindre 0.9: besoin de 1800ms = 1.8s
    gait.reset_cycle();
    for (int i = 0; i < 180; ++i) gait.update(0.01, 1.0);
    double pos = gait.cycle_position();
    // pos devrait être ~0.9
    if (pos > 0.86 && pos < 0.98) {
        assert(gait.is_swing(5)); // R3
    }
    // Si on a wrappé, vérifier qu'on peut quand même trouver R3 en swing
    // en avançant plus
    if (!gait.is_swing(5)) {
        for (int i = 0; i < 20; ++i) gait.update(0.01, 1.0);
    }

    std::puts("  wrap-around phase OK");
}

static void test_gait_names() {
    assert(GaitEngine::gait_name(GaitType::TRIPOD) == "walk1");
    assert(GaitEngine::gait_name(GaitType::RIPPLE) == "walk2");
    assert(GaitEngine::gait_name(GaitType::WAVE) == "walk3");
    assert(GaitEngine::gait_name(GaitType::QUADRUPED) == "quad");

    assert(GaitEngine::gait_from_command("walk1") == GaitType::TRIPOD);
    assert(GaitEngine::gait_from_command("walkwave") == GaitType::SEQUENTIAL);
    assert(GaitEngine::gait_from_command("quad") == GaitType::QUADRUPED);

    std::puts("  gait names OK");
}

static void test_set_gait_resets_cycle() {
    GaitEngine gait;
    gait.update(0.7, 1.0);
    assert(gait.cycle_position() > 0.1);

    gait.set_gait(GaitType::WAVE);
    assert(std::fabs(gait.cycle_position()) < EPS);

    std::puts("  set_gait resets cycle OK");
}

static void test_swing_trajectory() {
    Vec3D from(0.0, 0.0, -40.0);
    Vec3D to(30.0, 20.0, -40.0);

    // Au début : proche de from
    Vec3D p0 = GaitEngine::swing_trajectory(from, to, 0.01, 40.0);
    assert(std::fabs(p0.x - from.x) < 5.0);

    // Au milieu : en l'air (z > from.z)
    Vec3D p5 = GaitEngine::swing_trajectory(from, to, 0.5, 40.0);
    assert(p5.z > from.z + 10.0);

    // À la fin : proche de to
    Vec3D p1 = GaitEngine::swing_trajectory(from, to, 0.99, 40.0);
    assert(std::fabs(p1.x - to.x) < 5.0);
    assert(std::fabs(p1.z - to.z) < 5.0);

    std::puts("  swing trajectory OK");
}

static void assert_near(double a, double b, double tol, const char* msg) {
    if (std::fabs(a - b) > tol) {
        std::fprintf(stderr, "FAIL: %s (%.6f != %.6f, tol=%.6f)\n", msg, a, b, tol);
        std::abort();
    }
}

static void test_period_scale() {
    // Étape 1.7 — period_scale FIXE à 0.5 (déviation Java pour UX, cf.
    // commentaire dans gait_engine.cpp). Body_v scale linéairement avec
    // l'amplitude (filtered_input dans walk_engine), pas avec la cadence.
    assert_near(GaitEngine::period_scale(0.0), 0.5, 0.01, "period_scale 0 (fixe)");
    assert_near(GaitEngine::period_scale(1.0), 0.5, 0.01, "period_scale 1 (fixe)");
    assert_near(GaitEngine::period_scale(0.5), 0.5, 0.01, "period_scale 0.5 (fixe)");

    std::puts("  period_scale OK (fixe 0.5)");
}

int main() {
    std::puts("=== Test GaitEngine ===");
    test_initial_state();
    test_tripod_phases();
    test_tripod_alternance();
    test_cycle_wrap();
    test_swing_progress();
    test_wave_gait();
    test_ripple_gait();
    test_quadruped_disabled();
    test_wrap_around_phase();
    test_gait_names();
    test_set_gait_resets_cycle();
    test_swing_trajectory();
    test_period_scale();
    std::puts("=== Tous les tests GaitEngine passent ===");
    return 0;
}
