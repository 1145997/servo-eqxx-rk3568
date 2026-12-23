#include "tcp_server.h"
#include <cassert>
#include <cstdio>
#include <cstring>
#include <string>
#include <chrono>
#include <thread>
#include <atomic>

#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <unistd.h>

static const int TEST_PORT = 19876; // Port haut pour éviter les conflits

// Helper : connecter un client TCP
static int connect_client(int port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;

    struct sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    inet_pton(AF_INET, "127.0.0.1", &addr.sin_addr);

    if (connect(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0) {
        ::close(fd);
        return -1;
    }
    return fd;
}

// Helper : lire une ligne
static std::string read_line_from(int fd, int timeout_ms = 1000) {
    std::string result;
    char c;
    auto deadline = std::chrono::steady_clock::now()
                  + std::chrono::milliseconds(timeout_ms);

    while (std::chrono::steady_clock::now() < deadline) {
        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(fd, &fds);
        struct timeval tv = {0, 50000}; // 50ms
        if (select(fd + 1, &fds, nullptr, nullptr, &tv) > 0) {
            if (recv(fd, &c, 1, 0) == 1) {
                if (c == '\n') return result;
                if (c != '\r') result += c;
            }
        }
    }
    return result;
}

static void test_start_stop() {
    TCPServer server;
    assert(!server.is_running());

    bool ok = server.start(TEST_PORT);
    assert(ok);
    assert(server.is_running());

    server.stop();
    assert(!server.is_running());

    std::puts("  start/stop OK");
}

static void test_client_connect_handshake() {
    TCPServer server;
    server.start(TEST_PORT + 1);

    std::this_thread::sleep_for(std::chrono::milliseconds(50));

    int client = connect_client(TEST_PORT + 1);
    assert(client >= 0);

    // Le serveur doit envoyer "ack"
    std::string handshake = read_line_from(client);
    assert(handshake == "ack");

    ::close(client);
    server.stop();

    std::puts("  client connect handshake OK");
}

static void test_receive_command() {
    TCPServer server;
    std::atomic<bool> received{false};
    std::string received_cmd;

    server.set_command_callback([&](const std::string& cmd, int) {
        received_cmd = cmd;
        received.store(true);
    });

    server.start(TEST_PORT + 2);
    std::this_thread::sleep_for(std::chrono::milliseconds(50));

    int client = connect_client(TEST_PORT + 2);
    assert(client >= 0);
    read_line_from(client); // consommer "ack"

    // Envoyer une commande
    std::string cmd = "walk1:0.5,0.3\n";
    ::send(client, cmd.c_str(), cmd.size(), 0);

    // Attendre la réception
    for (int i = 0; i < 50 && !received.load(); ++i) {
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }

    assert(received.load());
    assert(received_cmd == "walk1:0.5,0.3");

    ::close(client);
    server.stop();

    std::puts("  receive command OK");
}

static void test_send_to_client() {
    TCPServer server;
    server.start(TEST_PORT + 3);
    std::this_thread::sleep_for(std::chrono::milliseconds(50));

    int client = connect_client(TEST_PORT + 3);
    assert(client >= 0);
    read_line_from(client); // consommer "ack"

    std::this_thread::sleep_for(std::chrono::milliseconds(50));

    // Le serveur envoie un message
    bool sent = server.send_to_client("ready:1");
    assert(sent);

    std::string response = read_line_from(client);
    assert(response == "ready:1");

    ::close(client);
    server.stop();

    std::puts("  send to client OK");
}

static void test_multiple_commands() {
    TCPServer server;
    std::vector<std::string> commands;
    std::mutex cmd_mutex;

    server.set_command_callback([&](const std::string& cmd, int) {
        std::lock_guard<std::mutex> lock(cmd_mutex);
        commands.push_back(cmd);
    });

    server.start(TEST_PORT + 4);
    std::this_thread::sleep_for(std::chrono::milliseconds(50));

    int client = connect_client(TEST_PORT + 4);
    assert(client >= 0);
    read_line_from(client);

    // Envoyer plusieurs commandes d'un coup
    std::string batch = "walk1:1.0,0.0\nsetzu:50\ntorque\n";
    ::send(client, batch.c_str(), batch.size(), 0);

    std::this_thread::sleep_for(std::chrono::milliseconds(100));

    {
        std::lock_guard<std::mutex> lock(cmd_mutex);
        assert(commands.size() == 3);
        assert(commands[0] == "walk1:1.0,0.0");
        assert(commands[1] == "setzu:50");
        assert(commands[2] == "torque");
    }

    ::close(client);
    server.stop();

    std::puts("  multiple commands OK");
}

static void test_no_client_send() {
    TCPServer server;
    server.start(TEST_PORT + 5);
    std::this_thread::sleep_for(std::chrono::milliseconds(50));

    // Envoyer sans client connecté
    bool sent = server.send_to_client("test");
    assert(!sent);

    server.stop();

    std::puts("  no client send OK");
}

// Failsafe étape 1 : les commandes portent l'id de leur client (distinct par
// connexion), et la déconnexion notifie le bon id.
static void test_client_ids_and_disconnect() {
    TCPServer server;
    std::atomic<int> last_cmd_client{-1};
    std::atomic<int> last_disconnected{-1};

    server.set_command_callback([&](const std::string&, int client_id) {
        last_cmd_client.store(client_id);
    });
    server.set_disconnect_callback([&](int client_id) {
        last_disconnected.store(client_id);
    });

    server.start(TEST_PORT + 6);
    std::this_thread::sleep_for(std::chrono::milliseconds(50));

    int c1 = connect_client(TEST_PORT + 6);
    assert(c1 >= 0);
    read_line_from(c1); // ack
    int c2 = connect_client(TEST_PORT + 6);
    assert(c2 >= 0);
    read_line_from(c2); // ack

    // Identifier chaque connexion par une commande
    std::string cmd = "beep\n";
    ::send(c1, cmd.c_str(), cmd.size(), 0);
    for (int i = 0; i < 50 && last_cmd_client.load() < 0; ++i)
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    int id1 = last_cmd_client.load();
    assert(id1 >= 0);

    last_cmd_client.store(-1);
    ::send(c2, cmd.c_str(), cmd.size(), 0);
    for (int i = 0; i < 50 && last_cmd_client.load() < 0; ++i)
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    int id2 = last_cmd_client.load();
    assert(id2 >= 0);
    assert(id1 != id2);

    // La déconnexion de c2 notifie id2 (et pas id1)
    ::close(c2);
    for (int i = 0; i < 50 && last_disconnected.load() < 0; ++i)
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    assert(last_disconnected.load() == id2);

    ::close(c1);
    server.stop();

    std::puts("  client ids + disconnect callback OK");
}

int main() {
    std::puts("=== Test TCPServer ===");
    test_start_stop();
    test_client_connect_handshake();
    test_receive_command();
    test_send_to_client();
    test_multiple_commands();
    test_no_client_send();
    test_client_ids_and_disconnect();
    std::puts("=== Tous les tests TCPServer passent ===");
    return 0;
}
