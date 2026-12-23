#pragma once

#include "serial_comm.h"
#include <string>
#include <functional>
#include <atomic>
#include <mutex>

// Données capteurs parsées depuis le Servo2040
struct SensorData {
    double voltage;      // Tension batterie (V)
    double current;      // Courant (A)
    bool legs_contact[6]; // Capteurs touch par patte
    uint32_t flags;      // Flags divers
    bool valid;          // Données valides
};

// Niveaux d'alerte
enum class AlertLevel {
    NONE,
    WARNING,
    CRITICAL
};

struct BatteryAlert {
    AlertLevel voltage_level;
    AlertLevel current_level;
    double voltage;
    double current;
};

class SensorMonitor {
public:
    // Seuils depuis CLAUDE.md
    static constexpr double VOLTAGE_WARNING  = 6.4;  // V
    static constexpr double VOLTAGE_CRITICAL = 6.0;  // V
    static constexpr double CURRENT_WARNING  = 8.0;  // A
    static constexpr double CURRENT_CRITICAL = 10.0; // A
    static constexpr double ALERT_DURATION   = 2.0;  // secondes

    using AlertCallback = std::function<void(const BatteryAlert&)>;

    SensorMonitor();

    // Parser une ligne de status du Servo2040
    // Format: |V=7.4|I=1.2|LEGS=...|FLAGS=...|
    SensorData parse_status(const std::string& line) const;

    // Mettre à jour avec de nouvelles données (appeler périodiquement)
    void update(const SensorData& data, double dt);

    // Dernières données
    SensorData last_data() const;
    BatteryAlert current_alert() const;

    // Callback d'alerte
    void set_alert_callback(AlertCallback cb);

    // Vérifier si on doit couper (tension critique prolongée)
    bool should_shutdown() const;

private:
    mutable std::mutex mutex_;
    SensorData last_data_;
    BatteryAlert alert_;
    AlertCallback alert_callback_;

    // Timers pour durée des alertes
    double voltage_warning_timer_;
    double voltage_critical_timer_;
    double current_warning_timer_;
    double current_critical_timer_;

    void check_alerts(const SensorData& data, double dt);
};
