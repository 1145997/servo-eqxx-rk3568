#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
upstream="$root/hexapod-jetson"
mkdir -p "$root/build"
output=$(mktemp "$root/build/libservo2040-chica.XXXXXXXX")
trap 'rm -f -- "$output"' EXIT
sources=(vec3d serial_comm ik_solver gait_engine body_oscillation walk_engine walk_engine_transitions mode_manager)
for i in "${!sources[@]}"; do sources[$i]="$upstream/src/${sources[$i]}.cpp"; done
"${CXX:-g++}" -std=c++17 -O2 -fPIC -shared -pthread -I "$upstream/include" \
    "$root/tools/servo2040_chica.cpp" "${sources[@]}" -o "$output"
chmod 755 "$output"
mv -f -- "$output" "$root/build/libservo2040-chica.so"
