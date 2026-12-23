#include "ik_solver.h"
#include <cmath>
#include <algorithm>
#include <sstream>
#include <iomanip>
#include <fstream>
#include <cstdlib>

// --- LegAngles ---

std::string LegAngles::to_string() const {
    std::ostringstream oss;
    oss << std::fixed << std::setprecision(1);
    if (valid) {
        oss << "coxa=" << coxa << "° femur=" << femur << "° tibia=" << tibia << "°";
    } else {
        oss << "INVALID";
    }
    return oss.str();
}

// --- IKSolver ---

// Définition out-of-line + valeurs par défaut (fallback) de la table de
// calibration. Écrasée au boot par load_calibration() si servo_calibration.json
// existe. Valeurs ODS (Servo_Calibration.ods) : col Min=cal_a (-45° méca),
// col Max=cal_b (+45° méca). [leg][joint] = {L1,L2,L3,R1,R2,R3} × {coxa,femur,tibia}.
int IKSolver::SERVO_CALIB[6][3][2] = {
    {{1940, 1020}, {2000, 1020}, {1980, 1000}},  // L1: coxa/femur/tibia
    {{1940, 1060}, {2050, 1050}, {1970, 1010}},  // L2
    {{1960, 1060}, {2000, 1010}, {1980, 1010}},  // L3
    {{1910,  996}, {1960,  980}, {1970, 1030}},  // R1
    {{1980, 1110}, {1940, 1000}, {1960,  990}},  // R2
    {{1940, 1040}, {1960, 1020}, {1960, 1000}},  // R3
};

// --- Chargement de la calibration depuis servo_calibration.json ---
//
// Parser JSON minimal, scopé au schéma fixe du fichier (objets imbriqués, clés
// string, valeurs numériques). Pas de dépendance externe : le fichier est
// trivial (6 pattes × 3 joints × {gpio, cal_a, cal_b}). Sémantique merge-sur-
// défauts identique à gui/servo_calibration.py — une entrée absente ou corrompue
// garde la valeur par défaut compilée ci-dessus.

namespace {

constexpr const char* LEG_NAMES[6]   = {"L1", "L2", "L3", "R1", "R2", "R3"};
constexpr const char* JOINT_NAMES[3] = {"coxa", "femur", "tibia"};

int name_index(const std::string& s, const char* const* names, int n) {
    for (int i = 0; i < n; ++i)
        if (s == names[i]) return i;
    return -1;
}

// Curseur de lecture JSON. Les ',' et ':' sont traités comme des séparateurs
// neutres (équivalents au whitespace) — suffisant pour du JSON bien formé et
// robuste à l'ordre des clés / au formatage.
struct JsonReader {
    const std::string& s;
    size_t i = 0;
    explicit JsonReader(const std::string& str) : s(str) {}

    char peek() {
        while (i < s.size()) {
            char c = s[i];
            if (c==' '||c=='\t'||c=='\n'||c=='\r'||c==','||c==':') ++i;
            else break;
        }
        return i < s.size() ? s[i] : '\0';
    }
    bool accept(char c) { if (peek() == c) { ++i; return true; } return false; }

    bool read_string(std::string& out) {
        if (peek() != '"') return false;
        ++i; out.clear();
        while (i < s.size() && s[i] != '"') {
            if (s[i] == '\\' && i + 1 < s.size()) { out += s[i+1]; i += 2; }
            else out += s[i++];
        }
        if (i >= s.size()) return false;
        ++i; // guillemet fermant
        return true;
    }

    bool read_int(int& out) {
        peek();
        const char* start = s.c_str() + i;
        char* end = nullptr;
        double v = std::strtod(start, &end);
        if (end == start) return false;
        i += static_cast<size_t>(end - start);
        out = static_cast<int>(std::lround(v));
        return true;
    }

