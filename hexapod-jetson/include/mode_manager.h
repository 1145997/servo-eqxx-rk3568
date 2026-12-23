#pragma once

#include "walk_engine.h"
#include "gait_engine.h"
#include <string>
#include <array>

// Enum aligné avec jadx/z0/g.java:7 (z0.g.f7084h)
// L'ordre est significatif : l'index numérique correspond à celui utilisé par l'app Java
// (h.f7104n[0]=STANDARD, [1]=RACE, [2]=OFFROAD, [3]=CUSTOM, [4]=QUADRUPED, [5]=BLOCK)
enum class RobotMode {
    STANDARD  = 0,
    RACE      = 1,
    OFFROAD   = 2,
    CUSTOM    = 3,
    QUADRUPED = 4,
    BLOCK     = 5,
    COUNT     = 6,
};

// Paramètres d'un mode (port de jadx/z0/g.java + parsing a2/n.java:207-215)
// Le sensor_corr du fichier config-2040.txt est LU PUIS JETÉ dans l'app Java :
//   `scanner.nextDouble();` sans assignation. On le garde ici pour traçabilité
//   mais il n'est pas utilisé par le walk engine.
struct ModeParams {
    std::string name;
    double radius;        // mm — z0.g.f7085a
    double corner_angle;  // degrés — z0.g.f7086b (pattes de coin)
    double elongation;    // facteur — z0.g.f7087c (étirement pattes de coin)
    double body_lift;     // mm (tz du corps) — z0.g.f7088d
    double step_lift;     // mm (hauteur de levée swing) — z0.g.f7089e → j.f7129h
    double sensor_corr;   // PARSÉ MAIS INUTILISÉ (voir a2/n.java:213)
    double speed_factor;  // multiplicateur — z0.g.f7090f → j.f7130i
    double anim_factor;   // multiplicateur — z0.g.f7091g → j.f7131j
    // Index du pattern de body oscillation (0-7) appliqué pendant la marche.
    // cf. BodyOscillation::compute (include/body_oscillation.h). N'existe pas en
    // tant que tel dans le config Java (le mapping mode→anim_mode n'a pas été
    // retrouvé en écriture dans le bytecode — cf. PLAN_MODES_GAITS §2.9) :
    // inféré depuis les amplitudes observées, à itérer empiriquement sur robot.
    int anim_mode;
    GaitType default_gait;
};

class ModeManager {
public:
    ModeManager();

    // Changer de mode
    void set_mode(RobotMode mode);
    RobotMode current_mode() const { return current_; }
    const ModeParams& current_params() const { return modes_[static_cast<int>(current_)]; }

    // Appliquer les paramètres du mode au WalkEngine.
    // Ancienne API (changement instantané des constantes). Conservée pour
    // compatibilité ; pour une transition lissée façon Java, utiliser
    // WalkEngine::apply_mode_smooth() directement.
    void apply_to(WalkEngine& engine) const;

    // Conversion mode ↔ index (utilisé pour h.f7104n[idx] dans le Java)
    static int mode_index(RobotMode m) { return static_cast<int>(m); }
    static RobotMode mode_from_index(int i) {
        return (i >= 0 && i < static_cast<int>(RobotMode::COUNT))
               ? static_cast<RobotMode>(i)
               : RobotMode::STANDARD;
    }

    // Paramètres d'un mode spécifique
    const ModeParams& params(RobotMode mode) const { return modes_[static_cast<int>(mode)]; }

    // Conversion commande réseau <-> mode
    static RobotMode mode_from_command(const std::string& cmd);
    static std::string mode_name(RobotMode mode);

private:
    RobotMode current_;
    std::array<ModeParams, static_cast<int>(RobotMode::COUNT)> modes_;

    void init_modes();
};
