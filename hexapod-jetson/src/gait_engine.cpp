#include "gait_engine.h"
#include <cmath>
#include <algorithm>

// --- LegPhase ---

bool LegPhase::is_disabled() const {
    return start < 0.0 && end < 0.0;
}

static double wrap01(double p) {
    while (p < 0.0)  p += 1.0;
    while (p >= 1.0) p -= 1.0;
    return p;
}

bool LegPhase::is_swing(double cycle_pos) const {
    return swing_progress(cycle_pos) >= 0.0;
}

double LegPhase::swing_progress(double cycle_pos, double margin) const {
    // Conforme à GaitPhases.swingProgress() Java
    if (is_disabled()) return -1.0;

    double s = wrap01(start + margin);
    double e = wrap01(end - margin);

    if (s < e) {
        if (cycle_pos >= s && cycle_pos <= e)
            return (cycle_pos - s) / (e - s);
    } else {
        // Wrap-around
        if (cycle_pos >= s || cycle_pos <= e) {
            if (cycle_pos < s)
                return (cycle_pos + 1.0 - s) / ((1.0 - s) + e);
            else
                return (cycle_pos - s) / ((1.0 - s) + e);
        }
    }
    return -1.0;
}

// --- GaitEngine ---

GaitEngine::GaitEngine() : current_(GaitType::TRIPOD), cycle_pos_(0.0) {
    load_phases(GaitType::TRIPOD);
}

void GaitEngine::set_gait(GaitType type) {
    if (type == current_) return;
    current_ = type;
    load_phases(type);
    cycle_pos_ = 0.0;
}

void GaitEngine::update(double dt_s, double vel_mag) {
    // Formule Java : periodScale = lerp(2.0, 0.5, clamp(velMag, 0, 1))
    //                phaseStep = dtMs / (periodScale / duty * 1000)
    double duty = swing_fraction();
    double ps = period_scale(vel_mag);
    double dt_ms = dt_s * 1000.0;
    double phase_step = (dt_ms / (ps / duty)) / 1000.0;

    cycle_pos_ += phase_step;
    if (cycle_pos_ >= 1.0) cycle_pos_ -= 1.0;
    if (cycle_pos_ < 0.0) cycle_pos_ += 1.0;
}

double GaitEngine::period_scale(double vel_mag) {
    // Étape 1.7 — DÉVIATION volontaire de la formule Java :
    //
    //   Java : period_scale = lerp(2.0, 0.5, velMag) → cycle 4s à vel=0,
    //          cycle 1s à vel=1 (pour tripod duty=0.5).
    //   Nous : period_scale = 0.5 fixe → cycle 1s constant pour tripod.
    //
    // Raison UX : le user a essayé le modèle Java period_scale variable
    // (revert temporaire 2026-04-26) et trouvait ça moins réactif. Retour
    // à period fixe — accélération linéaire en filtered, plus directe.
    //
    // Le param vel_mag est conservé pour API stable.
    (void)vel_mag;
    return 0.5;
}

double GaitEngine::swing_fraction() const {
    return swing_fraction_for(current_);
}

double GaitEngine::swing_fraction_for(GaitType type) {
    // Conforme à GaitPhases.swingFraction() Java
    switch (type) {
        case GaitType::TRIPOD:     return 0.5;
        case GaitType::RIPPLE:     return 1.0 / 3.0;
        case GaitType::WAVE:       return 1.0 / 6.0;
        case GaitType::AMBLE:      return 0.25;
        case GaitType::RIPPLE_EXT: return 5.0 / 12.0;
        case GaitType::SEQUENTIAL: return 1.0 / 6.0;
        case GaitType::QUADRUPED:  return 11.0 / 60.0; // ≈0.1833
        default:                   return 0.5;
    }
}

bool GaitEngine::is_swing(int leg_id) const {
    if (leg_id < 0 || leg_id >= 6) return false;
    return phases_[leg_id].is_swing(cycle_pos_);
}

double GaitEngine::swing_progress(int leg_id) const {
    if (leg_id < 0 || leg_id >= 6) return -1.0;
    return phases_[leg_id].swing_progress(cycle_pos_);
}

bool GaitEngine::is_disabled(int leg_id) const {
    if (leg_id < 0 || leg_id >= 6) return false;
    return phases_[leg_id].is_disabled();
}

const LegPhase& GaitEngine::phase(int leg_id) const {
    static LegPhase dummy = {0, 0};
    if (leg_id < 0 || leg_id >= 6) return dummy;
    return phases_[leg_id];
}

// --- Swing easing (Java: GaitPhases.swingEase) ---

double GaitEngine::swing_ease(double t) {
    return std::sin((t * M_PI) / 2.0);
}

// --- Swing trajectory (Java: GaitPhases.swingTrajectory) ---
// Blend piecewise trapezoidal lift + sinusoidal arc, 50/50

static double mix(double a, double b, double t) {
    return a * (1.0 - t) + b * t;
}