    // Saute la valeur courante (objet/array/string/nombre/littéral).
    void skip_value() {
        char c = peek();
        if (c == '{' || c == '[') {
            char open = c, close = (c == '{') ? '}' : ']';
            int depth = 0; bool in_str = false;
            while (i < s.size()) {
                char ch = s[i++];
                if (in_str) { if (ch=='\\' && i<s.size()) ++i; else if (ch=='"') in_str=false; }
                else if (ch=='"') in_str = true;
                else if (ch==open) ++depth;
                else if (ch==close && --depth==0) return;
            }
        } else if (c == '"') {
            std::string t; read_string(t);
        } else {
            while (i < s.size()) {
                char ch = s[i];
                if (ch==','||ch=='}'||ch==']'||ch==' '||ch=='\t'||ch=='\n'||ch=='\r') break;
                ++i;
            }
        }
    }
};

} // namespace

bool IKSolver::load_calibration(const std::string& path) {
    std::ifstream f(path);
    if (!f) return false;
    std::string text((std::istreambuf_iterator<char>(f)),
                     std::istreambuf_iterator<char>());
    if (text.empty()) return false;

    JsonReader r(text);
    if (!r.accept('{')) return false;  // objet racine

    std::string key;
    while (r.peek() != '}' && r.peek() != '\0') {
        if (!r.read_string(key)) break;             // nom de patte
        int leg = name_index(key, LEG_NAMES, 6);
        if (leg < 0 || !r.accept('{')) { r.skip_value(); continue; }

        std::string jkey;
        while (r.peek() != '}' && r.peek() != '\0') {
            if (!r.read_string(jkey)) break;         // nom de joint
            int joint = name_index(jkey, JOINT_NAMES, 3);
            if (joint < 0 || !r.accept('{')) { r.skip_value(); continue; }

            std::string fkey; int val;
            while (r.peek() != '}' && r.peek() != '\0') {
                if (!r.read_string(fkey)) break;     // cal_a / cal_b / gpio
                if (fkey == "cal_a" && r.read_int(val))      SERVO_CALIB[leg][joint][0] = val;
                else if (fkey == "cal_b" && r.read_int(val)) SERVO_CALIB[leg][joint][1] = val;
                else r.skip_value();                 // gpio (ignoré côté C++) / champ inconnu
            }
            r.accept('}');                           // ferme l'objet joint
        }
        r.accept('}');                               // ferme l'objet patte
    }
    return true;
}

IKSolver::IKSolver() {
    init_legs();
}

void IKSolver::init_legs() {
    // Convention Java (RobotState.java) : X=droite, Y=avant, Z=haut
    // Ordre : L1(0), L2(1), L3(2), R1(3), R2(4), R3(5)
    double hx  = L1_TO_R1 / 2.0;   // 63.0  — demi-largeur coins
    double hxm = L2_TO_R2 / 2.0;   // 81.5  — demi-largeur milieu
    double hy  = L1_TO_L3 / 2.0;   // 83.5  — demi-longueur corps
    double hz  = LEG_CONN_Z;        // -10.0

    // Mapping GPIO vérifié physiquement servo par servo
    //   L1(0) = front-left   L2(1) = mid-left   L3(2) = rear-left
    //   R1(3) = front-right  R2(4) = mid-right   R3(5) = rear-right
    // GPIO mapping corrige : dans chaque groupe de 3, le GPIO le plus bas = coxa,
    // milieu = femur, le plus haut = tibia (verifie physiquement)
    legs_[0] = {0, "L1", {-hx,  +hy, hz}, COXA_ATTACH[0], false, 15, 16, 17};
    legs_[1] = {1, "L2", {-hxm,   0, hz}, COXA_ATTACH[1], false,  9, 10, 11};
    legs_[2] = {2, "L3", {-hx,  -hy, hz}, COXA_ATTACH[2], false,  3,  4,  5};
    legs_[3] = {3, "R1", {+hx,  +hy, hz}, COXA_ATTACH[3], true,  12, 13, 14};
    legs_[4] = {4, "R2", {+hxm,   0, hz}, COXA_ATTACH[4], true,   6,  7,  8};
    legs_[5] = {5, "R3", {+hx,  -hy, hz}, COXA_ATTACH[5], true,   0,  1,  2};
}

