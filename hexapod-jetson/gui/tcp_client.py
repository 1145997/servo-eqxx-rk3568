"""Client TCP Qt pour communiquer avec le serveur C++ de l'hexapod."""

from PySide6.QtCore import QObject, Signal, Slot, QTimer
from PySide6.QtNetwork import QTcpSocket, QAbstractSocket

RECONNECT_MS = 3000


class TcpClient(QObject):
    """Client TCP asynchrone basé sur QTcpSocket."""

    connected = Signal()
    disconnected = Signal()
    message_received = Signal(str)
    error_occurred = Signal(str)
    command_sent = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._host = "127.0.0.1"
        self._port = 8888
        self._auto_reconnect = True
        self._buffer = ""

        self._socket = QTcpSocket(self)
        self._socket.connected.connect(self._on_connected)
        self._socket.disconnected.connect(self._on_disconnected)
        self._socket.readyRead.connect(self._on_ready_read)
        self._socket.errorOccurred.connect(self._on_error)

        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.timeout.connect(self._try_connect)
        self._reconnect_timer.setInterval(RECONNECT_MS)

    @property
    def is_connected(self) -> bool:
        return self._socket.state() == QAbstractSocket.SocketState.ConnectedState

    def connect_to(self, host: str, port: int):
        self._host = host
        self._port = port
        self._try_connect()

    def disconnect_from(self):
        self._auto_reconnect = False
        self._reconnect_timer.stop()
        if self.is_connected:
            self._socket.disconnectFromHost()

    def send(self, command: str) -> bool:
        if not self.is_connected:
            return False
        data = (command.strip() + "\n").encode()
        written = self._socket.write(data)
        if written > 0:
            self.command_sent.emit(command.strip())
            return True
        return False

    @Slot()
    def _try_connect(self):
        if self.is_connected:
            return
        self._socket.connectToHost(self._host, self._port)

    @Slot()
    def _on_connected(self):
        self._reconnect_timer.stop()
        self._auto_reconnect = True
        self.connected.emit()

    @Slot()
    def _on_disconnected(self):
        self.disconnected.emit()
        if self._auto_reconnect:
            self._reconnect_timer.start()

    @Slot()
    def _on_ready_read(self):
        while self._socket.bytesAvailable():
            data = self._socket.readAll().data().decode(errors="replace")
            self._buffer += data

            while "\n" in self._buffer:
                line, self._buffer = self._buffer.split("\n", 1)
                line = line.strip()
                if line:
                    self.message_received.emit(line)

    @Slot(QAbstractSocket.SocketError)
    def _on_error(self, error):
        if error != QAbstractSocket.SocketError.RemoteHostClosedError:
            self.error_occurred.emit(self._socket.errorString())
        if self._auto_reconnect and not self._reconnect_timer.isActive():
            self._reconnect_timer.start()
