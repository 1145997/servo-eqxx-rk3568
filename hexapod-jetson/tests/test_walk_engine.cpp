#include "walk_engine.h"
#include <cassert>
#include <cmath>
#include <cstdio>
#include <chrono>
#include <thread>

static constexpr double EPS = 1e-3;

static void assert_near(double a, double b, double tol, const char* msg) {
    if (std::fabs(a - b) > tol) {
        std::fprintf(stderr, "FAIL: %s (%.4f != %.4f)\n", msg, a, b);
        std::abort();
    }
}

static void test_initial_state() {
    WalkEngine engine;
    WalkState state = engine.get_state();

    assert(!state.walking);
    assert_near(state.cycle_pos, 0.0, EPS, "initial cycle");
    assert_near(state.body.x, 0.0, EPS, "initial body x");
    assert_near(state.body.z, 0.0, EPS, "initial body z");
    assert(state.gait == GaitType::TRIPOD);

    // Les pieds doivent être aux positions home
    for (int i = 0; i < 6; ++i) {
        assert(state.foot_positions[i].z < -50.0); // FK home Z ≈ -94.7
    }

    std::puts("  initial state OK");
}

static void test_tick_no_input() {
    WalkEngine engine;

    // Sans input, le cycle ne doit pas avancer
    engine.tick(0.01);
    WalkState state = engine.get_state();

    assert(!state.walking);
    assert_near(state.cycle_pos, 0.0, EPS, "no input cycle");

    std::puts("  tick no input OK");
}

static void test_tick_with_input() {
    WalkEngine engine;
    engine.set_walk_input(1.0, 0.0); // Avancer

    // Faire quelques ticks
    for (int i = 0; i < 10; ++i) {
        engine.tick(0.01);
    }

    WalkState state = engine.get_state();
    assert(state.walking);
    assert(state.cycle_pos > 0.0);

    std::puts("  tick with input OK");
}

static void test_ik_valid_during_walk() {
    WalkEngine engine;
    engine.set_walk_input(0.5, 0.0);

    // Simuler 1 seconde de marche (100 ticks)
    int invalid_count = 0;
    for (int i = 0; i < 100; ++i) {
        engine.tick(0.01);
        WalkState state = engine.get_state();
        for (int leg = 0; leg < 6; ++leg) {
            if (!state.leg_angles[leg].valid) {
                invalid_count++;
            }
        }
    }

    std::printf("  IK invalides : %d/600\n", invalid_count);
    // Tolérer quelques invalides pendant les transitions
    assert(invalid_count < 30);

    std::puts("  IK valid during walk OK");
}

static void test_servo_pulses_range() {
    WalkEngine engine;
    engine.set_walk_input(0.8, 0.3);

    for (int i = 0; i < 50; ++i) {
        engine.tick(0.01);
    }

    WalkState state = engine.get_state();
    for (int i = 0; i < 18; ++i) {
        if (state.servo_pulses[i] != 0) { // 0 = pas encore calculé
            assert(state.servo_pulses[i] >= 500);
            assert(state.servo_pulses[i] <= 2500);
        }
    }

    std::puts("  servo pulses range OK");
}

static void test_clear_walk() {
    WalkEngine engine;
    engine.set_walk_input(1.0, 0.0);

    for (int i = 0; i < 20; ++i) engine.tick(0.01);
    assert(engine.get_state().walking);

    engine.clear_walk();
    WalkState state = engine.get_state();
    assert(!state.walking);
    assert_near(state.cycle_pos, 0.0, EPS, "clear cycle");

    std::puts("  clear walk OK");
}

static void test_body_pose() {
    WalkEngine engine;

    engine.set_body_xy(10.0, 5.0);
    engine.set_body_z(15.0);

    WalkState state = engine.get_state();
    assert_near(state.body.x, 10.0, EPS, "body x");
    assert_near(state.body.y, 5.0, EPS, "body y");
    assert_near(state.body.z, 15.0, EPS, "body z");

    // Rotations corps (yaw/pitch/roll) : stockées dans body_pose_ uniquement en
    // keep (observation). Hors keep, rotate → steering et dive → ignoré.
    engine.toggle_keep();
    engine.set_body_rotate(0.3);
    engine.set_body_dive(0.1, 0.2);
    state = engine.get_state();
    assert_near(state.body.yaw, 0.3, EPS, "body yaw (keep)");
    assert_near(state.body.pitch, 0.1, EPS, "body pitch (keep)");
    assert_near(state.body.roll, 0.2, EPS, "body roll (keep)");
    engine.toggle_keep();          // sortie keep → corps remis droit

    engine.clear_body();
    state = engine.get_state();
    assert_near(state.body.x, 0.0, EPS, "clear body x");
    assert_near(state.body.pitch, 0.0, EPS, "clear body pitch");

    std::puts("  body pose OK");
}

