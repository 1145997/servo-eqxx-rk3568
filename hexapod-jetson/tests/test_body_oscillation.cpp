#include "body_oscillation.h"

#include <array>
#include <cassert>
#include <cmath>
#include <cstdio>

static constexpr double EPS = 1e-9;

static void assert_near(double a, double b, const char* msg) {
    if (std::fabs(a - b) > EPS) {
        std::fprintf(stderr, "FAIL: %s (%.10f != %.10f)\n", msg, a, b);
        std::abort();
    }
}

// foot_targets factices (mode 0 ne les utilise pas pour l'instant)
static std::array<Vec3D, 6> dummy_feet() {
    std::array<Vec3D, 6> f;
    for (int i = 0; i < 6; ++i) f[i] = {0.0, 0.0, -80.0};
    return f;
}

static void test_scale_zero_is_silent() {
    auto feet = dummy_feet();
    // anim_factor=0 (ex : RACE) → aucune oscillation, quel que soit le mode/phase.
    for (int mode = 0; mode < 8; ++mode) {
        for (double ph = 0.0; ph < 1.0; ph += 0.1) {
            OscOutput o = BodyOscillation::compute(mode, ph, 0.0, feet);
            assert_near(o.tx, 0.0, "scale0 tx");
            assert_near(o.ty, 0.0, "scale0 ty");
            assert_near(o.tz, 0.0, "scale0 tz");
            assert_near(o.roll, 0.0, "scale0 roll");
            assert_near(o.pitch, 0.0, "scale0 pitch");
            assert_near(o.yaw, 0.0, "scale0 yaw");
        }
    }
    std::puts("  scale=0 silent OK");
}

static void test_mode0_neutral() {
    auto feet = dummy_feet();
    // Mode 0 (dynamique non reconstruit) = neutre, à toute phase/scale.
    for (double ph = 0.0; ph < 1.0; ph += 0.25) {
        OscOutput o = BodyOscillation::compute(0, ph, 1.0, feet);
        assert_near(o.tx, 0.0, "mode0 tx");
        assert_near(o.pitch, 0.0, "mode0 pitch");
        assert_near(o.roll, 0.0, "mode0 roll");
        assert_near(o.yaw, 0.0, "mode0 yaw");
    }
    std::puts("  mode 0 neutral OK");
}

static void test_out_of_range_mode() {
    auto feet = dummy_feet();
    // Mode hors plage → branche default (neutre), pas de crash/garbage.
    OscOutput o = BodyOscillation::compute(99, 0.3, 1.0, feet);
    assert_near(o.tx, 0.0, "oob tx");
    assert_near(o.pitch, 0.0, "oob pitch");
    OscOutput n = BodyOscillation::compute(-5, 0.7, 1.0, feet);
    assert_near(n.ty, 0.0, "oob neg ty");
    std::puts("  out-of-range mode OK");
}

static void test_mode1_values() {
    auto feet = dummy_feet();
    const double sf = 2.0;  // scale arbitraire pour vérifier la proportionnalité

    // phase 0 : cos=1, sin=0 → tx = (-60+30)*sf = -30*sf, pitch=0
    OscOutput a = BodyOscillation::compute(1, 0.0, sf, feet);
    assert_near(a.tx, -30.0 * sf, "mode1 ph0 tx");
    assert_near(a.pitch, 0.0, "mode1 ph0 pitch");

    // phase 0.25 : cos=0, sin=1 → tx = 30*sf, pitch = 15*sf
    OscOutput b = BodyOscillation::compute(1, 0.25, sf, feet);
    assert_near(b.tx, 30.0 * sf, "mode1 ph025 tx");
    assert_near(b.pitch, 15.0 * sf, "mode1 ph025 pitch");

    // phase 0.5 : cos=-1, sin=0 → tx = (60+30)*sf = 90*sf, pitch=0
    OscOutput c = BodyOscillation::compute(1, 0.5, sf, feet);
    assert_near(c.tx, 90.0 * sf, "mode1 ph05 tx");
    assert_near(c.pitch, 0.0, "mode1 ph05 pitch");

    std::puts("  mode 1 values OK");
}

static void test_mode_oscillation_is_zero_mean() {
    // Pour les modes purement sinusoïdaux (2,3,4,5,6,7), la moyenne sur un cycle
    // complet de chaque DOF doit être ~0 (pas de dérive du corps). Mode 1 a un
    // offset volontaire (+30 sur tx) donc on l'exclut de ce check tx.
    auto feet = dummy_feet();
    const int N = 360;
    const int modes[] = {2, 3, 4, 5, 6, 7};
    for (int mode : modes) {
        double sum_tx = 0, sum_ty = 0, sum_roll = 0, sum_pitch = 0, sum_yaw = 0;
        for (int k = 0; k < N; ++k) {
            double ph = static_cast<double>(k) / N;
            OscOutput o = BodyOscillation::compute(mode, ph, 1.0, feet);
            sum_tx += o.tx; sum_ty += o.ty;
            sum_roll += o.roll; sum_pitch += o.pitch; sum_yaw += o.yaw;
        }
        assert_near(sum_tx / N, 0.0, "zero-mean tx");
        assert_near(sum_ty / N, 0.0, "zero-mean ty");
        assert_near(sum_roll / N, 0.0, "zero-mean roll");
        assert_near(sum_pitch / N, 0.0, "zero-mean pitch");
        assert_near(sum_yaw / N, 0.0, "zero-mean yaw");
    }
    std::puts("  oscillation zero-mean OK");
}

int main() {
    std::puts("=== Test BodyOscillation ===");
    test_scale_zero_is_silent();
    test_mode0_neutral();
    test_out_of_range_mode();
    test_mode1_values();
    test_mode_oscillation_is_zero_mean();
    std::puts("=== Tous les tests BodyOscillation passent ===");
    return 0;
}