LegAngles IKSolver::solve(int leg_id, const Vec3D& foot_world) const {
    // Conforme à GaitConstants.solveIK() (Java j.e())
    LegAngles result = {0.0, 0.0, 0.0, false};

    if (leg_id < 0 || leg_id > 5) return result;

    const LegConfig& leg = legs_[leg_id];

    // Vecteur pied relatif à la hanche
    double fx = foot_world.x - leg.hip_position.x;
    double fy = foot_world.y - leg.hip_position.y;
    double fz = foot_world.z - leg.hip_position.z;

    // --- Coxa : angle dans le plan horizontal ---
    double hip_r  = std::sqrt(leg.hip_position.x * leg.hip_position.x
                            + leg.hip_position.y * leg.hip_position.y);
    double foot_r = std::sqrt(fx * fx + fy * fy);

    if (hip_r < 1e-9 || foot_r < 1e-9) {
        result.coxa = 0.0;
    } else {
        double cos_c = std::clamp(
            (fx * leg.hip_position.x + fy * leg.hip_position.y) / (hip_r * foot_r),
            -1.0, 1.0);
        double coxa_rad = std::acos(cos_c);
        // Signe depuis le produit vectoriel.
        // Convention physique verifiee sur le robot : la direction physique
        // de la patte est (hip_angle - coxa_software) pour les pattes gauches.
        // Donc pour un foot CW du hip (cross < 0), il faut coxa > 0.
        double cross = leg.hip_position.x * fy - leg.hip_position.y * fx;
        if (cross > 0) coxa_rad = -coxa_rad;
        if (leg.right_side) coxa_rad = -coxa_rad; // Miroir côté droit
        result.coxa = coxa_rad * 180.0 / M_PI;
    }

    // --- Femur + Tibia : triangle 2D reach ---
    double horiz = foot_r - COXA_LEN;
    double vert  = fz;
    double reach = std::sqrt(horiz * horiz + vert * vert);

    // Clamper au range atteignable
    reach = std::max(0.01, std::min(reach, FEMUR_LEN + TIBIA_LEN - 0.01));

    double elev = std::atan2(vert, std::max(horiz, 0.01));
    double cos_fem = std::clamp(
        (reach * reach + FEMUR_LEN * FEMUR_LEN - TIBIA_LEN * TIBIA_LEN)
        / (2.0 * FEMUR_LEN * reach),
        -1.0, 1.0);
    result.femur = (elev + std::acos(cos_fem)) * 180.0 / M_PI;

    double cos_tib = std::clamp(
        (FEMUR_LEN * FEMUR_LEN + TIBIA_LEN * TIBIA_LEN - reach * reach)
        / (2.0 * FEMUR_LEN * TIBIA_LEN),
        -1.0, 1.0);
    result.tibia = std::acos(cos_tib) * 180.0 / M_PI;

    // Validation
    if (!std::isfinite(result.coxa) || !std::isfinite(result.femur) || !std::isfinite(result.tibia)) {
        return {0, 0, 0, false};
    }

    result.valid = true;
    return result;
}

// --- angleToPwm conforme à RobotState.java ---

int IKSolver::angle_to_pwm(int leg, int joint, double angle_deg, int clamp_margin) {
    const int* cal = SERVO_CALIB[leg][joint];
    bool right = (leg > 2);
    double adj;
    switch (joint) {
        case 0: adj = -(angle_deg - COXA_ATTACH[leg]); break;
        case 1: adj =   angle_deg - FEMUR_ATTACH;       break;
        default: adj = -angle_deg + TIBIA_ATTACH;        break;
    }
    int mid   = (cal[1] + cal[0]) / 2;
    double scale = (double)(cal[1] - cal[0]) / 90.0;
    int raw   = static_cast<int>(adj * scale);
    if (right) raw = -raw;
    int pwm = raw + mid;
    int lo = std::min(cal[0], cal[1]) - clamp_margin;
    int hi = std::max(cal[0], cal[1]) + clamp_margin;
    // Hard clamp absolu pour sécurité (évite les PWM destructeurs pour les servos)
    lo = std::max(lo, 500);
    hi = std::min(hi, 2500);
    return std::clamp(pwm, lo, hi);
}

