#include "vec3d.h"
#include "serial_comm.h"
#include "ik_solver.h"
#include "gait_engine.h"
#include "walk_engine.h"
#include "mode_manager.h"
#include "tcp_server.h"
#include "sensor_monitor.h"
#include "command_parser.h"

#include <csignal>
#include <cstdio>
#include <atomic>
#include <chrono>
#include <thread>

static std::atomic<bool> g_running{true};

static void signal_handler(int) {
    g_running = false;
}

static void print_banner() {
    std::puts("╔══════════════════════════════════════╗");
    std::puts("║   Hexapod Controller — Jetson Orin   ║");
    std::puts("║   MakeYourPet C/C++ Engine            ║");
    std::puts("╚══════════════════════════════════════╝");
}

int main(int argc, char* argv[]) {
    // Sous systemd, stdout est un pipe → stdio bufferise par blocs de 4-8 Ko et
    // les logs n'atteignent le journal qu'au flush (constaté : des heures de
    // [STATUS] déversées d'un coup au shutdown). Line-buffered = comportement
    // terminal, `journalctl -f` redevient utilisable — indispensable pour
    // observer les coupures [FAILSAFE] pendant un essai robot.
    setvbuf(stdout, nullptr, _IOLBF, 0);

    print_banner();

    // Gestion signaux pour arrêt propre
    std::signal(SIGINT, signal_handler);
    std::signal(SIGTERM, signal_handler);

    // --- Configuration ---
    const char* serial_port = "/dev/servo2040";
    int tcp_port = 8888;

    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        if (arg == "--port" && i + 1 < argc) {
            serial_port = argv[++i];
        } else if (arg == "--tcp" && i + 1 < argc) {
            tcp_port = std::atoi(argv[++i]);
        } else if (arg == "--help") {
            std::printf("Usage: %s [options]\n", argv[0]);
            std::puts("  --port <device>  Port série (défaut: /dev/ttyACM0)");
            std::puts("  --tcp <port>     Port TCP (défaut: 8888)");
            return 0;
        }
    }

    // --- Chargement de la calibration servo (servo_calibration.json) ---
    // Source de vérité partagée avec le panel Config de la GUI : éditer la calib
    // dans la GUI → Sauvegarder → `systemctl restart hexapod` applique les
    // nouvelles valeurs SANS recompiler. Doit précéder la construction du
    // WalkEngine, dont le constructeur lit SERVO_CALIB (compute_stand_pulses →
    // solve_all). Chemin relatif : résolu via WorkingDirectory du service systemd
    // (= racine projet). Fallback sur la calib compilée si le fichier manque.
    if (IKSolver::load_calibration()) {
        std::puts("[CALIB] servo_calibration.json chargé");
    } else {
        std::puts("[CALIB] servo_calibration.json absent/illisible — calibration par défaut (compilée)");
    }

    // --- Modules ---
    SerialComm serial;
    WalkEngine walk;
    ModeManager modes;
    TCPServer tcp;
    SensorMonitor sensors;

    // --- Connexion série Servo2040 ---
    std::printf("[SERIAL] Connexion à %s...\n", serial_port);
    if (serial.open(serial_port)) {
        std::printf("[SERIAL] Servo2040 connecté sur %s\n", serial_port);
    } else {
        std::puts("[SERIAL] Servo2040 non connecté — mode simulation");
    }

    // Note: pas de start_reading() — le firmware Servo2040 ne renvoie pas
    // de status texte spontanement. Les capteurs sont lus par polling binaire
    // (GET 0xC7) dans la boucle principale.

    // --- Alertes batterie (log console uniquement, pas d'action automatique) ---
    sensors.set_alert_callback([&](const BatteryAlert& alert) {
        if (alert.voltage_level == AlertLevel::CRITICAL) {
            std::printf("[ALERTE] Tension critique : %.1fV\n", alert.voltage);
        } else if (alert.voltage_level == AlertLevel::WARNING) {
            std::printf("[ALERTE] Tension basse : %.1fV\n", alert.voltage);
        }
        if (alert.current_level == AlertLevel::CRITICAL) {
            std::printf("[ALERTE] Courant critique : %.1fA\n", alert.current);
        } else if (alert.current_level == AlertLevel::WARNING) {
            std::printf("[ALERTE] Courant élevé : %.1fA\n", alert.current);
        }
    });

    // --- Serveur TCP ---
    // Failsafe étape 1 (PLAN_DEPORT_VIDEO) : la déconnexion du client qui
    // pilotait → walkclear + setclear (2.5). Les autres clients ne coupent rien.
    tcp.set_disconnect_callback([&](int client_id) {
        walk.note_client_disconnect(client_id);
    });

    tcp.set_command_callback([&](const std::string& command, int client_id) {
        // Commandes directes relay (depuis servo test widget et Exit GUI).
        // set_torque_state() gere a la fois le relay ET le flag interne
        // walk.torque_on_ pour que TORQUE=X dans la telemetrie reste coherent.
        if (command == "torque_on") {
            walk.set_torque_state(true);
            std::printf("[ACTION] relay ON (direct)\n");
            tcp.send_to_client("ready:1");
            return;
        }
        if (command == "torque_off") {
            walk.set_torque_state(false);
            walk.stop_sending();  // arrete aussi l'envoi SET 142Hz
            std::printf("[ACTION] relay OFF (direct)\n");
            tcp.send_to_client("ready:1");
            return;
        }
        if (command == "reloadcalib") {
            // Hot-reload de la calibration servo sans restart (meme loader que
            // le boot-load plus bas). Permet le tuning iteratif depuis le panel
            // Config sans couper le robot.
            bool ok = walk.reload_calibration();
            std::printf("[CALIB] reload %s\n",
                        ok ? "OK (servo_calibration.json)"
                           : "echec — fichier absent/illisible, defauts conserves");
            tcp.send_to_client("ready:1");
            return;
        }

        ParsedCommand cmd = CommandParser::parse(command);

        if (cmd.type == ParsedCommand::UNKNOWN) {
            std::printf("[TCP] Commande inconnue : %s\n", command.c_str());
            return;
        }

        // Battement pilote (failsafe étape 1) : rafraîchit la fraîcheur du
        // pilote annoncé. Pas de ready:1 (trafic 5-50 Hz, comme raw_pwm).
        if (cmd.type == ParsedCommand::BEAT) {
            walk.note_pilot_beat(client_id);
            return;
        }

        // Raw PWM : envoi direct au Servo2040
        if (cmd.type == ParsedCommand::RAW_PWM) {
            std::vector<int> pulses(cmd.pwm, cmd.pwm + 18);
            serial.send_servo_positions(pulses);
            return; // Pas de ready:1 (trop fréquent)
        }

        // Failsafe : une commande de mouvement fait de ce client le pilote.
        if (CommandParser::is_pilot_input(cmd.type)) {
            walk.note_pilot_command(client_id);
        }

        CommandParser::dispatch(cmd, walk, modes, [&](const std::string& action) {
            if (action == "torque") {
                // Toggle torque → relay
                serial.send_relay(walk.is_torque_on());
                std::printf("[ACTION] torque %s\n",
                            walk.is_torque_on() ? "ON" : "OFF");
            } else if (action == "calibpos" || action == "calibrate" ||
                       action == "beep" || action == "reboot") {
                serial.send(action);
                std::printf("[ACTION] %s → Servo2040\n", action.c_str());
            } else if (action == "raw_pwm") {
                // Déjà géré au-dessus
            } else {
                std::printf("[ACTION] %s\n", action.c_str());
            }

            // Broadcast EVENT aux clients GUI pour feedback visuel "flash"
            // sur les boutons d'actions ponctuelles. Stand/sit/home sont
            // deja syncs via STANCE=, torque via TORQUE= -- on ne les
            // re-broadcast pas. raw_pwm est interne, pas un trigger user.
            if (action != "raw_pwm" && action != "torque" &&
                action != "stand" && action != "sit") {
                char evbuf[64];
                std::snprintf(evbuf, sizeof(evbuf), "|EVENT=%s|", action.c_str());
                tcp.send_to_client(evbuf);
            }
        });

        // Flow control
        tcp.send_to_client("ready:1");
    });

    std::printf("[TCP] Démarrage serveur sur port %d...\n", tcp_port);
    if (!tcp.start(tcp_port)) {
        std::puts("[TCP] Échec du démarrage du serveur TCP");
        return 1;
    }

    // --- Démarrage du Walk Engine ---
    std::puts("[WALK] Démarrage heartbeat 142Hz (SET + GET rotatif)...");
    modes.set_mode(RobotMode::STANDARD);
    modes.apply_to(walk);
    walk.start(serial.is_open() ? &serial : nullptr);

    // Aligner l'etat physique du relay avec l'etat logiciel initial (torque_on_=false).
    // Sinon un redemarrage du service avec relay encore ON physiquement (ex: kill -9
    // precedent sans cleanup) laisse la GUI afficher Torque OFF alors que le relay
    // est ON, et le premier click Torque semble ne rien faire (il eteint en fait).
    if (serial.is_open()) {
        walk.set_torque_state(false);
    }

    // --- Télémétrie périodique ---
    std::puts("[OK] Hexapod prêt — en attente de commandes");
    std::printf("[OK] TCP %d | Série %s | Mode %s\n",
        tcp_port,
        serial.is_open() ? "connecté" : "simulation",
        ModeManager::mode_name(modes.current_mode()).c_str());

    // --- Thread de broadcast télémétrie TCP ---
    // Le walk engine alimente un cache SensorSnapshot via GET rotatif dans son
    // propre thread (meme mutex serie que les SET). Ici on se contente de
    // relayer le cache au(x) client(s) TCP a 10Hz — aucune IO serie.
    std::thread telemetry_thread;
    if (serial.is_open()) {
        telemetry_thread = std::thread([&]() {
            while (g_running) {
                SensorSnapshot snap = walk.get_latest_sensors();

                char touch_str[7] = "000000";
                for (int i = 0; i < 6; ++i)
                    touch_str[i] = snap.touch[i] ? '1' : '0';

                std::string servo_csv;
                if (snap.valid) {
                    for (int i = 0; i < 18; ++i) {
                        if (i > 0) servo_csv += ',';
                        servo_csv += std::to_string(snap.servo_positions[i]);
                    }
                }

                if (snap.valid) {
                    SensorData sd;
                    sd.voltage = snap.voltage;
                    sd.current = snap.current;
                    for (int i = 0; i < 6; ++i) sd.legs_contact[i] = snap.touch[i];
                    sd.flags = 0;
                    sd.valid = true;
                    sensors.update(sd, 0.1);
                }

                const int torque_flag = walk.is_torque_on() ? 1 : 0;
                const std::string mode_name = ModeManager::mode_name(modes.current_mode());
                const std::string gait_name = GaitEngine::gait_name(walk.gait_engine().current_gait());
                const char* stance = WalkEngine::stance_name(walk.current_stance());
                const auto in = walk.current_inputs();
                char buf[512];
                if (!servo_csv.empty()) {
                    std::snprintf(buf, sizeof(buf),
                        "|V=%.2f|I=%.2f|TOUCH=%s|SERVO=%s|TORQUE=%d|MODE=%s|GAIT=%s|STANCE=%s"
                        "|INPUT=%.3f,%.3f,%.3f,%.3f,%.3f|FLAGS=0|",
                        snap.voltage, snap.current, touch_str, servo_csv.c_str(),
                        torque_flag, mode_name.c_str(), gait_name.c_str(), stance,
                        in.walk_x, in.walk_y, in.walk_rot, in.body_yaw, in.body_pitch);
                } else {
                    std::snprintf(buf, sizeof(buf),
                        "|V=%.2f|I=%.2f|TOUCH=%s|TORQUE=%d|MODE=%s|GAIT=%s|STANCE=%s"
                        "|INPUT=%.3f,%.3f,%.3f,%.3f,%.3f|FLAGS=0|",
                        snap.voltage, snap.current, touch_str,
                        torque_flag, mode_name.c_str(), gait_name.c_str(), stance,
                        in.walk_x, in.walk_y, in.walk_rot, in.body_yaw, in.body_pitch);
                }
                tcp.send_to_client(buf);

                std::this_thread::sleep_for(std::chrono::milliseconds(100));
            }
        });
        std::puts("[SENSORS] Thread télémétrie TCP démarré (cache heartbeat)");
    }

    auto last_status = std::chrono::steady_clock::now();

    while (g_running) {
        std::this_thread::sleep_for(std::chrono::milliseconds(500));

        // Alerte batterie (affichage seul, pas d'action auto)
        // Note: le shutdown auto est desactive — V/I sont purement indicatifs

        // Status périodique console (toutes les 5 secondes)
        auto now = std::chrono::steady_clock::now();
        if (std::chrono::duration_cast<std::chrono::seconds>(now - last_status).count() >= 5) {
            last_status = now;

            WalkState state = walk.get_state();
            std::printf("[STATUS] %s | cycle=%.2f | %s\n",
                state.walking ? "MARCHE" : "ARRÊT",
                state.cycle_pos,
                ModeManager::mode_name(modes.current_mode()).c_str());
        }
    }

    // Arrêter le thread télémétrie
    if (telemetry_thread.joinable()) {
        telemetry_thread.join();
    }

    // --- Arrêt propre ---
    // Important: couper d'abord le relay servo avant d'arreter le thread
    // walk engine. Comme ca les servos tombent immediatement hors tension,
    // meme si la Pi plante/reboote/kill -9, l'hexapod ne reste pas en stand
    // ni en gait a la derniere position connue.
    std::puts("\n[ARRÊT] Séquence d'arrêt...");
    if (serial.is_open()) {
        walk.set_torque_state(false);  // relay OFF + flag interne
        walk.stop_sending();            // plus aucun SET 142Hz
        std::puts("[ARRÊT] Relay coupe et envoi servos stoppe");
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    walk.stop();
    std::puts("[ARRÊT] WalkEngine arrêté");

    tcp.stop();
    std::puts("[ARRÊT] TCPServer arrêté");

    serial.stop_reading();
    // Double securite : un dernier send_relay(false) au cas ou set_torque_state
    // ci-dessus a ete race par un tick du walk engine.
    if (serial.is_open()) {
        serial.send_relay(false);
    }
    serial.close();
    std::puts("[ARRÊT] Série fermée");

    std::puts("[ARRÊT] Hexapod éteint proprement.");
    return 0;
}
