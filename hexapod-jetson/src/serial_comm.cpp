#include "serial_comm.h"

#include <fcntl.h>
#include <unistd.h>
#include <termios.h>
#include <sys/select.h>
#include <cerrno>
#include <cstring>
#include <sstream>
#include <iomanip>
#include <algorithm>
#include <stdexcept>
#include <cstdio>

SerialComm::SerialComm() : fd_(-1), running_(false) {}

SerialComm::~SerialComm() {
    close();
}

bool SerialComm::open(const std::string& port, int baudrate) {
    if (fd_ >= 0) close();

    fd_ = ::open(port.c_str(), O_RDWR | O_NOCTTY | O_NONBLOCK);
    if (fd_ < 0) {
        std::perror("SerialComm::open");
        return false;
    }

    // Repasser en mode bloquant après ouverture
    int flags = fcntl(fd_, F_GETFL, 0);
    fcntl(fd_, F_SETFL, flags & ~O_NONBLOCK);

    if (!configure_port(baudrate)) {
        ::close(fd_);
        fd_ = -1;
        return false;
    }

    port_ = port;
    configured_port_ = port;
    configured_baud_ = baudrate;
    return true;
}

void SerialComm::close() {
    stop_reading();
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
    port_.clear();
    // Fermeture volontaire → on désarme la reconnexion auto (sinon le shutdown
    // rouvrirait le port qu'on vient de fermer).
    configured_port_.clear();
}

bool SerialComm::is_open() const {
    return fd_ >= 0;
}

void SerialComm::drop_link() {
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
    port_.clear();
    std::fprintf(stderr, "[SERIAL] Lien perdu avec %s — reconnexion auto en cours...\n",
                 configured_port_.c_str());
}

bool SerialComm::write_all(const void* buf, size_t len) {
    if (fd_ < 0) return false;

    // Le port est en mode bloquant. Si le Servo2040 cesse de vider son endpoint
    // USB (firmware plante mais peripherique toujours enumere), le tampon du tty
    // se remplit et ::write() n'en revient JAMAIS — alors qu'on tient
    // write_mutex_. Le thread walk se fige, toggle_torque() (qui tient mutex_)
    // l'attend, telemetrie et commandes gelent derriere : moteur mort, SIGKILL
    // obligatoire. Diagnostique par backtrace le 2026-08-17.
    // On borne donc l'attente : pas de place en WRITE_TIMEOUT_MS = lien perdu,
    // et try_reconnect() reprend la main.
    fd_set wfds;
    FD_ZERO(&wfds);
    FD_SET(fd_, &wfds);
    struct timeval tv;
    tv.tv_sec  = WRITE_TIMEOUT_MS / 1000;
    tv.tv_usec = (WRITE_TIMEOUT_MS % 1000) * 1000;

    const int ready = select(fd_ + 1, nullptr, &wfds, nullptr, &tv);
    if (ready <= 0) {
        drop_link();
        return false;
    }

    // select() garantit de la place disponible ; nos trames font au plus
    // 39 octets, largement sous la marge d'un tampon tty, donc pas de blocage
    // residuel a craindre ici.
    ssize_t written = ::write(fd_, buf, len);
    if (written == static_cast<ssize_t>(len)) return true;

    // ENODEV/ENXIO/EIO/EBADF = le Servo2040 a disparu (bouton reset ou USB
    // rebranché) : le descripteur pointe sur un nœud supprimé et ne guérira
    // jamais. On le lâche pour que try_reconnect() puisse rouvrir le symlink.
    if (written < 0 && (errno == ENODEV || errno == ENXIO ||
                        errno == EIO    || errno == EBADF)) {
        drop_link();
    }
    return false;
}

bool SerialComm::try_reconnect() {
    if (fd_ >= 0 || configured_port_.empty()) return false;

    const auto now = std::chrono::steady_clock::now();
    if (now - last_reconnect_attempt_ < std::chrono::seconds(1)) return false;
    last_reconnect_attempt_ = now;

    // Tant que le nœud n'existe pas (Servo2040 débranché), on sort sans appeler
    // open() : évite un perror par seconde dans le journal systemd.
    if (::access(configured_port_.c_str(), R_OK | W_OK) != 0) return false;

    std::lock_guard<std::mutex> lock(write_mutex_);
    // Copie locale : open() réécrit configured_port_.
    const std::string port = configured_port_;
    const int baud = configured_baud_;
    if (!open(port, baud)) return false;

    std::printf("[SERIAL] Servo2040 reconnecté sur %s\n", port.c_str());
    std::fflush(stdout);
    return true;
}

