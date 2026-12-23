#include "tcp_server.h"

#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <unistd.h>
#include <fcntl.h>
#include <cstring>
#include <cstdio>
#include <algorithm>

TCPServer::TCPServer() : server_fd_(-1), port_(0), running_(false) {}

TCPServer::~TCPServer() {
    stop();
}

bool TCPServer::start(int port) {
    if (running_) return false;

    server_fd_ = socket(AF_INET, SOCK_STREAM, 0);
    if (server_fd_ < 0) {
        std::perror("TCPServer: socket");
        return false;
    }

    // Réutiliser le port
    int opt = 1;
    setsockopt(server_fd_, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    struct sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = INADDR_ANY;
    addr.sin_port = htons(port);

    if (bind(server_fd_, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0) {
        std::perror("TCPServer: bind");
        ::close(server_fd_);
        server_fd_ = -1;
        return false;
    }

    if (listen(server_fd_, 4) < 0) {
        std::perror("TCPServer: listen");
        ::close(server_fd_);
        server_fd_ = -1;
        return false;
    }

    port_ = port;
    running_ = true;
    accept_thread_ = std::thread(&TCPServer::accept_loop, this);

    std::printf("TCPServer: écoute sur port %d\n", port);
    return true;
}

void TCPServer::stop() {
    running_ = false;

    // Fermer le socket serveur pour débloquer accept()
    if (server_fd_ >= 0) {
        shutdown(server_fd_, SHUT_RDWR);
        ::close(server_fd_);
        server_fd_ = -1;
    }

    if (accept_thread_.joinable()) {
        accept_thread_.join();
    }

    // Fermer tous les clients : d'abord fermer les fd pour débloquer les threads
    std::vector<ClientInfo*> to_cleanup;
    {
        std::lock_guard<std::mutex> lock(clients_mutex_);
        to_cleanup = clients_;
        clients_.clear();
    }

    for (auto* client : to_cleanup) {
        if (client->fd >= 0) {
            shutdown(client->fd, SHUT_RDWR);
            ::close(client->fd);
            client->fd = -1;
        }
        if (client->thread.joinable()) {
            client->thread.join();
        }
        delete client;
    }
}

void TCPServer::set_command_callback(CommandCallback cb) {
    std::lock_guard<std::mutex> lock(callback_mutex_);
    command_callback_ = std::move(cb);
}

void TCPServer::set_disconnect_callback(DisconnectCallback cb) {
    std::lock_guard<std::mutex> lock(callback_mutex_);
    disconnect_callback_ = std::move(cb);
}

bool TCPServer::send_to_client(const std::string& message) {
    std::lock_guard<std::mutex> lock(clients_mutex_);
    if (clients_.empty()) return false;

    std::string data = message + "\n";
    bool sent = false;
    for (auto* client : clients_) {
        if (client->fd >= 0) {
            ssize_t n = ::send(client->fd, data.c_str(), data.size(), MSG_NOSIGNAL);
            if (n > 0) sent = true;
        }
    }
    return sent;
}

int TCPServer::client_count() const {
    std::lock_guard<std::mutex> lock(clients_mutex_);
    return static_cast<int>(clients_.size());
}

void TCPServer::accept_loop() {
    while (running_) {
        struct sockaddr_in client_addr{};
        socklen_t len = sizeof(client_addr);

        int client_fd = accept(server_fd_,
            reinterpret_cast<sockaddr*>(&client_addr), &len);

        if (client_fd < 0) {
            if (running_) std::perror("TCPServer: accept");
            break;
        }

        const int client_id = next_client_id_++;
        std::printf("TCPServer: client %d connecté depuis %s:%d\n",
            client_id, inet_ntoa(client_addr.sin_addr), ntohs(client_addr.sin_port));

        auto* client = new ClientInfo{client_fd, client_id, {}};

        {
            std::lock_guard<std::mutex> lock(clients_mutex_);
            clients_.push_back(client);
        }

        send_handshake(client_fd);
        client->thread = std::thread(&TCPServer::client_loop, this, client);
    }
}

void TCPServer::client_loop(ClientInfo* client) {
    std::string buffer;
    char chunk[512];

    while (running_ && client->fd >= 0) {
        // Utiliser select pour pouvoir interrompre
        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(client->fd, &fds);
        struct timeval tv = {0, 200000}; // 200ms

        int ret = select(client->fd + 1, &fds, nullptr, nullptr, &tv);
        if (ret <= 0) continue;

        ssize_t n = recv(client->fd, chunk, sizeof(chunk) - 1, 0);
        if (n <= 0) break;

        chunk[n] = '\0';
        buffer += chunk;

        // Traiter les lignes complètes
        size_t pos;
        while ((pos = buffer.find('\n')) != std::string::npos) {
            std::string line = buffer.substr(0, pos);
            buffer.erase(0, pos + 1);

            // Supprimer \r
            if (!line.empty() && line.back() == '\r') {
                line.pop_back();
            }

            if (!line.empty()) {
                std::lock_guard<std::mutex> lock(callback_mutex_);
                if (command_callback_) {
                    command_callback_(line, client->id);
                }
            }
        }
    }

    std::printf("TCPServer: client %d déconnecté\n", client->id);

    // Prévenir AVANT de fermer le fd : le failsafe (walk engine) doit savoir
    // qu'un client est parti pour couper le robot si c'était le pilote.
    {
        std::lock_guard<std::mutex> lock(callback_mutex_);
        if (disconnect_callback_) {
            disconnect_callback_(client->id);
        }
    }

    // Fermer le fd sans prendre le mutex des clients
    // (stop() se chargera du cleanup)
    if (client->fd >= 0) {
        std::string bye = "bye\n";
        ::send(client->fd, bye.c_str(), bye.size(), MSG_NOSIGNAL);
        ::close(client->fd);
        client->fd = -1;
    }
}

void TCPServer::send_handshake(int client_fd) {
    // Protocole CLAUDE.md : le serveur envoie "ack" à la connexion
    std::string ack = "ack\n";
    ::send(client_fd, ack.c_str(), ack.size(), MSG_NOSIGNAL);
}

