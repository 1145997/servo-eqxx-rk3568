#include "vec3d.h"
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

static void assert_vec_near(const Vec3D& a, const Vec3D& b, const char* msg) {
    assert_near(a.x, b.x, msg);
    assert_near(a.y, b.y, msg);
    assert_near(a.z, b.z, msg);
}

static void test_constructors() {
    Vec3D v0;
    assert_near(v0.x, 0.0, "default x");
    assert_near(v0.y, 0.0, "default y");
    assert_near(v0.z, 0.0, "default z");

    Vec3D v1(1.0, 2.0, 3.0);
    assert_near(v1.x, 1.0, "param x");
    assert_near(v1.y, 2.0, "param y");
    assert_near(v1.z, 3.0, "param z");
    std::puts("  constructors OK");
}

static void test_arithmetic() {
    Vec3D a(1.0, 2.0, 3.0);
    Vec3D b(4.0, 5.0, 6.0);

    assert_vec_near(a + b, {5.0, 7.0, 9.0}, "add");
    assert_vec_near(a - b, {-3.0, -3.0, -3.0}, "sub");
    assert_vec_near(a * 2.0, {2.0, 4.0, 6.0}, "mul");
    assert_vec_near(a / 2.0, {0.5, 1.0, 1.5}, "div");

    Vec3D c = a;
    c += b;
    assert_vec_near(c, {5.0, 7.0, 9.0}, "add_assign");

    c = a;
    c -= b;
    assert_vec_near(c, {-3.0, -3.0, -3.0}, "sub_assign");

    c = a;
    c *= 3.0;
    assert_vec_near(c, {3.0, 6.0, 9.0}, "mul_assign");
    std::puts("  arithmetic OK");
}

static void test_length_normalize() {
    Vec3D v(3.0, 4.0, 0.0);
    assert_near(v.length(), 5.0, "length");
    assert_near(v.length_squared(), 25.0, "length_sq");

    Vec3D n = v.normalized();
    assert_near(n.length(), 1.0, "normalized length");
    assert_near(n.x, 0.6, "normalized x");
    assert_near(n.y, 0.8, "normalized y");

    Vec3D zero;
    Vec3D zn = zero.normalized();
    assert_near(zn.length(), 0.0, "zero normalized");
    std::puts("  length/normalize OK");
}

static void test_dot_cross() {
    Vec3D a(1.0, 0.0, 0.0);
    Vec3D b(0.0, 1.0, 0.0);

    assert_near(a.dot(b), 0.0, "perpendicular dot");
    assert_near(a.dot(a), 1.0, "parallel dot");

    Vec3D c = a.cross(b);
    assert_vec_near(c, {0.0, 0.0, 1.0}, "cross product");
    std::puts("  dot/cross OK");
}

static void test_lerp() {
    Vec3D a(0.0, 0.0, 0.0);
    Vec3D b(10.0, 20.0, 30.0);

    assert_vec_near(Vec3D::lerp(a, b, 0.0), a, "lerp 0");
    assert_vec_near(Vec3D::lerp(a, b, 1.0), b, "lerp 1");
    assert_vec_near(Vec3D::lerp(a, b, 0.5), {5.0, 10.0, 15.0}, "lerp 0.5");
    std::puts("  lerp OK");
}

static void test_rotation_identity() {
    Vec3D v(1.0, 2.0, 3.0);
    Vec3D r = v.rotated_euler(0.0, 0.0, 0.0);
    assert_vec_near(r, v, "identity rotation");
    std::puts("  rotation identity OK");
}

static void test_rotation_90deg() {
    Vec3D v(1.0, 0.0, 0.0);
    double pi2 = M_PI / 2.0;

    // Rotation pitch 90° (ry) : x -> -z
    Vec3D ry = v.rotated_euler(0.0, pi2, 0.0);
    assert_near(ry.x, 0.0, "pitch90 x");
    assert_near(ry.z, -1.0, "pitch90 z");

    std::puts("  rotation 90deg OK");
}

static void test_rotation_inverse() {
    // rotated_euler_inv doit annuler rotated_euler pour n'importe quels angles.
    const double angles[][3] = {
        {0.0, 0.0, 0.0},
        {0.3, -0.5, 0.8},
        {-1.2, 0.4, -0.9},
        {M_PI / 3, M_PI / 6, -M_PI / 4},
    };
    const Vec3D samples[] = {
        {1.0, 0.0, 0.0}, {0.0, 1.0, 0.0}, {0.0, 0.0, 1.0}, {-12.0, 34.0, -56.0},
    };
    for (auto& a : angles) {
        for (auto& v : samples) {
            Vec3D round = v.rotated_euler(a[0], a[1], a[2])
                           .rotated_euler_inv(a[0], a[1], a[2]);
            assert_vec_near(round, v, "rotated_euler_inv undoes rotated_euler");
        }
    }
    std::puts("  rotation inverse OK");
}

static void test_distance() {
    Vec3D a(0.0, 0.0, 0.0);
    Vec3D b(3.0, 4.0, 0.0);
    assert_near(a.distance_to(b), 5.0, "distance");
    std::puts("  distance OK");
}

int main() {
    std::puts("=== Test Vec3D ===");
    test_constructors();
    test_arithmetic();
    test_length_normalize();
    test_dot_cross();
    test_lerp();
    test_rotation_identity();
    test_rotation_90deg();
    test_rotation_inverse();
    test_distance();
    std::puts("=== Tous les tests Vec3D passent ===");
    return 0;
}
