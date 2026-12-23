#include "mode_manager.h"
#include <cassert>
#include <cmath>
#include <cstdio>

static void test_initial_mode() {
    ModeManager mgr;
    assert(mgr.current_mode() == RobotMode::STANDARD);
    assert(mgr.current_params().name == "standard");
    std::puts("  initial mode OK");
}

static void test_all_modes_params() {
    ModeManager mgr;

    // Vérifier les valeurs du CLAUDE.md
    auto s = mgr.params(RobotMode::STANDARD);
    assert(s.radius == 220);
    assert(s.body_lift == 40);
    assert(s.step_lift == 40);
    assert(std::fabs(s.speed_factor - 1.0) < 0.01);

    auto r = mgr.params(RobotMode::RACE);
    assert(r.radius == 210);
    assert(r.step_lift == 30);
    assert(std::fabs(r.speed_factor - 2.0) < 0.01);

    auto o = mgr.params(RobotMode::OFFROAD);
    assert(o.radius == 230);
    assert(o.step_lift == 99);
    assert(std::fabs(o.speed_factor - 0.6) < 0.01);

    auto q = mgr.params(RobotMode::QUADRUPED);
    assert(q.default_gait == GaitType::QUADRUPED);
    assert(std::fabs(q.speed_factor - 0.8) < 0.01);

    auto b = mgr.params(RobotMode::BLOCK);
    assert(b.radius == 185);
    assert(b.body_lift == -40);
    assert(b.step_lift == 80);

    std::puts("  all modes params OK");
}

static void test_set_mode() {
    ModeManager mgr;

    mgr.set_mode(RobotMode::RACE);
    assert(mgr.current_mode() == RobotMode::RACE);
    assert(mgr.current_params().name == "race");

    mgr.set_mode(RobotMode::OFFROAD);
    assert(mgr.current_mode() == RobotMode::OFFROAD);

    std::puts("  set mode OK");
}

static void test_apply_to_engine() {
    ModeManager mgr;
    WalkEngine engine;

    mgr.set_mode(RobotMode::QUADRUPED);
    mgr.apply_to(engine);

    assert(engine.gait_engine().current_gait() == GaitType::QUADRUPED);

    mgr.set_mode(RobotMode::OFFROAD);
    mgr.apply_to(engine);

    assert(engine.gait_engine().current_gait() == GaitType::WAVE);

    std::puts("  apply to engine OK");
}

static void test_mode_from_command() {
    assert(ModeManager::mode_from_command("standard") == RobotMode::STANDARD);
    assert(ModeManager::mode_from_command("race") == RobotMode::RACE);
    assert(ModeManager::mode_from_command("offroad") == RobotMode::OFFROAD);
    assert(ModeManager::mode_from_command("custom") == RobotMode::CUSTOM);
    assert(ModeManager::mode_from_command("quad") == RobotMode::QUADRUPED);
    assert(ModeManager::mode_from_command("block") == RobotMode::BLOCK);
    assert(ModeManager::mode_from_command("unknown") == RobotMode::STANDARD);

    std::puts("  mode from command OK");
}

static void test_mode_name() {
    assert(ModeManager::mode_name(RobotMode::STANDARD) == "standard");
    assert(ModeManager::mode_name(RobotMode::RACE) == "race");
    assert(ModeManager::mode_name(RobotMode::QUADRUPED) == "quad");

    std::puts("  mode name OK");
}

int main() {
    std::puts("=== Test ModeManager ===");
    test_initial_mode();
    test_all_modes_params();
    test_set_mode();
    test_apply_to_engine();
    test_mode_from_command();
    test_mode_name();
    std::puts("=== Tous les tests ModeManager passent ===");
    return 0;
}