bool SerialComm::configure_port(int baudrate) {
    struct termios tty;
    std::memset(&tty, 0, sizeof(tty));

    if (tcgetattr(fd_, &tty) != 0) {
        std::perror("tcgetattr");
        return false;
    }

    // Conversion baudrate
    speed_t speed;
    switch (baudrate) {
        case 9600:   speed = B9600;   break;
        case 19200:  speed = B19200;  break;
        case 38400:  speed = B38400;  break;
        case 57600:  speed = B57600;  break;
        case 115200: speed = B115200; break;
        default:     speed = B115200; break;
    }

    cfsetispeed(&tty, speed);
    cfsetospeed(&tty, speed);

    // 8N1, pas de contrôle de flux
    tty.c_cflag &= ~PARENB;
    tty.c_cflag &= ~CSTOPB;
    tty.c_cflag &= ~CSIZE;
    tty.c_cflag |= CS8;
    tty.c_cflag &= ~CRTSCTS;
    tty.c_cflag |= CREAD | CLOCAL;

    // Mode raw
    tty.c_lflag &= ~(ICANON | ECHO | ECHOE | ISIG);
    tty.c_iflag &= ~(IXON | IXOFF | IXANY);
    tty.c_iflag &= ~(IGNBRK | BRKINT | PARMRK | ISTRIP | INLCR | IGNCR | ICRNL);
    tty.c_oflag &= ~OPOST;

    // Timeout : 1 seconde max, au moins 1 octet
    tty.c_cc[VMIN] = 0;
    tty.c_cc[VTIME] = 10; // 1s en dixièmes de seconde

    if (tcsetattr(fd_, TCSANOW, &tty) != 0) {
        std::perror("tcsetattr");
        return false;
    }

    // Vider les buffers
    tcflush(fd_, TCIOFLUSH);

    return true;
}

bool SerialComm::send(const std::string& command) {
    if (fd_ < 0) return false;

    std::lock_guard<std::mutex> lock(write_mutex_);
    std::string data = command + "\n";
    return write_all(data.c_str(), data.size());
}

// Protocole binaire Servo2040 (chica-servo2040 firmware)
// SET_CMD = 0xD3, GET_CMD = 0xC7
// Packet: [CMD] [startIdx] [count] [val_lo val_hi] * count
// Valeurs encodées en 14 bits (2 octets de 7 bits chacun)
static constexpr uint8_t SET_CMD = 0xD3;
static constexpr uint8_t GET_CMD = 0xC7;
// Pin indices
static constexpr uint8_t PIN_SERVO1 = 0;
static constexpr uint8_t PIN_RELAY  = 26;

bool SerialComm::send_servo_positions(const std::vector<int>& pulses_us) {
    if (pulses_us.size() != 18) return false;
    if (fd_ < 0) return false;

    std::lock_guard<std::mutex> lock(write_mutex_);

    // Packet: SET_CMD, startIdx=0, count=18, puis 18 valeurs PWM en 14-bit
    uint8_t packet[3 + 18 * 2];
    packet[0] = SET_CMD;
    packet[1] = PIN_SERVO1; // startIdx = 0
    packet[2] = 18;         // count = 18

    for (int i = 0; i < 18; ++i) {
        int val = std::clamp(pulses_us[i], 500, 2500);
        packet[3 + i * 2]     = val & 0x7F;        // low 7 bits
        packet[3 + i * 2 + 1] = (val >> 7) & 0x7F; // high 7 bits
    }

    return write_all(packet, sizeof(packet));
}

bool SerialComm::send_relay(bool enable) {
    if (fd_ < 0) return false;

    std::lock_guard<std::mutex> lock(write_mutex_);

    // SET_CMD, startIdx=RELAY(24), count=1, value=1 or 0
    uint8_t packet[5];
    packet[0] = SET_CMD;
    packet[1] = PIN_RELAY;  // startIdx = 24 (RELAY)
    packet[2] = 1;          // count = 1
    int val = enable ? 1 : 0;
    packet[3] = val & 0x7F;
    packet[4] = (val >> 7) & 0x7F;

    return write_all(packet, sizeof(packet));
}

bool SerialComm::send_get(int start_idx, int count) {
    if (fd_ < 0) return false;

    std::lock_guard<std::mutex> lock(write_mutex_);

    uint8_t packet[3];
    packet[0] = GET_CMD;
    packet[1] = static_cast<uint8_t>(start_idx);
    packet[2] = static_cast<uint8_t>(count);

    return write_all(packet, sizeof(packet));
}

