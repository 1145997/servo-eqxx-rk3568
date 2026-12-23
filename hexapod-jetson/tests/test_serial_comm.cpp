#include "serial_comm.h"
#include <cassert>
#include <cstdio>

static void test_initial_state() {
    SerialComm comm;
    assert(!comm.is_open());
    assert(comm.port_name().empty());
    std::puts("  initial state OK");
}

static void test_open_invalid_port() {
    SerialComm comm;
    bool ok = comm.open("/dev/ttyINVALID_PORT_XXXXX", 115200);
    assert(!ok);
    assert(!comm.is_open());
    std::puts("  open invalid port OK");
}

static void test_send_without_open() {
    SerialComm comm;
    assert(!comm.send("test"));
    std::puts("  send without open OK");
}

static void test_send_servo_wrong_count() {
    SerialComm comm;
    std::vector<int> bad_count = {1500, 1500};
    assert(!comm.send_servo_positions(bad_count));
    std::puts("  send_servo wrong count OK");
}

static void test_read_without_open() {
    SerialComm comm;
    std::string line = comm.read_line(100);
    assert(line.empty());
    std::puts("  read without open OK");
}

static void test_close_idempotent() {
    SerialComm comm;
    comm.close();
    comm.close();
    assert(!comm.is_open());
    std::puts("  close idempotent OK");
}

int main() {
    std::puts("=== Test SerialComm ===");
    test_initial_state();
    test_open_invalid_port();
    test_send_without_open();
    test_send_servo_wrong_count();
    test_read_without_open();
    test_close_idempotent();
    std::puts("=== Tous les tests SerialComm passent ===");
    return 0;
}