double IKSolver::pwm_to_angle(int pwm_us, int leg, int joint) {
    const int* cal = SERVO_CALIB[leg][joint];
    bool right = (leg > 2);
    int mid   = (cal[1] + cal[0]) / 2;
    double scale = (double)(cal[1] - cal[0]) / 90.0;
    double raw  = (double)(pwm_us - mid) / scale;
    if (right) raw = -raw;
    switch (joint) {
        case 0: return (-raw) + COXA_ATTACH[leg];
        case 1: return raw + FEMUR_ATTACH;
        default: return -raw + TIBIA_ATTACH;
    }
}

LegPulses IKSolver::angles_to_pulses(int leg_id, const LegAngles& angles) const {
    return {
        angle_to_pwm(leg_id, 0, angles.coxa),
        angle_to_pwm(leg_id, 1, angles.femur),
        angle_to_pwm(leg_id, 2, angles.tibia)
    };
}

std::array<int, 18> IKSolver::solve_all(const std::array<Vec3D, 6>& foot_world) const {
    std::array<int, 18> pulses{};

    for (int i = 0; i < 6; ++i) {
        LegAngles angles = solve(i, foot_world[i]);
        LegPulses lp;

        if (angles.valid) {
            lp = angles_to_pulses(i, angles);
        } else {
            // Position neutre si IK échoue
            lp = {
                (SERVO_CALIB[i][0][0] + SERVO_CALIB[i][0][1]) / 2,
                (SERVO_CALIB[i][1][0] + SERVO_CALIB[i][1][1]) / 2,
                (SERVO_CALIB[i][2][0] + SERVO_CALIB[i][2][1]) / 2,
            };
        }

        const LegConfig& leg = legs_[i];
        pulses[leg.servo_coxa]  = lp.coxa_us;
        pulses[leg.servo_femur] = lp.femur_us;
        pulses[leg.servo_tibia] = lp.tibia_us;
    }

    return pulses;
}

Vec3D IKSolver::home_position(int leg_id) const {
    // Forward kinematics depuis les angles d'attach (position neutre mécanique)
    // coxa=COXA_ATTACH, femur=FEMUR_ATTACH, tibia=TIBIA_ATTACH
    // → donne la position du pied quand les servos sont au mid calibré
    if (leg_id < 0 || leg_id > 5) return {};

    const LegConfig& leg = legs_[leg_id];
    double hx = leg.hip_position.x;
    double hy = leg.hip_position.y;
    double hz = leg.hip_position.z;

    // Tibia angle → reach (distance femur_pivot → foot)
    double cos_t = std::cos(TIBIA_ATTACH * M_PI / 180.0);
    double reach = std::sqrt(FEMUR_LEN * FEMUR_LEN + TIBIA_LEN * TIBIA_LEN
                           - 2.0 * FEMUR_LEN * TIBIA_LEN * cos_t);

    // Femur angle → elevation
    double cos_f = std::clamp(
        (reach * reach + FEMUR_LEN * FEMUR_LEN - TIBIA_LEN * TIBIA_LEN)
        / (2.0 * FEMUR_LEN * reach), -1.0, 1.0);
    double fem_part = std::acos(cos_f);
    double elev = (FEMUR_ATTACH * M_PI / 180.0) - fem_part;

    double horiz = reach * std::cos(elev);
    double vert  = reach * std::sin(elev);
    double foot_r = horiz + COXA_LEN;

    // Coxa angle → direction XY depuis le hip
    double hip_angle = std::atan2(hy, hx);
    double coxa_rad = COXA_ATTACH[leg_id] * M_PI / 180.0;
    double foot_angle = leg.right_side
        ? (hip_angle - coxa_rad)
        : (hip_angle + coxa_rad);

    return {
        hx + foot_r * std::cos(foot_angle),
        hy + foot_r * std::sin(foot_angle),
        hz + vert
    };
}

