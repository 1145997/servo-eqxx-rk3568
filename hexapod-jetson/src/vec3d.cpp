#include "vec3d.h"
#include <sstream>
#include <iomanip>

Vec3D Vec3D::operator+(const Vec3D& v) const {
    return {x + v.x, y + v.y, z + v.z};
}

Vec3D Vec3D::operator-(const Vec3D& v) const {
    return {x - v.x, y - v.y, z - v.z};
}

Vec3D Vec3D::operator*(double s) const {
    return {x * s, y * s, z * s};
}

Vec3D Vec3D::operator/(double s) const {
    return {x / s, y / s, z / s};
}

Vec3D& Vec3D::operator+=(const Vec3D& v) {
    x += v.x; y += v.y; z += v.z;
    return *this;
}

Vec3D& Vec3D::operator-=(const Vec3D& v) {
    x -= v.x; y -= v.y; z -= v.z;
    return *this;
}

Vec3D& Vec3D::operator*=(double s) {
    x *= s; y *= s; z *= s;
    return *this;
}

double Vec3D::length() const {
    return std::sqrt(x * x + y * y + z * z);
}

double Vec3D::length_squared() const {
    return x * x + y * y + z * z;
}

Vec3D Vec3D::normalized() const {
    double len = length();
    if (len < 1e-12) return {0.0, 0.0, 0.0};
    return *this / len;
}

double Vec3D::dot(const Vec3D& v) const {
    return x * v.x + y * v.y + z * v.z;
}

Vec3D Vec3D::cross(const Vec3D& v) const {
    return {
        y * v.z - z * v.y,
        z * v.x - x * v.z,
        x * v.y - y * v.x
    };
}

double Vec3D::distance_to(const Vec3D& v) const {
    return (*this - v).length();
}

Vec3D Vec3D::lerp(const Vec3D& a, const Vec3D& b, double t) {
    return a + (b - a) * t;
}

Vec3D Vec3D::rotated_euler(double rx, double ry, double rz) const {
    // Rotation Euler ZYX conforme à CLAUDE.md
    double sx = std::sin(rx), cx = std::cos(rx); // roll
    double sy = std::sin(ry), cy = std::cos(ry); // pitch
    double sz = std::sin(rz), cz = std::cos(rz); // yaw

    return {
        cx * cy * x + (cx * sy * sz - sx * cz) * y + (cx * sy * cz + sx * sz) * z,
        sx * cy * x + (sx * sy * sz + cx * cz) * y + (sx * sy * cz - cx * sz) * z,
        -sy * x + cy * sz * y + cy * cz * z
    };
}

Vec3D Vec3D::rotated_euler_inv(double rx, double ry, double rz) const {
    // Transposée (= inverse) de la matrice M de rotated_euler : out = M^T * v.
    // Pour une matrice de rotation orthonormale, M^T == M^-1, donc
    // rotated_euler(a,b,c) suivi de rotated_euler_inv(a,b,c) redonne v.
    double sx = std::sin(rx), cx = std::cos(rx); // roll
    double sy = std::sin(ry), cy = std::cos(ry); // pitch
    double sz = std::sin(rz), cz = std::cos(rz); // yaw

    // M (cf. rotated_euler) :
    //   row0 = [ cx*cy            cx*sy*sz - sx*cz   cx*sy*cz + sx*sz ]
    //   row1 = [ sx*cy            sx*sy*sz + cx*cz   sx*sy*cz - cx*sz ]
    //   row2 = [ -sy              cy*sz              cy*cz            ]
    // out = M^T * v : on prend les colonnes de M (= lignes de M^T).
    return {
        cx * cy * x + sx * cy * y - sy * z,
        (cx * sy * sz - sx * cz) * x + (sx * sy * sz + cx * cz) * y + cy * sz * z,
        (cx * sy * cz + sx * sz) * x + (sx * sy * cz - cx * sz) * y + cy * cz * z
    };
}

std::string Vec3D::to_string() const {
    std::ostringstream oss;
    oss << std::fixed << std::setprecision(2)
        << "(" << x << ", " << y << ", " << z << ")";
    return oss.str();
}
