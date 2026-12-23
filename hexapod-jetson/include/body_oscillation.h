#pragma once

#include "vec3d.h"
#include <array>

// Body oscillation — port de WalkGait.computeBodyOscillation()
// (chica_java/.../WalkGait.java:433-501, reconstruit depuis jadx p3/a.java::s()).
//
// Pendant la marche, le corps oscille sinusoïdalement en fonction de la phase du
// gait pour donner une démarche "vivante" (le robot Java a l'air souple, le nôtre
// était raide). 8 modes (0-7) ; chaque mode applique cos/sin de (2π·phase) à des
// DOF différents (translations XY en mm, rotations roll/pitch/yaw en DEGRÉS).
//
// Fonction PURE (pas d'état) → facile à tester unitairement. Le WalkEngine la
// rappelle à chaque tick de marche et ajoute le résultat (converti) à la pose
// corps avant l'IK. Cf. include/walk_engine.h apply_body_transform.

// Offset de pose corps produit par l'oscillation.
//   tx, ty, tz   : translation corps en mm
//   roll, pitch, yaw : rotation corps en DEGRÉS (à convertir en rad avant l'IK)
struct OscOutput {
    double tx = 0.0;
    double ty = 0.0;
    double tz = 0.0;
    double pitch = 0.0;
    double roll = 0.0;
    double yaw = 0.0;
};

namespace BodyOscillation {

// Calcule l'oscillation corps pour le mode donné.
//   mode  : index 0-7 (anim_mode du mode courant). Hors plage → mode 0 (neutre).
//   phase : position dans le cycle de marche [0, 1).
//   scale : multiplicateur global d'amplitude. Dans le Java c'est
//           `GaitConstants.speedFactor` (j.c, = 1.0 par défaut) ; le multiplicateur
//           par-mode `anim_factor` (j.f7131j) s'applique ensuite. Comme le speedFactor
//           global vaut 1.0, on plie les deux ici : le WalkEngine passe l'anim_factor
//           du mode courant comme `scale`. RACE (anim_factor=0) → oscillation nulle.
//   foot_targets : positions courantes des pieds (repère corps). Réservé au mode 0
//           "dynamique" (amplitude basée sur le spread Z des pieds) — non reconstruit
//           dans le bytecode Java, donc mode 0 renvoie un offset nul pour l'instant.
OscOutput compute(int mode, double phase, double scale,
                  const std::array<Vec3D, 6>& foot_targets);

} // namespace BodyOscillation
