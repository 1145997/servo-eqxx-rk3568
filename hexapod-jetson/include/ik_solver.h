#pragma once

#include "vec3d.h"
#include <array>
#include <string>

// Résultat IK pour une patte (3 angles en degrés)
struct LegAngles {
    double coxa;
    double femur;
    double tibia;
    bool valid; // false si hors d'atteinte

    std::string to_string() const;
};

// Conversion angles -> impulsions servo µs
struct LegPulses {
    int coxa_us;
    int femur_us;
    int tibia_us;
};

// Configuration d'une patte
struct LegConfig {
    int id;              // 0-5 : L1, L2, L3, R1, R2, R3  (Java order)
    std::string name;    // "L1", "R2", etc.
    Vec3D hip_position;  // Position de la hanche dans le repère corps (X=droite, Y=avant, Z=haut)
    double coxa_angle;   // Angle de base coxa (degrés)
    bool right_side;     // true pour R1/R2/R3 (leg > 2)
    int servo_coxa;      // Index GPIO servo coxa (0-17)
    int servo_femur;     // Index GPIO servo femur
    int servo_tibia;     // Index GPIO servo tibia
};

class IKSolver {
public:
    // Dimensions segments (mm) depuis config-2040.txt
    static constexpr double COXA_LEN  = 43.0;
    static constexpr double FEMUR_LEN = 80.0;
    static constexpr double TIBIA_LEN = 134.0;

    // Offsets mécaniques (degrés)
    static constexpr double FEMUR_ATTACH = 35.0;
    static constexpr double TIBIA_ATTACH = 68.0;

    // Coxa attach angles par patte {L1,L2,L3,R1,R2,R3}
    // Java original : {-8, 0, +8, -8, 0, +8} (config-2040.txt COXA_ATTACH_ANGLE=-8).
    // Offset mécanique entre l'axe du servo coxa et l'axe de la patte, nécessaire
    // pour que l'IK du stand donne la bonne pose radiale.
    //
    // Pour les poses qui veulent "servo au mid physique" (ex : block curl),
    // commander coxa = COXA_ATTACH[leg] — l'adj devient 0 et PWM = mid.
    static constexpr double COXA_ATTACH[6] = {-8.0, 0.0, 8.0, -8.0, 0.0, 8.0};

    // Calibration servo par patte/joint. Source de vérité runtime :
    // servo_calibration.json (écrit par le panel Config GUI), chargé au boot par
    // load_calibration(). Plus de constexpr : table peuplée à l'exécution pour
    // éditer la calib sans recompiler. Les valeurs par défaut (fallback si le
    // JSON est absent/corrompu, = valeurs ODS Servo_Calibration.ods) sont
    // définies out-of-line dans ik_solver.cpp.
    // [leg][joint][0]=cal_a (PWM à -45° mécanique, "Min" colonne ODS)
    // [leg][joint][1]=cal_b (PWM à +45° mécanique, "Max" colonne ODS)
    // Mapping GPIO (verifie physiquement, hardcodé dans init_legs, PAS lu du JSON) :
    //   L1=GPIO(15,16,17) L2=GPIO(9,10,11) L3=GPIO(3,4,5)
    //   R1=GPIO(12,13,14) R2=GPIO(6,7,8)   R3=GPIO(0,1,2)
    // Dans chaque groupe : GPIO bas=coxa, milieu=femur, haut=tibia.
    static int SERVO_CALIB[6][3][2];

    // Charge cal_a/cal_b depuis un JSON au format servo_calibration.json et les
    // écrit dans SERVO_CALIB. Merge sur les défauts (sémantique identique à
    // gui/servo_calibration.py) : une entrée absente ou illisible garde sa
    // valeur par défaut compilée. Renvoie true si le fichier a été lu, false
    // s'il est absent/illisible (les défauts restent en place). À appeler une
    // seule fois au boot, AVANT de construire le WalkEngine (dont le
    // constructeur lit la table via compute_stand_pulses → solve_all).
    static bool load_calibration(const std::string& path = "servo_calibration.json");

