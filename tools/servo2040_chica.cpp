// RK3568 adapter for the MIT-licensed hexapod-jetson motion engine.
#include "mode_manager.h"

#include <algorithm>
#include <cmath>
#include <memory>
#include <mutex>

namespace {

struct Motion {
    WalkEngine walk;
    int action;
    bool action_started = false;
    double neutral_seconds = 0;
    std::array<double, 5> pose;
};

constexpr int CENTER = 1500;
constexpr int SCALE = 900;
constexpr int POSE = 5;

void normalized_calibration() {
    static std::once_flag initialized;
    std::call_once(initialized, [] {
        for (auto& leg : IKSolver::SERVO_CALIB) {
            for (auto& joint : leg) {
                joint[0] = CENTER - SCALE;
                joint[1] = CENTER + SCALE;
            }
        }
    });
}

void start_action(Motion& motion) {
    auto& walk = motion.walk;
    switch (motion.action) {
    case 1: walk.stand(); break;
    case 2: walk.sit(); break;
    case 3: walk.bounce(); break;
    case 4: walk.jump(); break;
    case POSE:
        walk.toggle_keep();
        walk.set_body_xy(motion.pose[0], motion.pose[1]);
        walk.set_body_dive(motion.pose[3], motion.pose[2]);
        walk.set_body_rotate(motion.pose[4]);
        break;
    }
    motion.action_started = true;
}

} // namespace

extern "C" {

void* chica_create(int mode_index, int gait_index, int style, double speed, int crab,
                   int action, const double* pose) noexcept {
    try {
        normalized_calibration();
        auto motion = std::make_unique<Motion>();
        motion->action = action;
        std::copy_n(pose, motion->pose.size(), motion->pose.begin());
        const auto mode = ModeManager::mode_from_index(mode_index);
        const ModeManager modes;
        const auto& profile = modes.params(mode);
        const auto& block = modes.params(RobotMode::BLOCK);
        auto& walk = motion->walk;
        walk.go_home();
        if (action == 6) {
            walk.enter_block(block.radius, block.corner_angle, block.elongation, block.body_lift, block.speed_factor);
            motion->action_started = true;
            return motion.release();
        }
        const auto gait = mode == RobotMode::QUADRUPED || gait_index == 0
            ? profile.default_gait : static_cast<GaitType>(gait_index);
        const int animation = style < 0 ? profile.anim_mode : style;
        const double animation_gain = mode == RobotMode::STANDARD || mode == RobotMode::CUSTOM
            ? 1.0 : profile.anim_factor;
        const double body_lift = profile.body_lift + (action == POSE ? pose[5] : 0.0);
        if (mode == RobotMode::QUADRUPED) {
            walk.apply_mode_quad_entry(profile.radius, profile.corner_angle, profile.elongation,
                                       body_lift, profile.step_lift, speed, animation_gain, animation, gait);
        } else {
            walk.apply_mode_smooth(profile.radius, profile.corner_angle, profile.elongation,
                                   body_lift, profile.step_lift, speed, animation_gain, animation, gait);
        }
        if (crab) walk.toggle_crab();
        return motion.release();
    } catch (...) {
        return nullptr;
    }
}

int chica_step(void* handle, double dt, double x, double y, double turn, int* frame) noexcept {
    try {
        auto& motion = *static_cast<Motion*>(handle);
        auto& walk = motion.walk;
        if (motion.action) {
            if (!motion.action_started && !walk.has_pending_transitions()) start_action(motion);
        } else if (x || y || turn) {
            motion.neutral_seconds = 0;
            // The WebUI's positive turn is left, the native turn convention is clockwise.
            walk.set_walk_input_rotation(x, y, -turn);
        } else {
            motion.neutral_seconds += dt;
            walk.clear_walk();
        }
        const int ticks = std::max(1, static_cast<int>(std::ceil(dt * 1000 / WalkEngine::UPDATE_RATE_MS)));
        for (int i = 0; i < ticks; ++i) walk.tick(dt / ticks);
        const auto state = walk.get_state();
        for (int leg = 0; leg < 6; ++leg) {
            const auto& angles = state.leg_angles[leg];
            if (!angles.valid) return -1;
            const double values[] = {angles.coxa, angles.femur, angles.tibia};
            for (int joint = 0; joint < 3; ++joint) {
                if (!std::isfinite(values[joint])) return -1;
                frame[leg * 3 + joint] = IKSolver::angle_to_pwm(leg, joint, values[joint]) - CENTER;
            }
        }
        const bool swinging = std::any_of(state.swing_active.begin(), state.swing_active.end(), [](bool active) { return active; });
        return walk.has_pending_transitions() || swinging ||
               (motion.action ? !motion.action_started : motion.neutral_seconds < 0.55);
    } catch (...) {
        return -1;
    }
}

void chica_destroy(void* handle) noexcept {
    delete static_cast<Motion*>(handle);
}

}
