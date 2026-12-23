#include "sensor_monitor.h"
#include <cassert>
#include <cmath>
#include <cstdio>
#include <atomic>

static constexpr double EPS = 0.01;

static void test_parse_valid() {
    SensorMonitor mon;
    SensorData d = mon.parse_status("|V=7.4|I=1.2|LEGS=101010|FLAGS=0|");

    assert(d.valid);
    assert(std::fabs(d.voltage - 7.4) < EPS);
    assert(std::fabs(d.current - 1.2) < EPS);
    assert(d.legs_contact[0] == true);
    assert(d.legs_contact[1] == false);
    assert(d.legs_contact[2] == true);
    assert(d.legs_contact[3] == false);
    assert(d.legs_contact[4] == true);
    assert(d.legs_contact[5] == false);
    assert(d.flags == 0);

    std::puts("  parse valid OK");
}

static void test_parse_empty() {
    SensorMonitor mon;
    SensorData d = mon.parse_status("");
    assert(!d.valid);

    d = mon.parse_status("garbage");
    assert(!d.valid);

    std::puts("  parse empty OK");
}

static void test_parse_partial() {
    SensorMonitor mon;
    SensorData d = mon.parse_status("|V=6.8|I=2.5|");
    assert(d.valid);
    assert(std::fabs(d.voltage - 6.8) < EPS);
    assert(std::fabs(d.current - 2.5) < EPS);

    std::puts("  parse partial OK");
}

static void test_no_alert_normal() {
    SensorMonitor mon;
    SensorData d = {7.4, 1.2, {}, 0, true};

    // Plusieurs updates sans problème
    for (int i = 0; i < 100; ++i) {
        mon.update(d, 0.1);
    }

    BatteryAlert alert = mon.current_alert();
    assert(alert.voltage_level == AlertLevel::NONE);
    assert(alert.current_level == AlertLevel::NONE);
    assert(!mon.should_shutdown());

    std::puts("  no alert normal OK");
}

static void test_voltage_warning() {
    SensorMonitor mon;
    SensorData d = {6.3, 1.0, {}, 0, true}; // Entre 6.0 et 6.4 = warning

    // Pas assez longtemps (< 2s)
    mon.update(d, 1.0);
    assert(mon.current_alert().voltage_level == AlertLevel::NONE);

    // Maintenant > 2s total -> WARNING (pas CRITICAL car > 6.0V)
    mon.update(d, 1.5);
    assert(mon.current_alert().voltage_level == AlertLevel::WARNING);

    std::puts("  voltage warning OK");
}

static void test_voltage_critical() {
    SensorMonitor mon;
    SensorData d = {5.8, 1.0, {}, 0, true}; // Sous 6.0V critique

    // Accumuler > 2s
    for (int i = 0; i < 25; ++i) {
        mon.update(d, 0.1);
    }

    assert(mon.current_alert().voltage_level == AlertLevel::CRITICAL);
    assert(mon.should_shutdown());

    std::puts("  voltage critical OK");
}

static void test_current_warning() {
    SensorMonitor mon;
    SensorData d = {7.4, 9.0, {}, 0, true}; // Au-dessus de 8A warning

    for (int i = 0; i < 25; ++i) {
        mon.update(d, 0.1);
    }

    assert(mon.current_alert().current_level == AlertLevel::WARNING);
    assert(!mon.should_shutdown());

    std::puts("  current warning OK");
}

static void test_current_critical() {
    SensorMonitor mon;
    SensorData d = {7.4, 11.0, {}, 0, true}; // Au-dessus de 10A critique

    for (int i = 0; i < 25; ++i) {
        mon.update(d, 0.1);
    }

    assert(mon.current_alert().current_level == AlertLevel::CRITICAL);
    assert(mon.should_shutdown());

    std::puts("  current critical OK");
}

static void test_alert_clears() {
    SensorMonitor mon;
    SensorData low = {5.8, 1.0, {}, 0, true};
    SensorData ok  = {7.4, 1.0, {}, 0, true};

    // Déclencher une alerte
    for (int i = 0; i < 25; ++i) {
        mon.update(low, 0.1);
    }
    assert(mon.should_shutdown());

    // Revenir à la normale
    for (int i = 0; i < 10; ++i) {
        mon.update(ok, 0.1);
    }
    assert(!mon.should_shutdown());

    std::puts("  alert clears OK");
}

static void test_alert_callback() {
    SensorMonitor mon;
    std::atomic<int> callback_count{0};

    mon.set_alert_callback([&](const BatteryAlert&) {
        callback_count++;
    });

    SensorData d = {5.8, 1.0, {}, 0, true};
    for (int i = 0; i < 25; ++i) {
        mon.update(d, 0.1);
    }

    // Le callback doit avoir été appelé au moins une fois
    assert(callback_count.load() > 0);

    std::puts("  alert callback OK");
}

int main() {
    std::puts("=== Test SensorMonitor ===");
    test_parse_valid();
    test_parse_empty();
    test_parse_partial();
    test_no_alert_normal();
    test_voltage_warning();
    test_voltage_critical();
    test_current_warning();
    test_current_critical();
    test_alert_clears();
    test_alert_callback();
    std::puts("=== Tous les tests SensorMonitor passent ===");
    return 0;
}