static void test_gait_change() {
    WalkEngine engine;
    assert(engine.get_state().gait == GaitType::TRIPOD);

    engine.set_gait(GaitType::WAVE);
    assert(engine.get_state().gait == GaitType::WAVE);

    engine.set_gait(GaitType::QUADRUPED);
    assert(engine.get_state().gait == GaitType::QUADRUPED);

    std::puts("  gait change OK");
}

static void test_mode_params() {
    WalkEngine engine;

    // Mode RACE : step_height=30, speed=2.0
    engine.set_mode_params(30.0, 2.0, 1000.0);
    engine.set_walk_input(1.0, 0.0);

    // Avec speed_mult=2.0, le cycle devrait avancer 2x plus vite
    for (int i = 0; i < 50; ++i) engine.tick(0.01);
    double fast_pos = engine.get_state().cycle_pos;

    // Comparer avec speed_mult=1.0
    WalkEngine engine2;
    engine2.set_mode_params(30.0, 1.0, 1000.0);
    engine2.set_walk_input(1.0, 0.0);
    for (int i = 0; i < 50; ++i) engine2.tick(0.01);
    double normal_pos = engine2.get_state().cycle_pos;

    // Le cycle rapide devrait être environ 2x plus avancé
    // (modulo wrap-around, donc on vérifie juste que c'est différent)
    assert(std::fabs(fast_pos - normal_pos) > 0.01);

    std::puts("  mode params OK");
}

static void test_go_home() {
    WalkEngine engine;
    engine.set_walk_input(1.0, 0.5);
    engine.set_body_xy(10.0, 10.0);

    for (int i = 0; i < 30; ++i) engine.tick(0.01);

    engine.go_home();
    WalkState state = engine.get_state();
    assert(!state.walking);
    assert_near(state.body.x, 0.0, EPS, "home body x");
    assert_near(state.cycle_pos, 0.0, EPS, "home cycle");

    std::puts("  go home OK");
}

static void test_sit() {
    WalkEngine engine;
    engine.sit();

    WalkState state = engine.get_state();
    for (int i = 0; i < 6; ++i) {
        assert(state.foot_positions[i].z > -30.0); // sit remonte les pieds
    }

    std::puts("  sit OK");
}

static void test_rotation_input() {
    WalkEngine engine;
    engine.set_rotation(0.5);

    for (int i = 0; i < 50; ++i) engine.tick(0.01);

    WalkState state = engine.get_state();
    assert(state.walking);

    std::puts("  rotation input OK");
}

static void test_deadzone() {
    WalkEngine engine;
    // Input sous le seuil deadzone (0.03)
    engine.set_walk_input(0.02, 0.01);

    engine.tick(0.01);
    assert(!engine.get_state().walking);

    std::puts("  deadzone OK");
}

static void test_start_stop() {
    WalkEngine engine;

    engine.start(nullptr); // Pas de serial
    assert(engine.is_running());

    std::this_thread::sleep_for(std::chrono::milliseconds(50));

    engine.stop();
    assert(!engine.is_running());

    std::puts("  start/stop OK");
}

static void test_swing_lifts_foot() {
    WalkEngine engine;
    engine.set_walk_input(1.0, 0.0);

    double home_z = engine.get_state().foot_positions[0].z;
    bool found_lifted = false;
    for (int i = 0; i < 100; ++i) {
        engine.tick(0.01);
        WalkState state = engine.get_state();
        for (int leg = 0; leg < 6; ++leg) {
            if (state.foot_positions[leg].z > home_z + 1.0) {
                found_lifted = true;
                break;
            }
        }
        if (found_lifted) break;
    }
    assert(found_lifted);

    std::puts("  swing lifts foot OK");
}

int main() {
    std::puts("=== Test WalkEngine ===");
    test_initial_state();
    test_tick_no_input();
    test_tick_with_input();
    test_ik_valid_during_walk();
    test_servo_pulses_range();
    test_clear_walk();
    test_body_pose();
    test_gait_change();
    test_mode_params();
    test_go_home();
    test_sit();
    test_rotation_input();
    test_deadzone();
    test_start_stop();
    test_swing_lifts_foot();
    std::puts("=== Tous les tests WalkEngine passent ===");
    return 0;
}