Vec3D GaitEngine::swing_trajectory(const Vec3D& from, const Vec3D& to,
                                    double t, double lift_height) {
    double te = swing_ease(t);

    // Piecewise fraction: portion of te spent lifting/lowering
    double dist = from.distance_to(to);
    double lf = lift_height / (lift_height * 2.0 + dist);
    lf = std::min(lf, 0.5);

    // Piecewise: lift up → traverse at height → lower to landing
    Vec3D piece;
    if (te < lf) {
        double u = te / lf;
        piece = {from.x, from.y, mix(from.z, from.z + lift_height, u)};
    } else if (te < 1.0 - lf) {
        double u = (te - lf) / (1.0 - 2.0 * lf);
        piece = {mix(from.x, to.x, u), mix(from.y, to.y, u), from.z + lift_height};
    } else {
        double u = (te - (1.0 - lf)) / lf;
        piece = {to.x, to.y, mix(to.z + lift_height, to.z, u)};
    }

    // Sinusoidal arc (peaks at t=0.5)
    Vec3D arc = {
        mix(from.x, to.x, te),
        mix(from.y, to.y, te),
        mix(from.z, to.z, te) + std::sin(M_PI * te) * lift_height
    };

    // Blend 50/50
    return {
        mix(piece.x, arc.x, 0.5),
        mix(piece.y, arc.y, 0.5),
        mix(piece.z, arc.z, 0.5)
    };
}

// --- Phase tables (conformes à GaitPhases.java) ---
// Indices : 0=L1, 1=L2, 2=L3, 3=R1, 4=R2, 5=R3

void GaitEngine::load_phases(GaitType type) {
    switch (type) {
        case GaitType::TRIPOD:
            phases_ = {{
                {0.0, 0.5},    // L1
                {0.5, 1.0},    // L2
                {0.0, 0.5},    // L3
                {0.5, 1.0},    // R1
                {0.0, 0.5},    // R2
                {0.5, 1.0},    // R3
            }};
            break;

        case GaitType::RIPPLE:
            phases_ = {{
                {0.0,    0.3333}, // L1
                {0.6667, 1.0},    // L2
                {0.3333, 0.6667}, // L3
                {0.3333, 0.6667}, // R1
                {0.0,    0.3333}, // R2
                {0.6667, 1.0},    // R3
            }};
            break;

        case GaitType::WAVE:
            phases_ = {{
                {0.0,    0.1667}, // L1
                {0.6667, 0.8333}, // L2
                {0.3333, 0.5},    // L3
                {0.5,    0.6667}, // R1
                {0.1667, 0.3333}, // R2
                {0.8333, 1.0},    // R3
            }};
            break;

        case GaitType::AMBLE:
            phases_ = {{
                {0.0,    0.25},   // L1
                {0.6667, 0.9167}, // L2
                {0.3333, 0.5833}, // L3
                {0.5,    0.75},   // R1
                {0.1667, 0.4167}, // R2
                {0.8333, 0.0833}, // R3 (wrap)
            }};
            break;

        case GaitType::RIPPLE_EXT:
            phases_ = {{
                {0.0,    0.3333}, // L1
                {0.5833, 0.9167}, // L2
                {0.1667, 0.5},    // L3
                {0.5,    0.8333}, // R1
                {0.0833, 0.4167}, // R2
                {0.6667, 1.0},    // R3
            }};
            break;

        case GaitType::SEQUENTIAL:
            phases_ = {{
                {0.0,    0.1667}, // L1
                {0.1667, 0.3333}, // L2
                {0.3333, 0.5},    // L3
                {0.5,    0.6667}, // R1
                {0.6667, 0.8333}, // R2
                {0.8333, 1.0},    // R3
            }};
            break;

        case GaitType::QUADRUPED:
            phases_ = {{
                {0.06,  0.25},   // L1
                {-0.1, -0.1},    // L2 (désactivée)
                {0.81,  1.0},    // L3
                {0.31,  0.5},    // R1
                {-0.1, -0.1},    // R2 (désactivée)
                {0.56,  0.75},   // R3
            }};
            break;

        default:
            load_phases(GaitType::TRIPOD);
            break;
    }
}

// --- Noms / commandes ---

std::string GaitEngine::gait_name(GaitType type) {
    switch (type) {
        case GaitType::TRIPOD:     return "walk1";
        case GaitType::RIPPLE:     return "walk2";
        case GaitType::WAVE:       return "walk3";
        case GaitType::AMBLE:      return "walk15";
        case GaitType::RIPPLE_EXT: return "walk25";
        case GaitType::SEQUENTIAL: return "walkwave";
        case GaitType::QUADRUPED:  return "quad";
        default:                   return "unknown";
    }
}

GaitType GaitEngine::gait_from_command(const std::string& cmd) {
    if (cmd == "walk1")    return GaitType::TRIPOD;
    if (cmd == "walk2")    return GaitType::RIPPLE;
    if (cmd == "walk3")    return GaitType::WAVE;
    if (cmd == "walk15")   return GaitType::AMBLE;
    if (cmd == "walk25")   return GaitType::RIPPLE_EXT;
    if (cmd == "walkwave") return GaitType::SEQUENTIAL;
    if (cmd == "quad")     return GaitType::QUADRUPED;
    return GaitType::TRIPOD;
}
