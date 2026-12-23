#pragma once

#include "vec3d.h"
#include <array>
#include <string>

// Phase swing d'une patte : [start, end] dans le cycle normalisé [0.0, 1.0]
struct LegPhase {
    double start;
    double end;

    // La patte est-elle en swing (levée) à cette position du cycle ?
    bool is_swing(double cycle_pos) const;

    // Progression dans la phase swing [0.0, 1.0], -1 si pas en swing
    // margin = 0.03 (Java source)
    double swing_progress(double cycle_pos, double margin = 0.03) const;

    // La patte est-elle désactivée ? (phases négatives = quad mode)
    bool is_disabled() const;
};

// Modes de gait conformes au Java (GaitPhases.java)
// Les numéros correspondent aux modes internes de l'app Android
enum class GaitType {
    TRIPOD     = 5,   // walk1  — 3 pattes au sol, le plus rapide
    RIPPLE     = 6,   // walk2  — 1/3 duty cycle
    WAVE       = 7,   // walk3  — 1/6 duty cycle, 1 patte à la fois
    AMBLE      = 8,   // walk15 — 1/4 duty cycle
    RIPPLE_EXT = 9,   // walk25 — 5/12 duty cycle
    SEQUENTIAL = 10,  // walkwave — chaque patte en séquence
    QUADRUPED  = 20,  // quad   — 4 pattes (L2/R2 désactivées)
};

class GaitEngine {
public:
    static constexpr int NUM_LEGS = 6;
    // Ordre des pattes dans les tables de phases : L1(0), L2(1), L3(2), R1(3), R2(4), R3(5)
    // Leg order interleaved pour les updates : {0,3,1,4,2,5}
    static constexpr int LEG_ORDER[6] = {0, 3, 1, 4, 2, 5};

    GaitEngine();

    // Sélection du gait
    void set_gait(GaitType type);
    GaitType current_gait() const { return current_; }

    // Avancer le cycle avec formule Java : periodScale = lerp(2.0, 0.5, velMag)
    // phaseStep = dtMs / (periodScale / duty * 1000)
    void update(double dt_s, double vel_mag);

    // Position dans le cycle [0.0, 1.0)
    double cycle_position() const { return cycle_pos_; }
    void reset_cycle() { cycle_pos_ = 0.0; }

    // Swing duty fraction pour le gait courant
    double swing_fraction() const;

    // Period scale : lerp(2.0, 0.5, clamp(velMag, 0, 1))
    static double period_scale(double vel_mag);

    // État d'une patte (par leg_id : 0=L1..5=R3)
    bool is_swing(int leg_id) const;
    double swing_progress(int leg_id) const;
    bool is_disabled(int leg_id) const;

    // Phases brutes pour une patte
    const LegPhase& phase(int leg_id) const;

    // Swing easing : sin(t * PI / 2) — front-loaded
    static double swing_ease(double t);

    // Swing trajectory : blend piecewise trapezoidal + sinusoidal arc
    static Vec3D swing_trajectory(const Vec3D& from, const Vec3D& to,
                                   double t, double lift_height);

    // Nom du gait pour affichage/protocole
    static std::string gait_name(GaitType type);
    static GaitType gait_from_command(const std::string& cmd);

private:
    GaitType current_;
    double cycle_pos_; // [0.0, 1.0)
    std::array<LegPhase, 6> phases_; // indexé par leg_id (0=L1..5=R3)

    void load_phases(GaitType type);

    // Swing fraction par gait type
    static double swing_fraction_for(GaitType type);
};