    // Leg ordering interleaved (Java: LEG_ORDER = {0,3,1,4,2,5})
    static constexpr int LEG_ORDER[6] = {0, 3, 1, 4, 2, 5};

    // Body geometry
    static constexpr double L1_TO_R1  = 126.0;
    static constexpr double L1_TO_L3  = 167.0;
    static constexpr double L2_TO_R2  = 163.0;
    static constexpr double LEG_CONN_Z = -10.0;
    static constexpr double LEG_SITTING_Z = -40.0;

    IKSolver();

    // Calcul IK pour une patte donnée
    // foot : position du pied dans le repère monde
    // hip  : est soustrait automatiquement
    LegAngles solve(int leg_id, const Vec3D& foot_world) const;

    // Conversion angle→PWM conforme au firmware Java (RobotState.angleToPwm)
    // clamp_margin : autorise un dépassement de la calib ODS de ±N unités PWM.
    //   0 = clamp strict aux cal_a/cal_b de l'ODS (défaut).
    //   250 = peut aller jusqu'à 250 PWM au-delà de chaque borne, utile pour des
    //   poses statiques (block curl) où on veut que le servo aille plus loin que
    //   les limites "sécurité walk" mais toujours dans la plage physique safe.
    // Hard clamp absolu : [500, 2500] pour éviter tout dommage mécanique.
    static int angle_to_pwm(int leg, int joint, double angle_deg, int clamp_margin = 0);

    // Conversion PWM→angle (inverse)
    static double pwm_to_angle(int pwm_us, int leg, int joint);

    // Conversion des 3 angles d'une patte en impulsions servo
    LegPulses angles_to_pulses(int leg_id, const LegAngles& angles) const;

    // Calcul IK pour les 6 pattes, retourne 18 impulsions servo
    std::array<int, 18> solve_all(const std::array<Vec3D, 6>& foot_world) const;

    // Position de repos (home) pour une patte
    Vec3D home_position(int leg_id) const;

    // Toutes les positions home
    std::array<Vec3D, 6> all_home_positions() const;

    // Placement radial des pattes — port de jadx/e2/w8.java:103-196 (w8.e)
    // Paramètres modes : (radius, foot_z, corner_angle en degrés, elongation)
    // Retourne les 6 positions des pieds dans le repère corps.
    //   unit[L1]=(-cos,+sin,0) unit[L2]=(-1,0,0) unit[L3]=(-cos,-sin,0)
    //   unit[R1]=(+cos,+sin,0) unit[R2]=(+1,0,0) unit[R3]=(+cos,-sin,0)
    //   foot = unit * radius * (elong si corner)
    //   foot.z = foot_z
    static std::array<Vec3D, 6> compute_radial_feet(
        double radius, double foot_z, double corner_deg, double elong);

    // Forward kinematics — port de jadx/z0/j.java:44-80 (j.a)
    // Prend les 3 angles (coxa, femur, tibia) en degrés pour chaque patte,
    // retourne les 6 positions des pieds dans le repère corps.
    //
    // Séquence (par patte, dans un repère local au pivot coxa) :
    //   1. v = (-TIBIA, 0, 0)
    //   2. rotate Z by tibia    (m.g applique un Euler ZYX, 1er arg = yaw autour de Z)
    //   3. v.x += FEMUR
    //   4. rotate Z by femur
    //   5. v.x += COXA
    //   6. Projection : horiz = v.x, (v.x, v.y, v.z) = (hip_x*horiz/hip_r, hip_y*horiz/hip_r, v.y_prev)
    //   7. rotate Z by -coxa_mirrored
    //   8. += hip_position
    std::array<Vec3D, 6> forward_kinematics(const std::array<LegAngles, 6>& angles) const;

    // Accès config patte (mapping GPIO/hip/right_side)
    const LegConfig& leg(int id) const { return legs_[id]; }

private:
    std::array<LegConfig, 6> legs_;

    void init_legs();
};
