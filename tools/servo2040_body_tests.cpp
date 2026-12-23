// Generates servo2040_body_tests.json using the hexapod's gait phases and IK.
// Link ik_solver.cpp, gait_engine.cpp, vec3d.cpp and mode_manager.cpp from hexapod-jetson/src.
// MinGW: use -D_USE_MATH_DEFINES -static -O2 -flto -fwhole-program to omit ModeManager::apply_to.
#include "mode_manager.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string_view>
#include <vector>

constexpr int LEGS = GaitEngine::NUM_LEGS;
constexpr int MID = 1500;
constexpr int SCALE = 900;
constexpr double PI = 3.14159265358979323846;
using Feet = std::array<Vec3D, LEGS>;
using Trajectory = std::vector<Feet>;

double ease(double t) {
    return t * t * (3 - 2 * t);
}

Feet mode_feet(const ModeParams& mode) {
    return IKSolver::compute_radial_feet(
        mode.radius, IKSolver::LEG_SITTING_Z - mode.body_lift, mode.corner_angle, mode.elongation);
}

Feet change_height(Feet stance, double foot_z_offset) {
    for (auto& foot : stance) foot.z += foot_z_offset;
    return stance;
}

void transition(Trajectory& path, const Feet& target, int frames) {
    const Feet origin = path.back();
    for (int i = 1; i <= frames; ++i) {
        const double t = ease(static_cast<double>(i) / frames);
        Feet feet;
        for (int leg = 0; leg < LEGS; ++leg) feet[leg] = Vec3D::lerp(origin[leg], target[leg], t);
        path.push_back(feet);
    }
}

Trajectory preview_pose(const Feet& home, const Feet& target) {
    Trajectory path{home};
    transition(path, target, 30);
    path.insert(path.end(), 30, target);
    transition(path, home, 30);
    return path;
}

// Keep supporting feet fixed in world coordinates. Each group takes two swings
// on the source gait's schedule and finishes over the final standing footprint.
Trajectory walk(const Feet& home, GaitType type, Vec3D travel, double yaw) {
    constexpr int FRAMES_PER_CYCLE = 60;
    constexpr double LIFT_MM = 25;
    GaitEngine gait;
    gait.set_gait(type);
    std::array<double, LEGS> swing_length{};
    double end = 2.0;
    for (int leg = 0; leg < LEGS; ++leg) {
        const auto& phase = gait.phase(leg);
        swing_length[leg] = phase.end - phase.start + (phase.end < phase.start ? 1 : 0);
        end = std::max(end, 1 + phase.start + swing_length[leg]);
    }
    const int count = static_cast<int>(std::ceil(end * FRAMES_PER_CYCLE));
    auto plant = [&](int leg, double progress) {
        return home[leg].rotated_euler(yaw * progress, 0, 0) + travel * progress;
    };

    Trajectory path{home};
    for (int frame = 1; frame < count; ++frame) {
        const double time = end * frame / count;
        const double progress = ease(time / end);
        Feet feet;
        for (int leg = 0; leg < LEGS; ++leg) {
            const double start = gait.phase(leg).start;
            const double length = swing_length[leg];
            const double middle_time = start + length + (1 - length) / 2;
            const auto first_plant = plant(leg, ease(middle_time / end));
            const auto final_plant = plant(leg, 1);
            Vec3D world = home[leg];
            if (time >= start + 1) {
                const double t = std::min(1.0, (time - start - 1) / length);
                world = GaitEngine::swing_trajectory(first_plant, final_plant, t, LIFT_MM);
            } else if (time >= start) {
                const double t = std::min(1.0, (time - start) / length);
                world = GaitEngine::swing_trajectory(home[leg], first_plant, t, LIFT_MM);
            }
            feet[leg] = (world - travel * progress).rotated_euler_inv(progress * yaw, 0, 0);
        }
        path.push_back(feet);
    }
    path.push_back(home);
    return path;
}

