// Tests du failsafe moteur (PLAN_DEPORT_VIDEO étape 1) :
//   1. déconnexion TCP du client qui pilotait → walkclear (+setclear) ;
//   2. watchdog de fraîcheur, armé UNIQUEMENT pour les clients qui s'annoncent
//      par battements "beat" — piège 2.6 : les clients historiques dédupliquent
//      (stick à fond = plus aucun paquet), un watchdog non gaté les couperait
//      précisément en ligne droite.
//
// Intégration réelle : TCPServer + WalkEngine + CommandParser câblés comme
// dans main.cpp, clients = vrais sockets localhost, boucle 142Hz active
// (serial nullptr = simulation).

#include "tcp_server.h"
#include "walk_engine.h"
#include "mode_manager.h"
#include "command_parser.h"

#include <cassert>
#include <cstdio>
#include <cmath>
#include <string>
#include <chrono>
#include <thread>

#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <unistd.h>

static const int TEST_PORT = 19900; // distinct de test_tcp_server (19876+)

static void sleep_ms(int ms) {
    std::this_thread::sleep_for(std::chrono::milliseconds(ms));
}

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

static void send_line(int fd, const std::string& line) {
    std::string data = line + "\n";
    ::send(fd, data.c_str(), data.size(), MSG_NOSIGNAL);
}

// Câblage identique à main.cpp : parse → beat / pilote → dispatch.
static void wire(TCPServer& tcp, WalkEngine& walk, ModeManager& modes) {
    tcp.set_command_callback([&](const std::string& command, int client_id) {
        ParsedCommand cmd = CommandParser::parse(command);
        if (cmd.type == ParsedCommand::UNKNOWN) return;
        if (cmd.type == ParsedCommand::BEAT) {
            walk.note_pilot_beat(client_id);
            return;
        }
        if (CommandParser::is_pilot_input(cmd.type)) {
            walk.note_pilot_command(client_id);
        }
        CommandParser::dispatch(cmd, walk, modes, nullptr);
    });
    tcp.set_disconnect_callback([&](int client_id) {
        walk.note_client_disconnect(client_id);
    });
}

static double walk_y(WalkEngine& walk) {
    return walk.current_inputs().walk_y;
}

// Attend que input_.y atteigne `expect` avant timeout_ms.
static bool wait_walk_y(WalkEngine& walk, double expect, int timeout_ms) {
    auto deadline = std::chrono::steady_clock::now()
                  + std::chrono::milliseconds(timeout_ms);
    while (std::chrono::steady_clock::now() < deadline) {
        if (std::fabs(walk_y(walk) - expect) < 1e-6) return true;
        sleep_ms(10);
    }
    return false;
}

// 2.5 du plan : tuer le client qui pilotait en pleine marche → l'entrée du
// moteur retombe à zéro (mécanisme déconnexion, valable pour TOUS les clients,
// anciens comme nouveaux).
static void test_deconnexion_pilote(int port) {
    WalkEngine walk;
    ModeManager modes;
    TCPServer tcp;
    wire(tcp, walk, modes);
    assert(tcp.start(port));
    walk.start(nullptr);
    sleep_ms(50);

    int pilote = connect_client(port);
    assert(pilote >= 0);
    send_line(pilote, "walk1:0.0,1.0");
    assert(wait_walk_y(walk, 1.0, 1000));

    ::close(pilote); // mort du client en pleine marche
    assert(wait_walk_y(walk, 0.0, 1000));

    walk.stop();
    tcp.stop();
    std::puts("  deconnexion pilote → walkclear OK");
}

// Piège 2.6 : client "ancien style" (gamepad.py, GUI — déduplication : stick
// à fond = valeur écrêtée stable = plus aucun paquet). 5 s de silence total,
// connexion ouverte → il ne doit PAS être coupé.
static void test_ancien_style_stick_a_fond_5s(int port) {
    WalkEngine walk;
    ModeManager modes;
    TCPServer tcp;
    wire(tcp, walk, modes);
    assert(tcp.start(port));
    walk.start(nullptr);
    sleep_ms(50);

    int pilote = connect_client(port);
    assert(pilote >= 0);
    send_line(pilote, "walk1:0.0,1.0");
    assert(wait_walk_y(walk, 1.0, 1000));

    for (int i = 0; i < 10; ++i) {
        sleep_ms(500);
        assert(std::fabs(walk_y(walk) - 1.0) < 1e-6);
    }

    ::close(pilote);
    walk.stop();
    tcp.stop();
    std::puts("  ancien style stick a fond 5 s : pas coupe OK");
}

