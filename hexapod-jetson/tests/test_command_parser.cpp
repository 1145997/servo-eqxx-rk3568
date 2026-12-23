#include "command_parser.h"
#include <cassert>
#include <cmath>
#include <cstdio>
#include <string>

static constexpr double EPS = 0.001;

static void test_walk_commands() {
    auto cmd = CommandParser::parse("walk1:0.5,0.3");
    assert(cmd.type == ParsedCommand::WALK);
    assert(cmd.gait == GaitType::TRIPOD);
    assert(std::fabs(cmd.x - 0.5) < EPS);
    assert(std::fabs(cmd.y - 0.3) < EPS);

    cmd = CommandParser::parse("walk2:-1.0,0.0");
    assert(cmd.type == ParsedCommand::WALK);
    assert(cmd.gait == GaitType::RIPPLE);  // walk2 = ripple (mode 6)
    assert(std::fabs(cmd.x - (-1.0)) < EPS);

    cmd = CommandParser::parse("walk3:0.0,0.8");
    assert(cmd.gait == GaitType::WAVE);    // walk3 = wave (mode 7)

    cmd = CommandParser::parse("walk15:0.2,0.4");
    assert(cmd.gait == GaitType::AMBLE);

    cmd = CommandParser::parse("walk25:0.1,0.9");
    assert(cmd.gait == GaitType::RIPPLE_EXT);

    cmd = CommandParser::parse("walkwave:0.6,0.0");
    assert(cmd.gait == GaitType::SEQUENTIAL);

    std::puts("  walk commands OK");
}

static void test_walkclear() {
    auto cmd = CommandParser::parse("walkclear");
    assert(cmd.type == ParsedCommand::WALK_CLEAR);
    std::puts("  walkclear OK");
}

static void test_setxy() {
    auto cmd = CommandParser::parse("setxy:10.5,-3.2");
    assert(cmd.type == ParsedCommand::SET_XY);
    assert(std::fabs(cmd.x - 10.5) < EPS);
    assert(std::fabs(cmd.y - (-3.2)) < EPS);
    std::puts("  setxy OK");
}

static void test_setvw() {
    auto cmd = CommandParser::parse("setvw:0.1,0.2");
    assert(cmd.type == ParsedCommand::SET_VW);
    assert(std::fabs(cmd.v - 0.1) < EPS);
    assert(std::fabs(cmd.w - 0.2) < EPS);
    std::puts("  setvw OK");
}

static void test_setxyvw() {
    auto cmd = CommandParser::parse("setxyvw:1.0,2.0,0.3,0.4");
    assert(cmd.type == ParsedCommand::SET_XYVW);
    assert(std::fabs(cmd.x - 1.0) < EPS);
    assert(std::fabs(cmd.y - 2.0) < EPS);
    assert(std::fabs(cmd.v - 0.3) < EPS);
    assert(std::fabs(cmd.w - 0.4) < EPS);
    std::puts("  setxyvw OK");
}

static void test_setrotate() {
    auto cmd = CommandParser::parse("setrotate:0.5");
    assert(cmd.type == ParsedCommand::SET_ROTATE);
    assert(std::fabs(cmd.x - 0.5) < EPS);
    std::puts("  setrotate OK");
}

static void test_setdive() {
    auto cmd = CommandParser::parse("setdive:0.1,0.2");
    assert(cmd.type == ParsedCommand::SET_DIVE);
    assert(std::fabs(cmd.x - 0.1) < EPS);
    assert(std::fabs(cmd.y - 0.2) < EPS);
    std::puts("  setdive OK");
}

static void test_setzu() {
    auto cmd = CommandParser::parse("setzu:50");
    assert(cmd.type == ParsedCommand::SET_ZU);
    assert(std::fabs(cmd.x - 50.0) < EPS);
    std::puts("  setzu OK");
}

static void test_setclear() {
    auto cmd = CommandParser::parse("setclear");
    assert(cmd.type == ParsedCommand::SET_CLEAR);
    std::puts("  setclear OK");
}

static void test_modes() {
    auto cmd = CommandParser::parse("standard");
    assert(cmd.type == ParsedCommand::MODE);
    assert(cmd.mode == RobotMode::STANDARD);

    cmd = CommandParser::parse("race");
    assert(cmd.mode == RobotMode::RACE);

    cmd = CommandParser::parse("offroad");
    assert(cmd.mode == RobotMode::OFFROAD);

    cmd = CommandParser::parse("quad");
    assert(cmd.mode == RobotMode::QUADRUPED);

    cmd = CommandParser::parse("block");
    assert(cmd.mode == RobotMode::BLOCK);

    std::puts("  modes OK");
}

