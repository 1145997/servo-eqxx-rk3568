#pragma once

#include <string>
#include <functional>
#include <atomic>
#include <thread>
#include <vector>
#include <mutex>

class TCPServer {
public:
    // Callback pour les commandes reçues d'un client. client_id identifie la
    // connexion émettrice (compteur monotone, jamais réutilisé) — nécessaire
    // au failsafe pilote (PLAN_DEPORT_VIDEO étape 1) pour savoir QUI pilotait.
    using CommandCallback = std::function<void(const std::string& command, int client_id)>;
    // Callback à la déconnexion d'un client, quelle qu'en soit la cause
    // (fermeture propre, RST, arrêt du serveur). Avant ce callback, le serveur
    // fermait le descripteur sans prévenir personne (2.5 du plan) : input_
    // gardait sa dernière valeur et le robot continuait d'avancer.
    using DisconnectCallback = std::function<void(int client_id)>;

    TCPServer();
    ~TCPServer();

    // Démarrer le serveur sur un port
    bool start(int port = 8888);
    void stop();
    bool is_running() const { return running_; }

    // Enregistrer le callback de commandes
    void set_command_callback(CommandCallback cb);
    void set_disconnect_callback(DisconnectCallback cb);

    // Envoyer une réponse au client connecté
    bool send_to_client(const std::string& message);

    // Nombre de clients connectés
    int client_count() const;

private:
    int server_fd_;
    int port_;
    std::atomic<bool> running_;
    std::thread accept_thread_;
    CommandCallback command_callback_;
    DisconnectCallback disconnect_callback_;
    std::mutex callback_mutex_;
    int next_client_id_ = 1;  // ids monotones (seul accept_loop y touche)

    // Clients connectés
    struct ClientInfo {
        int fd;
        int id;
        std::thread thread;
    };
    std::vector<ClientInfo*> clients_;
    mutable std::mutex clients_mutex_;

    void accept_loop();
    void client_loop(ClientInfo* client);
    void send_handshake(int client_fd);
};
