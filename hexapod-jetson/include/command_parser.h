#pragma once

#include "walk_engine.h"
#include "mode_manager.h"
#include "gait_engine.h"

#include <string>
#include <functional>

// Résultat du parsing d'une commande
struct ParsedCommand {
    enum Type {
        WALK,        // walk1:X,Y  walk2:X,Y  etc.
        SET_XY,      // setxy:X,Y
        SET_VW,      // setvw:V,W
        SET_XYVW,    // setxyvw:X,Y,V,W
        SET_ROTATE,  // setrotate:R
        SET_DIVE,    // setdive:P,R
        SET_ZU,      // setzu:Z
        SET_CLEAR,   // setclear
        WALK_CLEAR,  // walkclear
        MODE,        // standard, race, offroad, custom, quad, block
        ACTION,      // torque, calibpos, calibrate, sit, home, bounce, jump, beep, level, autosit, crab, keep, reboot
        DELTA,       // delta=...
        RAW_PWM,     // raw_pwm:v0,v1,...,v17
        POS_CLEAR,   // posclear (arret envoi positions)
        BEAT,        // beat — battement pilote (failsafe étape 1). Pas dans
                     // dispatch() : traité en amont (main.cpp) car il faut
                     // le client_id, que dispatch ne connaît pas.
        UNKNOWN
    };

    Type type;
    GaitType gait;       // Pour WALK
    RobotMode mode;      // Pour MODE
    std::string action;  // Pour ACTION
    double x, y, v, w;  // Paramètres numériques
    int pwm[18];        // Pour RAW_PWM
};

class CommandParser {
public:
    // Parser une commande texte
    static ParsedCommand parse(const std::string& command);

    // Failsafe étape 1 : true si cette commande fait de son émetteur le
    // "pilote" (famille mouvement/pose — elle latche input_/body_pose_ dans le
    // walk engine). Les clears, actions, modes et battements n'en font pas.
    static bool is_pilot_input(ParsedCommand::Type type);

    // Dispatcher une commande parsée vers les modules
    using ActionCallback = std::function<void(const std::string& action)>;

    static void dispatch(const ParsedCommand& cmd,
                         WalkEngine& walk,
                         ModeManager& modes,
                         ActionCallback on_action = nullptr);
};