static void test_actions() {
    const char* actions[] = {
        "torque", "calibpos", "calibrate", "sit", "home",
        "bounce", "jump", "beep", "level", "autosit",
        "crab", "keep", "reboot"
    };

    for (const char* a : actions) {
        auto cmd = CommandParser::parse(a);
        assert(cmd.type == ParsedCommand::ACTION);
        assert(cmd.action == a);
    }

    std::puts("  actions OK");
}

static void test_delta() {
    auto cmd = CommandParser::parse("delta=10.5,-3.2");
    assert(cmd.type == ParsedCommand::DELTA);
    assert(std::fabs(cmd.x - 10.5) < EPS);
    assert(std::fabs(cmd.y - (-3.2)) < EPS);
    std::puts("  delta OK");
}

static void test_unknown() {
    auto cmd = CommandParser::parse("foobar");
    assert(cmd.type == ParsedCommand::UNKNOWN);

    cmd = CommandParser::parse("");
    assert(cmd.type == ParsedCommand::UNKNOWN);

    std::puts("  unknown OK");
}

static void test_beat() {
    auto cmd = CommandParser::parse("beat");
    assert(cmd.type == ParsedCommand::BEAT);
    std::puts("  beat OK");
}

static void test_is_pilot_input() {
    // Famille mouvement/pose → l'émetteur devient pilote
    assert(CommandParser::is_pilot_input(ParsedCommand::WALK));
    assert(CommandParser::is_pilot_input(ParsedCommand::SET_XY));
    assert(CommandParser::is_pilot_input(ParsedCommand::SET_VW));
    assert(CommandParser::is_pilot_input(ParsedCommand::SET_XYVW));
    assert(CommandParser::is_pilot_input(ParsedCommand::SET_ROTATE));
    assert(CommandParser::is_pilot_input(ParsedCommand::SET_DIVE));
    assert(CommandParser::is_pilot_input(ParsedCommand::SET_ZU));
    assert(CommandParser::is_pilot_input(ParsedCommand::DELTA));
    // Clears, actions, modes, battements : non
    assert(!CommandParser::is_pilot_input(ParsedCommand::WALK_CLEAR));
    assert(!CommandParser::is_pilot_input(ParsedCommand::SET_CLEAR));
    assert(!CommandParser::is_pilot_input(ParsedCommand::POS_CLEAR));
    assert(!CommandParser::is_pilot_input(ParsedCommand::MODE));
    assert(!CommandParser::is_pilot_input(ParsedCommand::ACTION));
    assert(!CommandParser::is_pilot_input(ParsedCommand::RAW_PWM));
    assert(!CommandParser::is_pilot_input(ParsedCommand::BEAT));
    assert(!CommandParser::is_pilot_input(ParsedCommand::UNKNOWN));
    std::puts("  is_pilot_input OK");
}

static void test_dispatch_walk() {
    WalkEngine walk;
    ModeManager modes;

    auto cmd = CommandParser::parse("walk1:0.8,0.3");
    CommandParser::dispatch(cmd, walk, modes);

    WalkState state = walk.get_state();
    assert(state.gait == GaitType::TRIPOD);
    // L'input doit être défini (on ne peut pas vérifier directement,
    // mais après un tick ça doit marcher)
    walk.tick(0.01);
    state = walk.get_state();
    assert(state.walking);

    std::puts("  dispatch walk OK");
}

static void test_dispatch_mode() {
    WalkEngine walk;
    ModeManager modes;

    auto cmd = CommandParser::parse("race");
    CommandParser::dispatch(cmd, walk, modes);

    assert(modes.current_mode() == RobotMode::RACE);

    std::puts("  dispatch mode OK");
}

static void test_dispatch_action() {
    WalkEngine walk;
    ModeManager modes;
    std::string last_action;

    auto cmd = CommandParser::parse("home");
    CommandParser::dispatch(cmd, walk, modes, [&](const std::string& a) {
        last_action = a;
    });

    assert(last_action == "home");
    assert(!walk.get_state().walking);

    std::puts("  dispatch action OK");
}

static void test_dispatch_body() {
    WalkEngine walk;
    ModeManager modes;

    CommandParser::dispatch(CommandParser::parse("setzu:25"), walk, modes);
    assert(std::fabs(walk.get_state().body.z - 25.0) < EPS);

    CommandParser::dispatch(CommandParser::parse("setclear"), walk, modes);
    assert(std::fabs(walk.get_state().body.z) < EPS);

    std::puts("  dispatch body OK");
}

int main() {
    std::puts("=== Test CommandParser ===");
    test_walk_commands();
    test_walkclear();
    test_setxy();
    test_setvw();
    test_setxyvw();
    test_setrotate();
    test_setdive();
    test_setzu();
    test_setclear();
    test_modes();
    test_actions();
    test_delta();
    test_unknown();
    test_beat();
    test_is_pilot_input();
    test_dispatch_walk();
    test_dispatch_mode();
    test_dispatch_action();
    test_dispatch_body();
    std::puts("=== Tous les tests CommandParser passent ===");
    return 0;
}
