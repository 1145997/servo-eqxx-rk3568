#include "command_parser.h"
#include <cstdlib>
#include <cstring>

// Helper : extraire les valeurs après ':'
static bool parse_values(const std::string& str, double* out, int count) {
    size_t colon = str.find(':');
    if (colon == std::string::npos) return false;

    std::string vals = str.substr(colon + 1);
    int parsed = 0;
    size_t pos = 0;

    while (parsed < count && pos < vals.size()) {
        char* end;
        out[parsed] = std::strtod(vals.c_str() + pos, &end);
        if (end == vals.c_str() + pos) break;
        parsed++;
        pos = end - vals.c_str();
        if (pos < vals.size() && vals[pos] == ',') pos++;
    }

    return parsed == count;
}

// Helper : extraire le préfixe de commande (avant ':')
static std::string command_prefix(const std::string& cmd) {
    size_t colon = cmd.find(':');
    if (colon == std::string::npos) return cmd;
    return cmd.substr(0, colon);
}

ParsedCommand CommandParser::parse(const std::string& command) {
    ParsedCommand result{};
    result.type = ParsedCommand::UNKNOWN;
    result.x = result.y = result.v = result.w = 0.0;

    if (command.empty()) return result;

    std::string prefix = command_prefix(command);

    // --- Commandes de marche ---
    if (prefix == "walk1" || prefix == "walk2" || prefix == "walk3" ||
        prefix == "walk15" || prefix == "walk25" || prefix == "walkwave") {
        double vals[2];
        if (parse_values(command, vals, 2)) {
            result.type = ParsedCommand::WALK;
            result.gait = GaitEngine::gait_from_command(prefix);
            result.x = vals[0];
            result.y = vals[1];
        }
        return result;
    }

    // --- walkclear ---
    if (command == "walkclear") {
        result.type = ParsedCommand::WALK_CLEAR;
        return result;
    }

    // --- Commandes corps ---
    if (prefix == "setxy") {
        double vals[2];
        if (parse_values(command, vals, 2)) {
            result.type = ParsedCommand::SET_XY;
            result.x = vals[0];
            result.y = vals[1];
        }
        return result;
    }

    if (prefix == "setvw") {
        double vals[2];
        if (parse_values(command, vals, 2)) {
            result.type = ParsedCommand::SET_VW;
            result.v = vals[0];
            result.w = vals[1];
        }
        return result;
    }

    if (prefix == "setxyvw") {
        double vals[4];
        if (parse_values(command, vals, 4)) {
            result.type = ParsedCommand::SET_XYVW;
            result.x = vals[0];
            result.y = vals[1];
            result.v = vals[2];
            result.w = vals[3];
        }
        return result;
    }

    if (prefix == "setrotate") {
        double vals[1];
        if (parse_values(command, vals, 1)) {
            result.type = ParsedCommand::SET_ROTATE;
            result.x = vals[0];
        }
        return result;
    }

    if (prefix == "setdive") {
        double vals[2];
        if (parse_values(command, vals, 2)) {
            result.type = ParsedCommand::SET_DIVE;
            result.x = vals[0]; // pitch
            result.y = vals[1]; // roll
        }
        return result;
    }

    if (prefix == "setzu") {
        double vals[1];
        if (parse_values(command, vals, 1)) {
            result.type = ParsedCommand::SET_ZU;
            result.x = vals[0];
        }
        return result;
    }

    if (command == "setclear") {
        result.type = ParsedCommand::SET_CLEAR;
        return result;
    }

    if (command == "posclear") {
        result.type = ParsedCommand::POS_CLEAR;
        return result;
    }

    // --- Battement pilote (failsafe — PLAN_DEPORT_VIDEO étape 1) ---
    if (command == "beat") {
        result.type = ParsedCommand::BEAT;
        return result;
    }

    // --- Modes ---
    if (command == "standard" || command == "race" || command == "offroad" ||
        command == "custom" || command == "quad" || command == "block") {
        result.type = ParsedCommand::MODE;
        result.mode = ModeManager::mode_from_command(command);
        return result;
    }

    // --- Actions ---
    if (command == "torque" || command == "stand" ||
        command == "calibpos" || command == "calibrate" ||
        command == "sit" || command == "home" || command == "bounce" ||
        command == "jump" || command == "beep" || command == "level" ||
        command == "autosit" || command == "crab" || command == "keep" ||
        command == "reboot") {
        result.type = ParsedCommand::ACTION;
        result.action = command;
        return result;
    }

    // --- Delta (face tracking) ---
    if (command.size() >= 6 && command.substr(0, 6) == "delta=") {
        result.type = ParsedCommand::DELTA;
        // Format: delta=X,Y ou delta=X,Y,Z
        double vals[2];
        size_t eq = command.find('=');
        if (eq != std::string::npos) {
            std::string fake = "d:" + command.substr(eq + 1);
            if (parse_values(fake, vals, 2)) {
                result.x = vals[0];
                result.y = vals[1];
            }
        }
        return result;
    }

    // --- Raw PWM (servo test) ---
    if (command.size() > 8 && command.substr(0, 8) == "raw_pwm:") {
        result.type = ParsedCommand::RAW_PWM;
        std::string vals_str = command.substr(8);
        int parsed = 0;
        size_t pos = 0;
        while (parsed < 18 && pos < vals_str.size()) {
            char* end;
            result.pwm[parsed] = static_cast<int>(std::strtol(vals_str.c_str() + pos, &end, 10));
            if (end == vals_str.c_str() + pos) break;
            parsed++;
            pos = end - vals_str.c_str();
            if (pos < vals_str.size() && vals_str[pos] == ',') pos++;
        }
        if (parsed != 18) result.type = ParsedCommand::UNKNOWN;
        return result;
    }

    return result;
}

