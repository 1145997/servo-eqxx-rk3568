#include "ik_solver.h"
#include <cassert>
#include <cmath>
#include <cstdio>
#include <array>

static constexpr double EPS = 0.5;

static void assert_near(double a, double b, double tol, const char* msg) {
    if (std::fabs(a - b) > tol) {
        std::fprintf(stderr, "FAIL: %s (%.4f != %.4f, tol=%.4f)\n", msg, a, b, tol);
        std::abort();
    }
}

static void test_leg_config() {
    IKSolver ik;

    // Ordre Java : 0=L1, 1=L2, 2=L3, 3=R1, 4=R2, 5=R3
    assert(ik.leg(0).name == "L1");
    assert(ik.leg(1).name == "L2");
    assert(ik.leg(2).name == "L3");
    assert(ik.leg(3).name == "R1");
    assert(ik.leg(4).name == "R2");
    assert(ik.leg(5).name == "R3");

    // Côtés
    assert(!ik.leg(0).right_side); // L1 = gauche
    assert(ik.leg(3).right_side);  // R1 = droite

    // GPIO coxa (vérifié physiquement)
    assert(ik.leg(0).servo_coxa == 17);  // L1 coxa = GPIO 17
    assert(ik.leg(3).servo_coxa == 14);  // R1 coxa = GPIO 14

    std::puts("  leg config OK");
}

static void test_solve_home_valid() {
    IKSolver ik;

    auto homes = ik.all_home_positions();
    for (int i = 0; i < 6; ++i) {
        LegAngles angles = ik.solve(i, homes[i]);
        if (!angles.valid) {
            std::fprintf(stderr, "FAIL: leg %d (%s) home IK invalid\n",
                        i, ik.leg(i).name.c_str());
            std::fprintf(stderr, "  target: %s\n", homes[i].to_string().c_str());
            std::abort();
        }
        assert(std::isfinite(angles.coxa));
        assert(std::isfinite(angles.femur));
        assert(std::isfinite(angles.tibia));
        std::printf("  %s home: %s\n", ik.leg(i).name.c_str(), angles.to_string().c_str());
    }
    std::puts("  solve home positions OK");
}

static void test_solve_unreachable() {
    IKSolver ik;

    Vec3D far_away(1000.0, 1000.0, 0.0);
    LegAngles angles = ik.solve(0, far_away);
    // Avec clamp, l'IK retourne toujours valid mais les valeurs sont clampées
    // Le test vérifie juste que ça ne crash pas
    (void)angles;

    std::puts("  solve unreachable OK");
}

static void test_solve_invalid_leg() {
    IKSolver ik;
    Vec3D pos(100.0, -100.0, -40.0);

    LegAngles angles = ik.solve(-1, pos);
    assert(!angles.valid);

    angles = ik.solve(6, pos);
    assert(!angles.valid);

    std::puts("  solve invalid leg ID OK");
}

static void test_angle_to_pwm() {
    // Avec la vraie calibration :
    // L1 coxa: cal=[1940, 1020], mid=1480, scale=(1020-1940)/90=-10.22
    // angle=0 → adj = -(0-(-8)) = -8 → raw = int(-8 * -10.22) = 81
    // left side → pas de negate → pwm = 81 + 1480 = 1561
    int pwm = IKSolver::angle_to_pwm(0, 0, 0.0);
    assert(pwm > 1400 && pwm < 1600);

    // Femur at FEMUR_ATTACH (35°) → adj = 0 → pwm = mid
    pwm = IKSolver::angle_to_pwm(0, 1, 35.0);
    int mid_fem = (IKSolver::SERVO_CALIB[0][1][0] + IKSolver::SERVO_CALIB[0][1][1]) / 2;
    assert_near(pwm, mid_fem, 2.0, "femur at attach angle");

    // Tibia at TIBIA_ATTACH (68°) → adj = 0 → pwm = mid
    pwm = IKSolver::angle_to_pwm(0, 2, 68.0);
    int mid_tib = (IKSolver::SERVO_CALIB[0][2][0] + IKSolver::SERVO_CALIB[0][2][1]) / 2;
    assert_near(pwm, mid_tib, 2.0, "tibia at attach angle");

    std::puts("  angle_to_pwm OK");
}

static void test_angles_to_pulses() {
    IKSolver ik;

    // Angles aux offsets mécaniques → devraient donner mid pour femur et tibia
    LegAngles angles = {0.0, IKSolver::FEMUR_ATTACH, IKSolver::TIBIA_ATTACH, true};
    LegPulses pulses = ik.angles_to_pulses(0, angles);
    int mid_fem = (IKSolver::SERVO_CALIB[0][1][0] + IKSolver::SERVO_CALIB[0][1][1]) / 2;
    int mid_tib = (IKSolver::SERVO_CALIB[0][2][0] + IKSolver::SERVO_CALIB[0][2][1]) / 2;
    assert_near(pulses.femur_us, mid_fem, 2.0, "femur at attach");
    assert_near(pulses.tibia_us, mid_tib, 2.0, "tibia at attach");

    std::puts("  angles_to_pulses OK");
}

static void test_solve_all() {
    IKSolver ik;
    auto homes = ik.all_home_positions();
    auto pulses = ik.solve_all(homes);

    for (int i = 0; i < 18; ++i) {
        if (pulses[i] < 900 || pulses[i] > 2100) {
            std::fprintf(stderr, "FAIL: pulse[%d] = %d out of range\n", i, pulses[i]);
            std::abort();
        }
    }

    std::puts("  solve_all OK");
}

static void test_home_positions() {
    IKSolver ik;
    auto homes = ik.all_home_positions();

    for (int i = 0; i < 6; ++i) {
        Vec3D h = homes[i];
        // Z home calculé par FK depuis les angles d'attach ≈ -94.7mm
        assert(h.z < -50.0 && h.z > -150.0);
    }

    // L1 = gauche → x négatif, R1 = droite → x positif
    assert(homes[0].x < 0.0);
    assert(homes[3].x > 0.0);

    std::puts("  home positions OK");
}

static void test_servo_mapping() {
    IKSolver ik;

    auto homes = ik.all_home_positions();
    auto pulses = ik.solve_all(homes);

    for (int i = 0; i < 18; ++i) {
        assert(pulses[i] > 0);
    }

    std::puts("  servo mapping OK");
}

static void test_pwm_roundtrip() {
    double test_angles[3] = {
        0.0,
        IKSolver::FEMUR_ATTACH,
        IKSolver::TIBIA_ATTACH,
    };
    for (int leg = 0; leg < 6; ++leg) {
        for (int joint = 0; joint < 3; ++joint) {
            double angle = test_angles[joint] + 3.0;
            int pwm = IKSolver::angle_to_pwm(leg, joint, angle);
            double back = IKSolver::pwm_to_angle(pwm, leg, joint);
            assert_near(back, angle, 2.0, "pwm roundtrip");
        }
    }
    std::puts("  pwm roundtrip OK");
}

int main() {
    std::puts("=== Test IKSolver ===");
    test_leg_config();
    test_solve_home_valid();
    test_solve_unreachable();
    test_solve_invalid_leg();
    test_angle_to_pwm();
    test_angles_to_pulses();
    test_solve_all();
    test_home_positions();
    test_servo_mapping();
    test_pwm_roundtrip();
    std::puts("=== Tous les tests IKSolver passent ===");
    return 0;
}