// One periodic cycle at full deflection. The host interpolates neighbouring
// directions and blends toward this mode's standing pose at low input.
Trajectory drive_cycle(const Feet& home, const GaitEngine& gait, Vec3D half_stride,
                       double half_yaw, double lift_mm) {
    constexpr int SAMPLES = 64;
    // A short all-feet-down window at each tripod handoff, as in the source gait.
    const double margin = gait.current_gait() == GaitType::TRIPOD ? 0.03 : 0;
    Trajectory path;
    for (int frame = 0; frame < SAMPLES; ++frame) {
        const double cycle = static_cast<double>(frame) / SAMPLES;
        Feet feet;
        for (int leg = 0; leg < LEGS; ++leg) {
            const auto& window = gait.phase(leg);
            const double swing = window.end - window.start - 2 * margin;
            double phase = cycle - (window.start + margin);
            if (phase < 0) phase += 1;
            const auto rear = home[leg].rotated_euler(-half_yaw, 0, 0) - half_stride;
            const auto front = home[leg].rotated_euler(half_yaw, 0, 0) + half_stride;
            if (phase < swing) {
                const double t = phase / swing;
                // Retain the source swing arc but traverse it evenly in the
                // faster tripod modes, where the original sine timing bunches
                // many position changes immediately after liftoff.
                const double progress = margin ? std::asin(t) * (2 / PI) : t;
                feet[leg] = GaitEngine::swing_trajectory(rear, front, progress, lift_mm);
            } else {
                const double t = (phase - swing) / (1 - swing);
                feet[leg] = home[leg].rotated_euler(half_yaw * (1 - 2 * t), 0, 0)
                            + half_stride * (1 - 2 * t);
            }
        }
        path.push_back(feet);
    }
    return path;
}

Trajectory body_rotation(const Feet& home, double yaw, double roll, double pitch) {
    Trajectory path{home};
    for (int frame = 1; frame < 96; ++frame) {
        const double amount = std::sin(2 * PI * frame / 96);
        Feet feet;
        for (int leg = 0; leg < LEGS; ++leg) {
            feet[leg] = home[leg].rotated_euler_inv(yaw * amount, roll * amount, pitch * amount);
        }
        path.push_back(feet);
    }
    path.push_back(home);
    return path;
}

Trajectory bounce(const Feet& home) {
    constexpr int FRAMES_PER_CYCLE = 18;
    Trajectory path{home};
    for (int frame = 1; frame < WalkEngine::BOUNCE_CYCLES * FRAMES_PER_CYCLE; ++frame) {
        const double amount = std::sin(2 * PI * frame / FRAMES_PER_CYCLE);
        path.push_back(change_height(home, -WalkEngine::BOUNCE_AMPLITUDE_MM * amount));
    }
    path.push_back(home);
    return path;
}

Trajectory greet(const Feet& home, int leg) {
    Feet lifted = home;
    lifted[leg].z += 26;
    lifted[leg].y += 12;
    Trajectory path{home};
    transition(path, lifted, 20);
    for (int frame = 1; frame < 48; ++frame) {
        Feet feet = lifted;
        const double phase = 4 * PI * frame / 48;
        feet[leg].x += 13 * std::sin(phase);
        feet[leg].z += 4 * (1 - std::cos(phase));
        path.push_back(feet);
    }
    path.push_back(lifted);
    transition(path, home, 20);
    return path;
}

Trajectory body_circle(const Feet& home, bool dance) {
    Trajectory path{home};
    for (int frame = 1; frame < 120; ++frame) {
        const double t = static_cast<double>(frame) / 120;
        const double weight = std::pow(std::sin(PI * t), 2);
        const double phase = 4 * PI * t;
        const Vec3D shift{12 * weight * std::sin(phase), 10 * weight * std::cos(phase),
                          dance ? 6 * weight * std::sin(2 * phase) : 0};
        const double yaw = dance ? weight * std::sin(phase) * 5 * PI / 180 : 0;
        Feet feet;
        for (int leg = 0; leg < LEGS; ++leg) {
            feet[leg] = (home[leg] - shift).rotated_euler_inv(yaw, 0, 0);
        }
        path.push_back(feet);
    }
    path.push_back(home);
    return path;
}

void print_frames(const IKSolver& ik, std::string_view id, const Trajectory& path) {
    std::cout << "[\n";
    for (size_t frame = 0; frame < path.size(); ++frame) {
        if (frame != 0) std::cout << ",\n";
        std::cout << "      [";
        for (int leg = 0; leg < LEGS; ++leg) {
            const auto angles = ik.solve(leg, path[frame][leg]);
            if (!angles.valid) throw std::runtime_error(std::string(id) + ": unreachable pose");
            const auto pulse = ik.angles_to_pulses(leg, angles);
            const std::array<int, 3> values{pulse.coxa_us, pulse.femur_us, pulse.tibia_us};
            for (int joint = 0; joint < 3; ++joint) {
                const int relative = values[joint] - MID;
                if (std::abs(relative) >= SCALE)
                    throw std::runtime_error(std::string(id) + ": pose exceeded calibrated range");
                if (leg != 0 || joint != 0) std::cout << ", ";
                std::cout << relative;
            }
        }
        std::cout << ']';
    }
    std::cout << "\n    ]";
}