int SerialComm::read_bytes(uint8_t* buf, int count, int timeout_ms) {
    if (fd_ < 0) return -1;

    int total = 0;
    auto deadline = std::chrono::steady_clock::now()
                  + std::chrono::milliseconds(timeout_ms);

    while (total < count) {
        auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
            deadline - std::chrono::steady_clock::now());
        if (remaining.count() <= 0) break;

        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(fd_, &fds);
        struct timeval tv;
        tv.tv_sec = remaining.count() / 1000;
        tv.tv_usec = (remaining.count() % 1000) * 1000;

        int ret = select(fd_ + 1, &fds, nullptr, nullptr, &tv);
        if (ret <= 0) break;

        ssize_t n = ::read(fd_, buf + total, count - total);
        if (n <= 0) break;
        total += static_cast<int>(n);
    }
    return total;
}

std::vector<bool> SerialComm::read_touch_sensors() {
    // Touch sensors: registres 18-23 sur le Servo2040
    // Ce sont des valeurs analogiques (ADC via mux), pas digitales
    // Mapping: reg18=R3, reg19=L3, reg20=R2, reg21=L2, reg22=R1, reg23=L1
    if (fd_ < 0) return {};

    std::lock_guard<std::mutex> lock(write_mutex_);

    // Vider le buffer de reception avant d'envoyer
    tcflush(fd_, TCIFLUSH);

    // Envoyer GET pour 6 registres a partir du registre 18
    uint8_t get_pkt[3] = { GET_CMD, 18, 6 };
    if (!write_all(get_pkt, 3)) return {};

    // Reponse firmware: [0xC7] [18] [6] + 6 valeurs x 2 octets = 15 octets total
    // Header 3 octets (echo de la commande) + 12 octets de data
    const int RESP_SIZE = 3 + 6 * 2; // 15 octets
    uint8_t resp[15];
    int total = 0;
    auto deadline = std::chrono::steady_clock::now()
                  + std::chrono::milliseconds(50);

    while (total < RESP_SIZE) {
        auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
            deadline - std::chrono::steady_clock::now());
        if (remaining.count() <= 0) break;

        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(fd_, &fds);
        struct timeval tv;
        tv.tv_sec = 0;
        tv.tv_usec = remaining.count() * 1000;

        int ret = select(fd_ + 1, &fds, nullptr, nullptr, &tv);
        if (ret <= 0) break;

        ssize_t n = ::read(fd_, resp + total, RESP_SIZE - total);
        if (n <= 0) break;
        total += static_cast<int>(n);
    }

    if (total < RESP_SIZE) return {};

    // Verifier le header echo
    if (resp[0] != GET_CMD || resp[1] != 18 || resp[2] != 6) return {};

    // Decoder les 6 valeurs analogiques (14-bit: low 7 bits | high 7 bits)
    // Les data commencent a l'offset 3 (apres le header)
    int raw[6];
    for (int i = 0; i < 6; ++i) {
        raw[i] = (resp[3 + i * 2] & 0x7F) | ((resp[3 + i * 2 + 1] & 0x7F) << 7);
    }

    // Seuil pour considerer le microswitch comme active
    // Les valeurs ADC sont typiquement 0 (pas de contact) ou >100 (contact)
    const int TOUCH_THRESHOLD = 50;

    // Reordonner registres 18-23 vers L1,L2,L3,R1,R2,R3
    // reg18=R3, reg19=L3, reg20=R2, reg21=L2, reg22=R1, reg23=L1
    std::vector<bool> touch(6);
    touch[0] = (raw[5] > TOUCH_THRESHOLD); // L1 = reg23
    touch[1] = (raw[3] > TOUCH_THRESHOLD); // L2 = reg21
    touch[2] = (raw[1] > TOUCH_THRESHOLD); // L3 = reg19
    touch[3] = (raw[4] > TOUCH_THRESHOLD); // R1 = reg22
    touch[4] = (raw[2] > TOUCH_THRESHOLD); // R2 = reg20
    touch[5] = (raw[0] > TOUCH_THRESHOLD); // R3 = reg18
    return touch;
}

