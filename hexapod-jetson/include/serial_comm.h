#pragma once

#include <string>
#include <vector>
#include <functional>
#include <atomic>
#include <chrono>
#include <mutex>
#include <thread>

class SerialComm {
public:
    // Callback pour les messages reçus du Servo2040
    using ReceiveCallback = std::function<void(const std::string&)>;

    SerialComm();
    ~SerialComm();

    // Connexion / déconnexion
    bool open(const std::string& port = "/dev/ttyACM0", int baudrate = 115200);
    void close();
    bool is_open() const;

    // Vrai si le lien a été perdu en cours de route (reset ou rebranchement du
    // Servo2040) et n'a pas encore été rétabli. Faux après un close() explicite,
    // qui désarme la reconnexion (arrêt volontaire au shutdown).
    bool link_lost() const { return fd_ < 0 && !configured_port_.empty(); }

    // Tente de rouvrir le port perdu, au plus une fois par seconde.
    // Renvoie true uniquement au tick où le lien vient d'être rétabli.
    bool try_reconnect();

    // Délai max d'attente avant qu'une écriture soit acceptée par le
    // périphérique. Au-delà, le lien est déclaré perdu (cf. write_all).
    // Généreux face aux 7 ms du tick : une écriture saine part en microsecondes.
    static constexpr int WRITE_TIMEOUT_MS = 200;

    // Envoi de commandes texte (ajoute \n automatiquement)
    bool send(const std::string& command);

    // Envoi des 18 positions servo en µs via protocole binaire Servo2040
    bool send_servo_positions(const std::vector<int>& pulses_us);

    // Contrôle du relais (torque ON/OFF)
    bool send_relay(bool enable);

    // Lecture capteurs (GET command)
    bool send_get(int start_idx, int count);

    // Lire les touch sensors (registres 18-23) — envoie GET + lit la reponse binaire
    // Retourne 6 bools (true = contact), vide si erreur
    std::vector<bool> read_touch_sensors();

    // Lire les 18 positions servo reelles (registres 0-17) via GET
    // Retourne 18 valeurs PWM en us, vide si erreur
    std::vector<int> read_servo_positions();

    // Lire courant+tension (registres 24-25) via GET
    // Retourne [current_raw, voltage_raw] ou vide si erreur
    std::vector<int> read_power_sensors();

    // Lecture brute de N octets avec timeout (ms)
    int read_bytes(uint8_t* buf, int count, int timeout_ms = 200);

    // Lecture bloquante d'une ligne (timeout en ms, 0 = infini)
    std::string read_line(int timeout_ms = 1000);

    // Lecture asynchrone avec callback
    void start_reading(ReceiveCallback callback);
    void stop_reading();

    // Nom du port
    const std::string& port_name() const { return port_; }

private:
    int fd_;
    std::string port_;
    std::atomic<bool> running_;
    std::thread reader_thread_;
    std::mutex write_mutex_;

    // Chemin/baudrate de la dernière ouverture réussie, conservés au-delà d'une
    // perte de lien pour permettre la réouverture (port_ est vidé, lui).
    std::string configured_port_;
    int configured_baud_ = 115200;
    std::chrono::steady_clock::time_point last_reconnect_attempt_{};

    bool configure_port(int baudrate);
    void reader_loop(ReceiveCallback callback);

    // Écrit len octets et détecte la disparition du périphérique.
    // Appelant : doit tenir write_mutex_.
    bool write_all(const void* buf, size_t len);

    // Ferme le descripteur devenu invalide, sans toucher au thread lecteur.
    void drop_link();
};
