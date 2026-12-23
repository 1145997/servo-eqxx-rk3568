#include "mode_manager.h"

ModeManager::ModeManager() : current_(RobotMode::STANDARD) {
    init_modes();
}

void ModeManager::init_modes() {
    // Valeurs conformes au config-2040.txt de l'app Java.
    // Format brut du fichier : MODE  radius  corner  elong  body_lift  step_lift  sensor*  speed  anim
    // Le 10e champ (anim_mode) ne vient PAS du config Java — c'est l'index du
    // pattern de body oscillation (0-7, cf. body_oscillation.h), inféré (PLAN §2.9) :
    //   STANDARD/CUSTOM = 1 (pitch+lateral), OFFROAD = 4 (lateral sway),
    //   RACE = 0 (+ anim_factor=0 → aucune oscillation), QUAD/BLOCK = 0 (neutre).
    // Le 9e champ (anim_factor) = FORCE de l'oscillation. Décision 2026-06-22 :
    // STANDARD/CUSTOM remis à 0.0 (oscillation OFF) — l'utilisateur (qui a connu
    // l'app Java d'origine) confirme que le standard marchait plus propre SANS
    // balancement, et aucune preuve dans le bytecode que le standard l'activait
    // (mapping mode→oscillation jamais retrouvé en écriture). L'oscillation est
    // purement cosmétique et gêne légèrement la foulée → on ne la force pas.
    // L'infra (BodyOscillation + câblage) reste dispo : remettre anim_factor > 0
    // (et tuner OSC_AMPLITUDE_GAIN dans walk_engine.h) pour la réactiver par mode.
    modes_[static_cast<int>(RobotMode::STANDARD)] = {
        "standard", 220, 55.0, 1.15,  40, 40,  10, 1.0, 0.0, 1, GaitType::TRIPOD
    };
    modes_[static_cast<int>(RobotMode::RACE)] = {
        "race",     210, 55.0, 1.20,  35, 30,   0, 2.0, 0.0, 0, GaitType::TRIPOD
    };
    modes_[static_cast<int>(RobotMode::OFFROAD)] = {
        "offroad",  230, 55.0, 1.15,  60, 99, 120, 0.6, 1.0, 4, GaitType::WAVE
    };
    modes_[static_cast<int>(RobotMode::CUSTOM)] = {
        "custom",   220, 55.0, 1.15,  40, 40,  10, 1.0, 0.0, 1, GaitType::TRIPOD
    };
    modes_[static_cast<int>(RobotMode::QUADRUPED)] = {
        "quadruped",220, 60.0, 1.00,  45, 35,   0, 0.8, 1.0, 0, GaitType::QUADRUPED
    };
    modes_[static_cast<int>(RobotMode::BLOCK)] = {
        "block",    185, 30.0, 1.07, -40, 80,   0, 1.0, 1.0, 0, GaitType::TRIPOD
    };
}

void ModeManager::set_mode(RobotMode mode) {
    current_ = mode;
}

void ModeManager::apply_to(WalkEngine& engine) const {
    const ModeParams& p = current_params();
    engine.set_mode_params(p.step_lift, p.speed_factor, WalkEngine::STEP_TIME_MS);
    engine.set_gait(p.default_gait);
}

RobotMode ModeManager::mode_from_command(const std::string& cmd) {
    if (cmd == "standard") return RobotMode::STANDARD;
    if (cmd == "race")     return RobotMode::RACE;
    if (cmd == "offroad")  return RobotMode::OFFROAD;
    if (cmd == "custom")   return RobotMode::CUSTOM;
    if (cmd == "quad")     return RobotMode::QUADRUPED;
    if (cmd == "block")    return RobotMode::BLOCK;
    return RobotMode::STANDARD;
}

std::string ModeManager::mode_name(RobotMode mode) {
    switch (mode) {
        case RobotMode::STANDARD:  return "standard";
        case RobotMode::RACE:      return "race";
        case RobotMode::OFFROAD:   return "offroad";
        case RobotMode::CUSTOM:    return "custom";
        case RobotMode::QUADRUPED: return "quad";
        case RobotMode::BLOCK:     return "block";
        default:                   return "unknown";
    }
}
