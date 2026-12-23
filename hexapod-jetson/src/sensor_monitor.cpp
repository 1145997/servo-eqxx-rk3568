#include "sensor_monitor.h"
#include <cstring>
#include <cstdlib>
#include <cstdio>
#include <sstream>

SensorMonitor::SensorMonitor()
    : last_data_{0.0, 0.0, {}, 0, false}
    , alert_{AlertLevel::NONE, AlertLevel::NONE, 0.0, 0.0}
    , voltage_warning_timer_(0.0)
    , voltage_critical_timer_(0.0)
    , current_warning_timer_(0.0)
    , current_critical_timer_(0.0)
{}

SensorData SensorMonitor::parse_status(const std::string& line) const {
    SensorData data = {0.0, 0.0, {}, 0, false};

    // Format: |V=7.4|I=1.2|LEGS=101010|FLAGS=0|
    if (line.empty() || line[0] != '|') return data;

    // Parser chaque champ |KEY=VALUE|
    size_t pos = 0;
    while (pos < line.size()) {
        size_t pipe = line.find('|', pos + 1);
        if (pipe == std::string::npos) break;

        std::string field = line.substr(pos + 1, pipe - pos - 1);
        pos = pipe;

        size_t eq = field.find('=');
        if (eq == std::string::npos) continue;

        std::string key = field.substr(0, eq);
        std::string val = field.substr(eq + 1);

        if (key == "V") {
            data.voltage = std::atof(val.c_str());
        } else if (key == "I") {
            data.current = std::atof(val.c_str());
        } else if (key == "LEGS") {
            for (int i = 0; i < 6 && i < static_cast<int>(val.size()); ++i) {
                data.legs_contact[i] = (val[i] == '1');
            }
        } else if (key == "FLAGS") {
            data.flags = static_cast<uint32_t>(std::strtoul(val.c_str(), nullptr, 0));
        }
    }

    data.valid = true;
    return data;
}

void SensorMonitor::update(const SensorData& data, double dt) {
    std::lock_guard<std::mutex> lock(mutex_);
    last_data_ = data;
    check_alerts(data, dt);
}

SensorData SensorMonitor::last_data() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return last_data_;
}

BatteryAlert SensorMonitor::current_alert() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return alert_;
}

void SensorMonitor::set_alert_callback(AlertCallback cb) {
    std::lock_guard<std::mutex> lock(mutex_);
    alert_callback_ = std::move(cb);
}

bool SensorMonitor::should_shutdown() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return alert_.voltage_level == AlertLevel::CRITICAL ||
           alert_.current_level == AlertLevel::CRITICAL;
}

void SensorMonitor::check_alerts(const SensorData& data, double dt) {
    if (!data.valid) return;

    BatteryAlert prev = alert_;

    // --- Tension ---
    if (data.voltage > 0.0 && data.voltage < VOLTAGE_CRITICAL) {
        voltage_critical_timer_ += dt;
        voltage_warning_timer_ += dt;
    } else if (data.voltage > 0.0 && data.voltage < VOLTAGE_WARNING) {
        voltage_critical_timer_ = 0.0;
        voltage_warning_timer_ += dt;
    } else {
        voltage_critical_timer_ = 0.0;
        voltage_warning_timer_ = 0.0;
    }

    if (voltage_critical_timer_ >= ALERT_DURATION) {
        alert_.voltage_level = AlertLevel::CRITICAL;
    } else if (voltage_warning_timer_ >= ALERT_DURATION) {
        alert_.voltage_level = AlertLevel::WARNING;
    } else {
        alert_.voltage_level = AlertLevel::NONE;
    }

    // --- Courant ---
    if (data.current > CURRENT_CRITICAL) {
        current_critical_timer_ += dt;
        current_warning_timer_ += dt;
    } else if (data.current > CURRENT_WARNING) {
        current_critical_timer_ = 0.0;
        current_warning_timer_ += dt;
    } else {
        current_critical_timer_ = 0.0;
        current_warning_timer_ = 0.0;
    }

    if (current_critical_timer_ >= ALERT_DURATION) {
        alert_.current_level = AlertLevel::CRITICAL;
    } else if (current_warning_timer_ >= ALERT_DURATION) {
        alert_.current_level = AlertLevel::WARNING;
    } else {
        alert_.current_level = AlertLevel::NONE;
    }

    alert_.voltage = data.voltage;
    alert_.current = data.current;

    // Notifier si le niveau a changé
    if ((alert_.voltage_level != prev.voltage_level ||
         alert_.current_level != prev.current_level) && alert_callback_) {
        alert_callback_(alert_);
    }
}
