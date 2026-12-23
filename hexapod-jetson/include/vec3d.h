#pragma once

#include <cmath>
#include <string>

struct Vec3D {
    double x, y, z;

    Vec3D() : x(0.0), y(0.0), z(0.0) {}
    Vec3D(double x, double y, double z) : x(x), y(y), z(z) {}

    // Opérateurs arithmétiques
    Vec3D operator+(const Vec3D& v) const;
    Vec3D operator-(const Vec3D& v) const;
    Vec3D operator*(double s) const;
    Vec3D operator/(double s) const;

    Vec3D& operator+=(const Vec3D& v);
    Vec3D& operator-=(const Vec3D& v);
    Vec3D& operator*=(double s);

    // Longueur et normalisation
    double length() const;
    double length_squared() const;
    Vec3D normalized() const;

    // Produit scalaire et vectoriel
    double dot(const Vec3D& v) const;
    Vec3D cross(const Vec3D& v) const;

    // Distance
    double distance_to(const Vec3D& v) const;

    // Interpolation linéaire
    static Vec3D lerp(const Vec3D& a, const Vec3D& b, double t);

    // Rotation Euler ZYX (roll, pitch, yaw en radians)
    Vec3D rotated_euler(double rx, double ry, double rz) const;

    // Rotation inverse de rotated_euler : applique la transposée (= inverse pour
    // une matrice de rotation) de la matrice rotated_euler(rx, ry, rz).
    // Identité : v.rotated_euler(a,b,c).rotated_euler_inv(a,b,c) == v.
    // Utilisé pour passer un pied (repère monde, planté) dans le repère corps
    // après une pose corps (roll/pitch/yaw) : foot_body = R^T * foot_world.
    Vec3D rotated_euler_inv(double rx, double ry, double rz) const;

    // Debug
    std::string to_string() const;
};