// Watchdog de fraîcheur : client annoncé (battements 5 Hz) qui devient
// silencieux SANS fermer la connexion (la perte réseau que TCP ne voit pas)
// → coupé après PILOT_TIMEOUT_MS. Tant qu'il bat : jamais coupé.
static void test_watchdog_fraicheur(int port) {
    WalkEngine walk;
    ModeManager modes;
    TCPServer tcp;
    wire(tcp, walk, modes);
    assert(tcp.start(port));
    walk.start(nullptr);
    sleep_ms(50);

    int pilote = connect_client(port);
    assert(pilote >= 0);
    send_line(pilote, "beat");           // s'annonce
    send_line(pilote, "walk1:0.0,1.0");  // devient pilote
    assert(wait_walk_y(walk, 1.0, 1000));

    // Battements à 5 Hz pendant ~1,2 s : aucun faux positif
    for (int i = 0; i < 6; ++i) {
        sleep_ms(200);
        send_line(pilote, "beat");
        assert(std::fabs(walk_y(walk) - 1.0) < 1e-6);
    }

    // Silence radio, socket toujours ouvert. Pas coupé avant le timeout…
    sleep_ms(300);
    assert(std::fabs(walk_y(walk) - 1.0) < 1e-6);
    // …mais coupé après PILOT_TIMEOUT_MS.
    assert(wait_walk_y(walk, 0.0,
        static_cast<int>(WalkEngine::PILOT_TIMEOUT_MS) + 1000));

    ::close(pilote);
    walk.stop();
    tcp.stop();
    std::puts("  watchdog fraicheur (battements puis silence) OK");
}

// Règle §9 du plan : plusieurs clients connectés → seule la déconnexion de
// CELUI QUI PILOTAIT coupe. Un spectateur qui part ne coupe rien, et le
// pilotage suit le dernier émetteur de mouvement (handover).
static void test_multi_clients(int port) {
    WalkEngine walk;
    ModeManager modes;
    TCPServer tcp;
    wire(tcp, walk, modes);
    assert(tcp.start(port));
    walk.start(nullptr);
    sleep_ms(50);

    int a = connect_client(port); // pilote
    int b = connect_client(port); // spectateur (télémétrie)
    assert(a >= 0 && b >= 0);
    send_line(a, "walk1:0.0,1.0");
    assert(wait_walk_y(walk, 1.0, 1000));

    ::close(b); // le spectateur part : rien ne doit bouger
    sleep_ms(400);
    assert(std::fabs(walk_y(walk) - 1.0) < 1e-6);

    // Handover : c reprend le pilotage, puis a (ex-pilote) se déconnecte → rien
    int c = connect_client(port);
    assert(c >= 0);
    send_line(c, "walk1:0.0,0.5");
    assert(wait_walk_y(walk, 0.5, 1000));
    ::close(a);
    sleep_ms(400);
    assert(std::fabs(walk_y(walk) - 0.5) < 1e-6);

    // Le pilote courant (c) se déconnecte → walkclear
    ::close(c);
    assert(wait_walk_y(walk, 0.0, 1000));

    walk.stop();
    tcp.stop();
    std::puts("  multi-clients (regle §9 : couper sur le pilote) OK");
}

// Les battements d'un client NON-pilote n'arment rien : un pilote ancien
// style reste protégé du watchdog même si un autre client bat puis se tait.
static void test_beat_non_pilote_ignore(int port) {
    WalkEngine walk;
    ModeManager modes;
    TCPServer tcp;
    wire(tcp, walk, modes);
    assert(tcp.start(port));
    walk.start(nullptr);
    sleep_ms(50);

    int a = connect_client(port); // pilote ancien style
    int b = connect_client(port); // client qui bat
    assert(a >= 0 && b >= 0);
    send_line(a, "walk1:0.0,1.0");
    assert(wait_walk_y(walk, 1.0, 1000));

    for (int i = 0; i < 3; ++i) {
        send_line(b, "beat");
        sleep_ms(100);
    }
    // b se tait, bien plus longtemps que le timeout : a ne doit pas être coupé
    sleep_ms(static_cast<int>(WalkEngine::PILOT_TIMEOUT_MS) + 400);
    assert(std::fabs(walk_y(walk) - 1.0) < 1e-6);

    ::close(a);
    ::close(b);
    walk.stop();
    tcp.stop();
    std::puts("  beat d'un non-pilote ignore OK");
}

int main() {
    std::puts("=== Test Failsafe (PLAN_DEPORT_VIDEO étape 1) ===");
    test_deconnexion_pilote(TEST_PORT);
    test_ancien_style_stick_a_fond_5s(TEST_PORT + 1);
    test_watchdog_fraicheur(TEST_PORT + 2);
    test_multi_clients(TEST_PORT + 3);
    test_beat_non_pilote_ignore(TEST_PORT + 4);
    std::puts("=== Tous les tests Failsafe passent ===");
    return 0;
}
