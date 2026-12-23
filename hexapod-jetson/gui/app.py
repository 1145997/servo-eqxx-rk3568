#!/usr/bin/env python3
"""
GUI PySide6 pour piloter et monitorer l'hexapod MakeYourPet.

Usage:
    python3 -m gui.app [--host HOST] [--port PORT]
    python3 gui/app.py [--host HOST] [--port PORT]
"""

import argparse
import signal
import sys
import os

# Permettre l'import relatif quand lancé directement
if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication, QPushButton, QGroupBox, QGraphicsDropShadowEffect
from PySide6.QtCore import Qt, QObject, QEvent, QTimer
from PySide6.QtGui import QFontDatabase, QColor

from gui.main_window import MainWindow
from gui.theme import DARK_STYLESHEET


def _attach_shadow(widget, blur, offset_y, alpha):
    if widget.graphicsEffect() is None:
        shadow = QGraphicsDropShadowEffect(widget)
        shadow.setBlurRadius(blur)
        shadow.setColor(QColor(0, 0, 0, alpha))
        shadow.setOffset(0, offset_y)
        widget.setGraphicsEffect(shadow)


class _ShadowFilter(QObject):
    """Applique un drop shadow sur chaque QPushButton et QGroupBox raised."""
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Polish:
            if isinstance(obj, QPushButton):
                _attach_shadow(obj, blur=14, offset_y=3, alpha=200)
            elif isinstance(obj, QGroupBox) and obj.property("raised"):
                _attach_shadow(obj, blur=24, offset_y=4, alpha=180)
        return False


def _load_fonts():
    """Charge les polices custom (Rajdhani, Orbitron, ShareTechMono)."""
    fonts_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
    if not os.path.isdir(fonts_dir):
        return
    for f in os.listdir(fonts_dir):
        if f.endswith(".ttf") or f.endswith(".otf"):
            QFontDatabase.addApplicationFont(os.path.join(fonts_dir, f))


