#include "body_oscillation.h"

#include <cmath>

namespace BodyOscillation {

OscOutput compute(int mode, double phase, double scale,
                  const std::array<Vec3D, 6>& foot_targets) {
    OscOutput out;

    // sf = amplitude finale (global speedFactor Java × anim_factor du mode, plié
    // dans `scale` par l'appelant — cf. body_oscillation.h). Si scale == 0
    // (ex : RACE anim_factor=0) toutes les sorties sont nulles.
    const double sf = scale;

    const double angle = 2.0 * M_PI * phase;
    const double cos_a = std::cos(angle);
    const double sin_a = std::sin(angle);

    // Amplitudes/signes portés tels quels de WalkGait.computeBodyOscillation
    // (= jadx p3/a.java::s()). Les rotations sont en DEGRÉS, translations en mm.
    switch (mode) {
        case 1:
            // Pitch forward + lateral : le corps pique vers l'avant à chaque pas.
            out.tx    = (-cos_a * 60.0 + 30.0) * sf;
            out.pitch =   sin_a * 15.0 * sf;
            break;

        case 2:
            // Pure pitch (rock avant/arrière).
            out.tx = -cos_a * 40.0 * sf;
            break;

        case 3:
            // Roll + petit yaw.
            out.ty  = -cos_a * 40.0 * sf;
            out.yaw = -sin_a * 15.0 * sf;
            break;

        case 4:
            // Lateral sway (ressenti pas chassé).
            out.tx = -cos_a * 60.0 * sf;
            out.ty =  sin_a * 50.0 * sf;
            break;

        case 5:
            // Roll + yaw twist.
            out.tx  = -cos_a * 40.0 * sf;
            out.yaw =  sin_a * 15.0 * sf;
            break;

        case 6:
            // Pure lateral sway.
            out.ty = -cos_a * 40.0 * sf;
            out.tx =  sin_a * 50.0 * sf;
            break;

        case 7:
            // Combiné roll + vertical + lateral (démarche la plus vivante).
            out.tx   = -cos_a * 12.0 * sf;
            out.ty   =  sin_a * 12.0 * sf;
            out.roll =  cos_a * 12.0 * sf;
            out.yaw  =  sin_a * 12.0 * sf;
            break;

        case 0:
        default:
            // Mode 0 "dynamique" : le Java dérive l'amplitude du min/max Z des pieds.
            // Cette branche n'a pas été reconstruite depuis le bytecode (omise dans
            // WalkGait.java) → offset nul. Utilisé par RACE (anim_factor=0 de toute
            // façon), QUAD et BLOCK, qui n'ont pas besoin d'oscillation visible.
            (void)foot_targets;
            break;
    }

    return out;
}

} // namespace BodyOscillation