bool CommandParser::is_pilot_input(ParsedCommand::Type type) {
    switch (type) {
        case ParsedCommand::WALK:
        case ParsedCommand::SET_XY:
        case ParsedCommand::SET_VW:
        case ParsedCommand::SET_XYVW:
        case ParsedCommand::SET_ROTATE:
        case ParsedCommand::SET_DIVE:
        case ParsedCommand::SET_ZU:
        case ParsedCommand::DELTA:
            return true;
        default:
            return false;
    }
}

void CommandParser::dispatch(const ParsedCommand& cmd,
                             WalkEngine& walk,
                             ModeManager& modes,
                             ActionCallback on_action) {
    switch (cmd.type) {
        case ParsedCommand::WALK:
            walk.set_gait(cmd.gait);
            walk.set_walk_input(cmd.x, cmd.y);
            break;

        case ParsedCommand::WALK_CLEAR:
            walk.clear_walk();
            break;

        case ParsedCommand::SET_XY:
            walk.set_body_xy(cmd.x, cmd.y);
            break;

        case ParsedCommand::SET_VW:
            walk.set_body_dive(cmd.v, cmd.w);
            break;

        case ParsedCommand::SET_XYVW:
            walk.set_body_xy(cmd.x, cmd.y);
            walk.set_body_dive(cmd.v, cmd.w);
            break;

        case ParsedCommand::SET_ROTATE:
            walk.set_body_rotate(cmd.x);
            break;

        case ParsedCommand::SET_DIVE:
            walk.set_body_dive(cmd.x, cmd.y);
            break;

        case ParsedCommand::SET_ZU:
            walk.set_body_z(cmd.x);
            break;

        case ParsedCommand::SET_CLEAR:
            walk.clear_body();
            break;

        case ParsedCommand::MODE: {
            // Port de la logique de z0/o.java:i() et z0/o.java:c() :
            //   - si on est en block : sortir du block d'abord (sauf si la
            //     cible EST block, auquel cas c() sera ré-appelé)
            //   - si current == QUAD et target != QUAD : drop L2/R2 puis
            //     apply_mode_smooth (apply_mode_quad_exit)
            //   - si current != QUAD et target == QUAD : raise L2/R2 puis
            //     apply_mode params (apply_mode_quad_entry)
            //   - sinon : apply_mode_smooth standard
            //
            // Cas particulier "block" : on appelle enter_block() avec les
            // params du mode block puis on met à jour les constantes via
            // apply_mode_smooth pour avoir les bons home_positions/speed/lift.
            const ModeParams& target = modes.params(cmd.mode);
            const RobotMode current = modes.current_mode();

            if (cmd.mode == RobotMode::BLOCK) {
                if (!walk.is_in_block()) {
                    walk.enter_block(target.radius, target.corner_angle,
                                     target.elongation, target.body_lift,
                                     target.speed_factor);
                }
            } else {
                // Si on est en block, sortir d'abord vers le nouveau mode.
                // exit_block queue déjà la transition vers la géométrie block;
                // apply_mode_smooth (append, preempt=false) enchaîne ensuite
                // pour mettre à jour home + constantes.
                if (walk.is_in_block()) {
                    walk.exit_block(target.radius, target.corner_angle,
                                    target.elongation, target.body_lift,
                                    target.speed_factor);
                    walk.apply_mode_smooth(
                        target.radius, target.corner_angle, target.elongation,
                        target.body_lift, target.step_lift,
                        target.speed_factor, target.anim_factor,
                        target.anim_mode, target.default_gait, /*preempt=*/false);
                } else if (cmd.mode == RobotMode::QUADRUPED && current != RobotMode::QUADRUPED) {
                    walk.apply_mode_quad_entry(
                        target.radius, target.corner_angle, target.elongation,
                        target.body_lift, target.step_lift,
                        target.speed_factor, target.anim_factor,
                        target.anim_mode, target.default_gait);
                } else if (cmd.mode != RobotMode::QUADRUPED && current == RobotMode::QUADRUPED) {
                    walk.apply_mode_quad_exit(
                        target.radius, target.corner_angle, target.elongation,
                        target.body_lift, target.step_lift,
                        target.speed_factor, target.anim_factor,
                        target.anim_mode, target.default_gait);
                } else {
                    walk.apply_mode_smooth(
                        target.radius, target.corner_angle, target.elongation,
                        target.body_lift, target.step_lift,
                        target.speed_factor, target.anim_factor,
                        target.anim_mode, target.default_gait);
                }
            }
            modes.set_mode(cmd.mode);
            break;
        }

        case ParsedCommand::ACTION:
            if (cmd.action == "home" || cmd.action == "stand") {
                walk.go_home();
            } else if (cmd.action == "sit") {
                walk.sit();
            } else if (cmd.action == "torque") {
                walk.toggle_torque();
            } else if (cmd.action == "bounce") {
                walk.bounce();
            } else if (cmd.action == "jump") {
                walk.jump();
            } else if (cmd.action == "crab") {
                walk.toggle_crab();
            } else if (cmd.action == "keep") {
                walk.toggle_keep();
            }
            if (on_action) {
                on_action(cmd.action);
            }
            break;

        case ParsedCommand::DELTA:
            // Face tracking : ajuster le corps
            walk.set_body_xy(cmd.x, cmd.y);
            break;

        case ParsedCommand::RAW_PWM:
            // Envoi direct des 18 PWM (depuis le test servos)
            // Géré dans main.cpp via on_action callback
            if (on_action) {
                on_action("raw_pwm");
            }
            break;

        case ParsedCommand::POS_CLEAR:
            walk.stop_sending();
            break;

        default:
            break;
    }
}