def main():
    parser = argparse.ArgumentParser(description="GUI Hexapod Controller")
    parser.add_argument("--host", default="127.0.0.1", help="Adresse du serveur TCP")
    parser.add_argument("--port", type=int, default=8888, help="Port TCP")
    args = parser.parse_args()

    app = QApplication(sys.argv)
    app.setApplicationName("Hexapod Controller")
    _load_fonts()
    # Appliquer le stylesheet au niveau QApplication pour que le popup
    # des QComboBox (qui est une top-level window) herite des styles
    app.setStyleSheet(DARK_STYLESHEET)

    # Drop shadow sur tous les QPushButton + QGroupBox[raised] — install avant creation widgets
    _shadow_filter = _ShadowFilter()
    app.installEventFilter(_shadow_filter)

    # Patch pour supprimer les bandes blanches des popups QComboBox
    # (le container popup de Qt utilise QFrame avec un frame natif)
    from PySide6.QtWidgets import QComboBox, QListView, QFrame

    def _patch_combobox(cb: QComboBox):
        view = cb.view()
        # Pas de coins arrondis sur la vue pour eviter les corners coupes
        view.setStyleSheet(
            "QListView, QAbstractItemView {"
            "  background: #060c18;"
            "  border: 1px solid #00d4ff;"
            "  outline: 0;"
            "}"
            "QListView::item, QAbstractItemView::item {"
            "  padding: 5px 10px;"
            "  background: transparent;"
            "  color: #d6e4ff;"
            "}"
            "QListView::item:selected, QAbstractItemView::item:selected {"
            "  background: transparent;"
            "  color: #00d4ff;"
            "}"
            "QListView::item:hover, QAbstractItemView::item:hover {"
            "  background: #00d4ff;"
            "  color: #060c18;"
            "}"
        )
        # Container parent : fond meme couleur que le popup, pas de frame natif
        parent = view.parent()
        if parent is not None:
            if hasattr(parent, "setFrameShape"):
                parent.setFrameShape(QFrame.Shape.NoFrame)
            parent.setStyleSheet("background: #060c18; border: none;")
            parent.setContentsMargins(0, 0, 0, 0)
        cb.view().setFixedWidth(cb.width())

    # Hook sur tous les QComboBox crees
    original_show_popup = QComboBox.showPopup
    def _show_popup(self):
        _patch_combobox(self)
        original_show_popup(self)
    QComboBox.showPopup = _show_popup

    window = MainWindow(host=args.host, port=args.port)

    # Ctrl+C dans le terminal → close propre (cleanup TCP + servos) + quit
    def _on_sigint(signum, frame):
        print("\n[SIGINT] Fermeture propre de la GUI...")
        window.close()
        app.quit()

    signal.signal(signal.SIGINT, _on_sigint)

    # Timer qui réveille périodiquement l'event loop Qt pour que Python
    # puisse traiter les signaux POSIX (Qt est bloqué dans app.exec sinon).
    _sigint_timer = QTimer()
    _sigint_timer.start(200)
    _sigint_timer.timeout.connect(lambda: None)

    # Detection robuste de la taille d'ecran :
    #   Qt (via xcb) peut reporter 0x0 si aucun output HDMI n'est "connected"
    #   (cas typique d'une Pi en headless + VNC). On parse xrandr en fallback.
    def _get_screen_size():
        # Essai 1 : Qt
        scr = app.primaryScreen()
        if scr is not None:
            g = scr.geometry()
            if g.width() > 0 and g.height() > 0:
                return g.width(), g.height()
        # Essai 2 : xrandr -> "Screen 0: minimum ..., current W x H, ..."
        try:
            import subprocess, re
            out = subprocess.check_output(["xrandr"], text=True, timeout=2)
            m = re.search(r"current\s+(\d+)\s*x\s*(\d+)", out)
            if m:
                return int(m.group(1)), int(m.group(2))
        except Exception:
            pass
        # Essai 3 : env var manuelle HEXAPOD_GUI_SIZE=1920x1080
        size_str = os.environ.get("HEXAPOD_GUI_SIZE", "")
        if "x" in size_str:
            try:
                w, h = size_str.split("x")
                return int(w), int(h)
            except Exception:
                pass
        # Fallback raisonnable
        return 1920, 1080

    scr_w, scr_h = _get_screen_size()

    # Diagnostic
    print("=== GUI DISPLAY DIAG ===")
    print(f"  DISPLAY env            = {os.environ.get('DISPLAY', 'NOT SET')}")
    print(f"  WAYLAND_DISPLAY env    = {os.environ.get('WAYLAND_DISPLAY', 'NOT SET')}")
    print(f"  QT_QPA_PLATFORM env    = {os.environ.get('QT_QPA_PLATFORM', 'NOT SET')}")
    print(f"  HEXAPOD_GUI_FULLSCREEN = {os.environ.get('HEXAPOD_GUI_FULLSCREEN', '0')}")
    for i, s in enumerate(app.screens()):
        g = s.geometry()
        a = s.availableGeometry()
        print(f"  Screen[{i}] '{s.name()}' Qt_geom={g.width()}x{g.height()}"
              f" avail={a.width()}x{a.height()} dpi={s.logicalDotsPerInch():.0f}")
    print(f"  Resolved screen size   = {scr_w}x{scr_h}")

    # Contournement du bug Qt sur VNC/XRandR ou aucun output n'est "connected"
    # et Qt reporte screen=0x0. On force la taille voulue.
    fullscreen = os.environ.get("HEXAPOD_GUI_FULLSCREEN", "") == "1"

    if fullscreen:
        # showFullScreen = pas de titlebar, pas de panel Pi (couvre tout).
        win_w, win_h = scr_w, scr_h
        win_x, win_y = 0, 0
    else:
        # Mode fenetre : reserver pour la titlebar Qt (en haut) et la
        # barre des taches Pi OS (en bas), sinon la fenetre deborde.
        TITLEBAR_HEIGHT = 36
        PI_PANEL_HEIGHT = 50
        win_w = scr_w
        win_h = scr_h - TITLEBAR_HEIGHT - PI_PANEL_HEIGHT
        win_x, win_y = 0, TITLEBAR_HEIGHT

    window.setMinimumSize(win_w, win_h)
    window.resize(win_w, win_h)
    window.setGeometry(win_x, win_y, win_w, win_h)

    if fullscreen:
        window.showFullScreen()
        app.processEvents()
        # Re-force la taille apres show() au cas ou le WM resize
        window.resize(scr_w, scr_h)
        window.move(0, 0)
    else:
        window.show()
        app.processEvents()
        window.resize(win_w, win_h)
        window.move(win_x, win_y)
        window.setWindowState(window.windowState() | Qt.WindowState.WindowMaximized)

    # Apres affichage, re-diagnostic
    app.processEvents()
    g = window.geometry()
    fg = window.frameGeometry()
    print(f"  Window geometry        = {g.width()}x{g.height()}+{g.x()}+{g.y()}")
    print(f"  Window frame           = {fg.width()}x{fg.height()}+{fg.x()}+{fg.y()}")
    print(f"  Window state           = {window.windowState()}")
    print("=========================")
    sys.stdout.flush()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