int main() {
    const IKSolver ik;
    const ModeManager modes;
    const auto home = mode_feet(modes.params(RobotMode::STANDARD));
    for (auto& leg : IKSolver::SERVO_CALIB) {
        for (auto& joint : leg) {
            joint[0] = MID - SCALE;
            joint[1] = MID + SCALE;
        }
    }

    std::cout << "{\n  \"joints\": [";
    for (int leg = 0; leg < LEGS; ++leg) {
        for (int ring = 1; ring <= 3; ++ring) {
            if (leg != 0 || ring != 1) std::cout << ", ";
            std::cout << '"' << ik.leg(leg).name << ring << '"';
        }
    }
    std::cout << "],\n  \"scale\": " << SCALE << ",\n  \"tests\": [\n";

    bool first = true;
    auto emit = [&](std::string_view id, std::string_view group, std::string_view name,
                    std::string_view description, const Trajectory& path, bool locomotion = false) {
        if (!first) std::cout << ",\n";
        first = false;
        std::cout << "    {\"id\": " << std::quoted(id) << ", \"group\": " << std::quoted(group)
                  << ", \"label\": " << std::quoted(name)
                  << ", \"description\": " << std::quoted(description);
        if (locomotion) std::cout << ", \"locomotion\": true";
        std::cout << ", \"frames\": ";
        print_frames(ik, id, path);
        std::cout << '}';
    };

    constexpr double TRAVEL_MM = 90;
    constexpr double TURN_RADIANS = 18 * PI / 180;
    const double diagonal = TRAVEL_MM / std::sqrt(2.0);
    struct Direction {
        std::string_view id, label;
        Vec3D travel;
        double yaw;
    };
    const Direction directions[] = {
        {"forward", "前进", {0, TRAVEL_MM, 0}, 0},
        {"backward", "后退", {0, -TRAVEL_MM, 0}, 0},
        {"left", "左横移", {-TRAVEL_MM, 0, 0}, 0},
        {"right", "右横移", {TRAVEL_MM, 0, 0}, 0},
        {"forward-left", "左前斜行", {-diagonal, diagonal, 0}, 0},
        {"forward-right", "右前斜行", {diagonal, diagonal, 0}, 0},
        {"backward-left", "左后斜行", {-diagonal, -diagonal, 0}, 0},
        {"backward-right", "右后斜行", {diagonal, -diagonal, 0}, 0},
        {"turn-left", "原地左转", {}, TURN_RADIANS},
        {"turn-right", "原地右转", {}, -TURN_RADIANS},
    };
    for (const auto& direction : directions) {
        const char* description = direction.yaw == 0
            ? "三足步态，两组腿交替抬脚，机身目标位移约 9 cm。"
            : "三足步态，两组腿交替迈步，机身目标转角约 18°。";
        emit(direction.id, "全向运动", direction.label, description,
             walk(home, GaitType::TRIPOD, direction.travel, direction.yaw), true);
    }

    struct GaitDemo {
        GaitType type;
        std::string_view label;
    };
    const GaitDemo gaits[] = {
        {GaitType::RIPPLE, "涟漪步态"},
        {GaitType::WAVE, "波浪步态"},
        {GaitType::AMBLE, "交错步态"},
        {GaitType::RIPPLE_EXT, "扩展涟漪步态"},
        {GaitType::SEQUENTIAL, "顺序步态"},
    };
    for (const auto& gait : gaits) {
        const auto command = GaitEngine::gait_name(gait.type);
        emit(command, "步态演示", std::string(gait.label) + " · " + command,
             "机身沿正前方的目标位移约 9 cm，用于观察各腿的抬落顺序。",
             walk(home, gait.type, {0, TRAVEL_MM, 0}, 0), true);
    }

    emit("stand", "站姿", "标准站姿 · Standard", "缓慢进入标准站姿并保持。", {home});
    emit("race", "站姿", "竞速站姿 · Race", "预览源库的低身站位，再回标准站姿。",
         preview_pose(home, mode_feet(modes.params(RobotMode::RACE))));
    emit("offroad", "站姿", "越野站姿 · Offroad", "预览源库的高身站位，再回标准站姿。",
         preview_pose(home, mode_feet(modes.params(RobotMode::OFFROAD))));
    Feet quad = home;
    GaitEngine quad_gait;
    quad_gait.set_gait(GaitType::QUADRUPED);
    for (int leg = 0; leg < LEGS; ++leg) {
        if (quad_gait.is_disabled(leg)) quad[leg].z += 18;
    }
    emit("quad", "站姿", "四足支撑预览 · Quad", "小幅抬起 L2、R2，两侧前后腿保持支撑。",
         preview_pose(home, quad));
    emit("crouch", "站姿", "低姿下蹲", "降低机身，短暂停留后回标准站姿。",
         preview_pose(home, change_height(home, 16)));

    constexpr double TILT = 5 * PI / 180;
    emit("pitch", "特殊动作", "机身俯仰", "六足保持站位，机身低头、抬头后回正。",
         body_rotation(home, 0, 0, TILT));
    emit("roll", "特殊动作", "机身侧倾", "六足保持站位，机身左右侧倾后回正。",
         body_rotation(home, 0, TILT, 0));
    emit("yaw", "特殊动作", "机身扭转", "六足保持站位，机身左右扭转后回正。",
         body_rotation(home, TILT, 0, 0));
    emit("bounce", "特殊动作", "上下律动 · Bounce", "按源库幅度缓慢上下起伏三次。", bounce(home));

    Trajectory hop{home};
    transition(hop, change_height(home, WalkEngine::JUMP_CROUCH_MM * 0.6), 24);
    transition(hop, change_height(home, -WalkEngine::JUMP_EXTEND_MM * 0.33), 24);
    transition(hop, home, 24);
    emit("hop-preview", "特殊动作", "蹲伸预演 · Jump", "缩小幅度并放慢源库的下蹲、伸展、回站姿动作。", hop);

    emit("greet-left", "编舞动作", "左前腿打招呼", "五足支撑，L1 抬起并左右挥动两次。", greet(home, 0));
    emit("greet-right", "编舞动作", "右前腿打招呼", "五足支撑，R1 抬起并左右挥动两次。", greet(home, 3));
    emit("march", "编舞动作", "原地踏步", "两组三足交替抬落，机身保持原地。",
         walk(home, GaitType::TRIPOD, {}, 0));
    emit("body-circle", "编舞动作", "机身绕圈", "六足落地，机身沿水平面平移绕圈。",
         body_circle(home, false));
    emit("dance", "编舞动作", "扭身舞步", "六足落地，机身组合横移、扭转和上下起伏。",
         body_circle(home, true));
    Feet bow = change_height(home, 10);
    for (auto& foot : bow) foot = foot.rotated_euler_inv(0, 0, -6 * PI / 180);
    emit("bow", "编舞动作", "俯身行礼", "机身降低并向前俯身，停留片刻后回正。",
         preview_pose(home, bow));

    struct DriveMode {
        RobotMode mode;
        std::string_view label, description;
        double half_stride, half_yaw, max_lift, cadence;
    };
    const DriveMode drive_modes[] = {
        {RobotMode::STANDARD, "标准 · Standard", "三足交替，满推目标为每秒 1 个循环。", 45, 4, 25, 1.0},
        {RobotMode::RACE, "竞速 · Race", "低站位三足步态，满推目标为每秒 1.5 个循环。", 40, 4, 18, 1.5},
        {RobotMode::OFFROAD, "越野 · Offroad", "抬高机身、缩短步幅，依次高抬每条腿。", 16, 3, 32, 0.33},
    };
    std::cout << "\n  ],\n  \"drive\": [\n";
    for (const auto& drive : drive_modes) {
        const auto& mode = modes.params(drive.mode);
        const auto stance = mode_feet(mode);
        const double lift = std::min(mode.step_lift, drive.max_lift);
        GaitEngine gait;
        gait.set_gait(mode.default_gait);
        if (drive.mode != RobotMode::STANDARD) std::cout << ",\n";
        std::cout << "    {\"id\": " << std::quoted(mode.name)
                  << ", \"label\": " << std::quoted(drive.label)
                  << ", \"description\": " << std::quoted(drive.description)
                  << ", \"cadence\": " << drive.cadence << ", \"home\": ";
        print_frames(ik, mode.name, {stance});
        std::cout << ", \"translation\": [\n";
        // Counterclockwise from body X (right), matching atan2(y, x) on the host.
        for (int direction = 0; direction < 8; ++direction) {
            if (direction != 0) std::cout << ",\n";
            const double angle = direction * PI / 4;
            const Vec3D half_stride{std::cos(angle) * drive.half_stride, std::sin(angle) * drive.half_stride, 0};
            std::cout << "    ";
            print_frames(ik, mode.name, drive_cycle(stance, gait, half_stride, 0, lift));
        }
        const double yaw = drive.half_yaw * PI / 180;
        std::cout << "\n    ],\n    \"left\": ";
        print_frames(ik, mode.name, drive_cycle(stance, gait, {}, yaw, lift));
        std::cout << ",\n    \"right\": ";
        print_frames(ik, mode.name, drive_cycle(stance, gait, {}, -yaw, lift));
        std::cout << '}';
    }
    std::cout << "\n  ]\n}\n";
}