std::vector<int> SerialComm::read_servo_positions() {
    if (fd_ < 0) return {};

    std::lock_guard<std::mutex> lock(write_mutex_);
    tcflush(fd_, TCIFLUSH);

    // GET registres 0-17 (18 servos)
    uint8_t get_pkt[3] = { GET_CMD, 0, 18 };
    if (!write_all(get_pkt, 3)) return {};

    // Reponse: [0xC7] [0] [18] + 18 valeurs x 2 octets = 39 octets
    const int RESP_SIZE = 3 + 18 * 2;
    uint8_t resp[39];
    int total = 0;
    auto deadline = std::chrono::steady_clock::now()
                  + std::chrono::milliseconds(50);

    while (total < RESP_SIZE) {
        auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
            deadline - std::chrono::steady_clock::now());
        if (remaining.count() <= 0) break;

        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(fd_, &fds);
        struct timeval tv;
        tv.tv_sec = 0;
        tv.tv_usec = remaining.count() * 1000;

        int ret = select(fd_ + 1, &fds, nullptr, nullptr, &tv);
        if (ret <= 0) break;

        ssize_t n = ::read(fd_, resp + total, RESP_SIZE - total);
        if (n <= 0) break;
        total += static_cast<int>(n);
    }

    if (total < RESP_SIZE) return {};
    if (resp[0] != GET_CMD || resp[1] != 0 || resp[2] != 18) return {};

    std::vector<int> pulses(18);
    for (int i = 0; i < 18; ++i) {
        pulses[i] = (resp[3 + i * 2] & 0x7F) | ((resp[3 + i * 2 + 1] & 0x7F) << 7);
    }
    return pulses;
}

std::vector<int> SerialComm::read_power_sensors() {
    // Lit les registres 24 (courant) et 25 (tension)
    // Retourne [current_raw, voltage_raw] ou vide si erreur
    if (fd_ < 0) return {};

    std::lock_guard<std::mutex> lock(write_mutex_);
    tcflush(fd_, TCIFLUSH);

    uint8_t get_pkt[3] = { GET_CMD, 24, 2 };
    if (!write_all(get_pkt, 3)) return {};

    // Reponse: [0xC7] [24] [2] + 2 valeurs x 2 octets = 7 octets
    const int RESP_SIZE = 3 + 2 * 2;
    uint8_t resp[7];
    int total = 0;
    auto deadline = std::chrono::steady_clock::now()
                  + std::chrono::milliseconds(50);

    while (total < RESP_SIZE) {
        auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
            deadline - std::chrono::steady_clock::now());
        if (remaining.count() <= 0) break;

        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(fd_, &fds);
        struct timeval tv;
        tv.tv_sec = 0;
        tv.tv_usec = remaining.count() * 1000;

        int ret = select(fd_ + 1, &fds, nullptr, nullptr, &tv);
        if (ret <= 0) break;

        ssize_t n = ::read(fd_, resp + total, RESP_SIZE - total);
        if (n <= 0) break;
        total += static_cast<int>(n);
    }

    if (total < RESP_SIZE) return {};
    if (resp[0] != GET_CMD || resp[1] != 24 || resp[2] != 2) return {};

    int current_raw = (resp[3] & 0x7F) | ((resp[4] & 0x7F) << 7);
    int voltage_raw = (resp[5] & 0x7F) | ((resp[6] & 0x7F) << 7);
    return { current_raw, voltage_raw };
}

std::string SerialComm::read_line(int timeout_ms) {
    if (fd_ < 0) return "";

    std::string line;
    char c;
    auto deadline = std::chrono::steady_clock::now()
                  + std::chrono::milliseconds(timeout_ms);

    while (true) {
        if (timeout_ms > 0 && std::chrono::steady_clock::now() >= deadline) {
            break;
        }

        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(fd_, &fds);

        struct timeval tv;
        if (timeout_ms > 0) {
            auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
                deadline - std::chrono::steady_clock::now());
            if (remaining.count() <= 0) break;
            tv.tv_sec = remaining.count() / 1000;
            tv.tv_usec = (remaining.count() % 1000) * 1000;
        } else {
            tv.tv_sec = 1;
            tv.tv_usec = 0;
        }

        int ret = select(fd_ + 1, &fds, nullptr, nullptr, &tv);
        if (ret <= 0) {
            if (timeout_ms > 0) break;
            continue;
        }

        ssize_t n = ::read(fd_, &c, 1);
        if (n == 1) {
            if (c == '\n') return line;
            if (c != '\r') line += c;
        } else if (n <= 0) {
            break;
        }
    }
    return line;
}

void SerialComm::start_reading(ReceiveCallback callback) {
    if (running_) return;
    running_ = true;
    reader_thread_ = std::thread(&SerialComm::reader_loop, this, std::move(callback));
}

void SerialComm::stop_reading() {
    running_ = false;
    if (reader_thread_.joinable()) {
        reader_thread_.join();
    }
}

void SerialComm::reader_loop(ReceiveCallback callback) {
    while (running_) {
        std::string line = read_line(100);
        if (!line.empty() && callback) {
            callback(line);
        }
    }
}