std::array<Vec3D, 6> IKSolver::all_home_positions() const {
    std::array<Vec3D, 6> homes;
    for (int i = 0; i < 6; ++i) {
        homes[i] = home_position(i);
    }
    return homes;
}

// --- Placement radial des pattes (port de w8.e) ---

std::array<Vec3D, 6> IKSolver::compute_radial_feet(
    double radius, double foot_z, double corner_deg, double elong) {
    const double rad = corner_deg * M_PI / 180.0;
    const double c = std::cos(rad);
    const double s = std::sin(rad);
    // Unit vectors per leg dans le repère corps (X=droite, Y=avant)
    // Indices : L1=0 L2=1 L3=2 R1=3 R2=4 R3=5
    const Vec3D units[6] = {
        {-c,  s, 0.0},  // L1 (avant gauche)
        {-1.0, 0.0, 0.0},  // L2 (milieu gauche)
        {-c, -s, 0.0},  // L3 (arrière gauche)
        { c,  s, 0.0},  // R1 (avant droite)
        { 1.0, 0.0, 0.0},  // R2 (milieu droite)
        { c, -s, 0.0},  // R3 (arrière droite)
    };
    std::array<Vec3D, 6> feet;
    for (int i = 0; i < 6; ++i) {
        Vec3D f = units[i] * radius;
        // Les pattes de coin (tout sauf L2/R2) sont étirées par elongation
        if (i != 1 && i != 4) f *= elong;
        f.z = foot_z;
        feet[i] = f;
    }
    return feet;
}

// --- Forward kinematics (port de z0/j.java j.a) ---

// Helper : rotation autour de Z (conforme à m.g(d2, 0, 0) en Java).
// new_x = cos*x - sin*y
// new_y = sin*x + cos*y
// new_z = z
static inline Vec3D rotate_z(const Vec3D& v, double angle_deg) {
    const double r = angle_deg * M_PI / 180.0;
    const double c = std::cos(r);
    const double s = std::sin(r);
    return {c * v.x - s * v.y, s * v.x + c * v.y, v.z};
}

std::array<Vec3D, 6> IKSolver::forward_kinematics(
    const std::array<LegAngles, 6>& angles) const {
    std::array<Vec3D, 6> feet;
    for (int leg = 0; leg < 6; ++leg) {
        const double coxa  = angles[leg].coxa;
        const double femur = angles[leg].femur;
        const double tibia = angles[leg].tibia;
        const bool right   = legs_[leg].right_side;
        const double d6    = coxa * (right ? -1.0 : 1.0);

        const Vec3D& hip = legs_[leg].hip_position;
        const double hip_r = std::sqrt(hip.x * hip.x + hip.y * hip.y);

        // Chaîne 2D dans le plan de la patte (rotations autour de Z)
        Vec3D v(-TIBIA_LEN, 0.0, 0.0);
        v = rotate_z(v, tibia);
        v.x += FEMUR_LEN;
        v = rotate_z(v, femur);
        v.x += COXA_LEN;

        // Projection dans le repère corps en utilisant la direction du hip.
        // horiz = v.x (reach horizontal depuis le centre du corps vers la patte).
        const double horiz = v.x;
        const double vert  = v.y;  // Y dans le plan local → Z dans le repère corps
        Vec3D proj(hip.x * horiz / hip_r, hip.y * horiz / hip_r, vert);

        // Rotation autour de body Z par -d6 (convention Java jadx/z0/j.java:68).
        // Le round-trip IK(FK) est maintenu consistant grâce au flip correspondant
        // dans solveIK (cross > 0 → negate). Cette convention est validée par le
        // comportement physique observé : pour L1 coxa software = -53° (PWM min),
        // la patte pointe physiquement à 180° (-X), ce qui matche hip - software.
        proj = rotate_z(proj, -d6);

        // Translation jusqu'à la hanche.
        proj.x += hip.x;
        proj.y += hip.y;
        proj.z += hip.z;

        feet[leg] = proj;
    }
    return feet;
}
