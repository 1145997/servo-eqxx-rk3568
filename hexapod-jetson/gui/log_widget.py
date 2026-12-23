"""Widget de log des commandes envoyées/reçues."""

import re
from datetime import datetime
from PySide6.QtWidgets import (QGroupBox, QVBoxLayout, QHBoxLayout,
                               QPlainTextEdit, QPushButton)
from PySide6.QtCore import Slot
from PySide6.QtGui import QTextCharFormat, QColor

from .theme import (
    COL_GREEN, COL_BLUE, COL_YELLOW, COL_RED, COL_SUBTEXT,
    COL_TEAL, COL_PEACH, COL_MAUVE,
)

MAX_LOG_LINES = 500

# Gris lumineux pour les elements "discrets" du log (timestamp, pipes,
# champ SERVO qui est repetitif mais doit rester lisible). Plus clair que
# COL_SUBTEXT (#8a9bbd) qui rendait ces infos difficiles a lire.
COL_LOG_DIM = "#b8c2dc"

# Couleur par champ des lignes de status |V=..|I=..|TOUCH=..|SERVO=..|TORQUE=..|FLAGS=..|
# Permet de scanner visuellement chaque info au vol dans le log (avant tout etait blanc).
STATUS_KEY_COLORS = {
    "V":      COL_GREEN,
    "I":      COL_YELLOW,
    "TOUCH":  COL_TEAL,
    "SERVO":  COL_LOG_DIM,
    "TORQUE": COL_PEACH,
    "FLAGS":  COL_MAUVE,
}
_STATUS_FIELD_RE = re.compile(r"([A-Z]+)=([^|]*)")

# Champ SERVO=... : 18 PWM us en CSV, occupe ~90 caracteres a chaque message
# de status (10Hz). Vu uniquement dans la 3D view, redondant en log -> strip
# pour la lisibilite. Ne touche PAS au broadcast cote serveur (les autres
# consommateurs comme la 3D view continuent de recevoir le champ via main_window).
_SERVO_FIELD_RE = re.compile(r"\|SERVO=[^|]*")


def _voltage_color(val_str: str) -> str:
    """Seuils identiques a la barre 3D view (hexapod_gl_view)."""
    try:
        v = float(val_str)
    except ValueError:
        return COL_GREEN
    if 0.5 < v < 6.0:
        return COL_RED
    if 0.5 < v < 6.4:
        return COL_YELLOW
    return COL_GREEN


def _current_color(val_str: str) -> str:
    try:
        i = float(val_str)
    except ValueError:
        return COL_GREEN
    if i > 10.0:
        return COL_RED
    if i > 8.0:
        return COL_YELLOW
    return COL_GREEN


def _colorize_status(msg: str) -> str:
    """HTML-colorie chaque champ KEY=VAL d'une ligne de status.

    Les pipes et autres caracteres non-KEY=VAL sont rendus en COL_LOG_DIM
    pour reduire le bruit visuel. V et I sont colores selon les memes
    seuils que la 3D view (vert/jaune/rouge). Retourne un fragment HTML
    si la ligne ressemble a un status, sinon renvoie msg brut."""
    if "|V=" not in msg:
        # Pas un status : rendu monochrome classique (on laisse tel quel)
        return msg

    def repl(m):
        key, val = m.group(1), m.group(2)
        if key == "V":
            color = _voltage_color(val)
        elif key == "I":
            color = _current_color(val)
        else:
            color = STATUS_KEY_COLORS.get(key, "#cdd6f4")
        return f'<span style="color:{color}">{key}={val}</span>'

    colored = _STATUS_FIELD_RE.sub(repl, msg)
    # Wrap le reste (les | notamment) en couleur discrete mais lisible
    return f'<span style="color:{COL_LOG_DIM}">{colored}</span>'


class LogWidget(QGroupBox):
    """Log scrollable des commandes TCP."""

    def __init__(self, parent=None):
        super().__init__("Log", parent)
        self.setProperty("raised", True)
        layout = QVBoxLayout(self)
        # Marges plus tight, dont moins en bas (rendait l'espace sous la
        # derniere ligne plus grand que sous le titre du QGroupBox).
        layout.setContentsMargins(8, 6, 8, 4)

        # Bouton masquer/afficher. Masquer ne fait pas que cacher : il SUSPEND
        # aussi l'écriture (cf. _append). C'est là qu'est l'économie — chaque
        # ligne coûte un parse HTML + une colorisation regex + un relayout du
        # document, à la cadence de la télémétrie (10 Hz).
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.addStretch()
        self._btn_toggle = QPushButton("Masquer")
        self._btn_toggle.setCheckable(True)
        self._btn_toggle.setToolTip(
            "Masquer le log (suspend aussi son écriture — allège la boucle Qt)")
        self._btn_toggle.clicked.connect(self._on_toggle)
        bar.addWidget(self._btn_toggle)
        layout.addLayout(bar)

        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        self._text.setMaximumBlockCount(MAX_LOG_LINES)
        # NoWrap : garde chaque entree de log sur une seule ligne, peu
        # importe sa longueur (les status |V=..|I=..|..|SERVO=..|..|FLAGS=..|
        # prenaient 3 lignes sinon). Scroll horizontal automatique si besoin.
        self._text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        # Reduit la marge interne du document (defaut=4) pour rapprocher le
        # texte du bord du groupbox.
        self._text.document().setDocumentMargin(2)
        # Transparent + sans bordure (utilise le fond du cadre)
        self._text.setStyleSheet(
            "background-color: transparent; border: none;"
        )
        layout.addWidget(self._text)

    @Slot(bool)
    def _on_toggle(self, hidden: bool):
        self._text.setVisible(not hidden)
        self._btn_toggle.setText("Afficher" if hidden else "Masquer")
        if hidden:
            # Le groupbox ne doit pas garder la hauteur du log caché.
            self.setMaximumHeight(self._btn_toggle.sizeHint().height() + 34)
        else:
            self.setMaximumHeight(16777215)   # QWIDGETSIZE_MAX : plus de limite

    def is_log_visible(self) -> bool:
        return self._text.isVisible()

    def _append(self, prefix: str, color: str, message: str, colorize: bool = False):
        # Masqué → on ne construit même pas la ligne. C'est tout l'intérêt :
        # sans ça, on paierait le parse HTML pour un texte invisible.
        if not self._text.isVisible():
            return
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        body = _colorize_status(message) if colorize else (
            f'<span style="color:#cdd6f4">{message}</span>'
        )
        html = (
            f'<span style="color:{COL_LOG_DIM}">{ts}</span> '
            f'<span style="color:{color};font-weight:bold">{prefix}</span> '
            f'{body}'
        )
        self._text.appendHtml(html)

    @Slot(str)
    def log_sent(self, command: str):
        self._append("TX>", COL_BLUE, command)

    @Slot(str)
    def log_received(self, message: str):
        # Strip SERVO=... pour reduire la longueur des lignes status (cf.
        # _SERVO_FIELD_RE plus haut). Affichage seul -- les autres
        # consommateurs (3D view via main_window) recoivent le message brut.
        if "|V=" in message:
            message = _SERVO_FIELD_RE.sub("", message)
        # Colorie les champs |KEY=VAL| des lignes de status pour la lisibilite
        self._append("<RX", COL_GREEN, message, colorize=True)

    @Slot(str)
    def log_error(self, error: str):
        self._append("ERR", COL_RED, error)

    @Slot(str)
    def log_info(self, info: str):
        self._append("---", COL_YELLOW, info)

    def clear_log(self):
        self._text.clear()
