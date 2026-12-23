"""Theme sombre futuriste type HUD NASA/sci-fi pour la GUI hexapod."""

import os as _os

_ICONS_DIR = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "icons")
_CHEVRON_DOWN = _os.path.join(_ICONS_DIR, "chevron_down.svg").replace("\\", "/")
_CHEVRON_UP = _os.path.join(_ICONS_DIR, "chevron_up.svg").replace("\\", "/")
_CHECK = _os.path.join(_ICONS_DIR, "check.svg").replace("\\", "/")

# Palette inspiree Artemis II mission tracker
COL_BG = "#0a1129"         # fond principal (navy profond)
COL_SURFACE = "#141e3d"    # fond des cadres (navy moyen)
COL_OVERLAY = "#1e2a52"    # bordures, hover, sub-panels
COL_PANEL = "#1c2850"      # panels (boutons non-selectionnes)
COL_SEP = "#2e3d6b"        # separateurs
COL_TEXT = "#ffffff"       # texte principal (blanc)
COL_SUBTEXT = "#8a9bbd"    # texte secondaire (gris-bleu)
COL_BLUE = "#00d4ff"       # PRIMARY — cyan vif (boutons selectionnes, titres, CTAs)
COL_BLUE_DIM = "#2b3a66"   # bordure subtile
COL_ACCENT = "#c88a3a"     # orange dore (accent secondaire, hover)
COL_SELECT = "#00d4ff"     # alias de COL_BLUE
COL_GREEN = "#4eff8f"      # vert mint (inspire Artemis, valeurs OK)
COL_RED = "#ff4d6d"        # rouge vif (alertes)
COL_YELLOW = "#ffd166"     # jaune (warning)
COL_PEACH = "#ff9f5a"      # orange
COL_MAUVE = "#bd93f9"      # violet
COL_TEAL = "#2ee6d0"       # teal
COL_DARK = "#070c1d"       # fond tres sombre (ex: log)

# Fond "noir profond" commun aux sous-cadres (QGroupBox standard — Actions,
# Modes, Gaits, etc.) et aux elements qui doivent se fondre avec eux :
# titres de groupbox, placeholder camera arretee, cercle du joystick virtuel.
# Un seul endroit pour changer cette teinte.
COL_FRAME_BG = "#03070f"

# Couleur de reference pour les cadres "raised" (gradient haut → bas)
# Utilise pour : QGroupBox[raised="true"], QTabWidget::pane
COL_PANEL_GRAD_TOP = "#0d1a32"
COL_PANEL_GRAD_BOT = "#040812"

DARK_STYLESHEET = f"""
QMainWindow {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #0a1129,
        stop:1 #070c1d
    );
}}
QWidget {{
    background-color: transparent;
    color: {COL_TEXT};
    font-family: "Chakra Petch", "Exo 2", "Segoe UI", "Noto Sans", sans-serif;
    font-size: 14px;
    font-weight: 500;
}}

QLabel, QCheckBox, QRadioButton {{
    background-color: transparent;
}}

QTabBar {{
    background-color: transparent;
}}

QScrollArea, QScrollArea > QWidget > QWidget {{
    background-color: transparent;
}}

QSplitter {{
    background-color: transparent;
}}

QGroupBox {{
    border: 1.5px solid {COL_BLUE_DIM};
    border-radius: 10px;
    margin-top: 16px;
    padding: 14px 12px 12px 12px;
    font-weight: bold;
    color: {COL_BLUE};
    background-color: {COL_FRAME_BG};
}}
/* Cadres imbriques dans le panneau de gauche (Control / Test Servos /
   Config) : bordure plus fine 1px pour ne pas surcharger la hierarchie
   visuelle — le pane QTabWidget et les cadres raised restent a 1.5px. */
QTabWidget QGroupBox {{
    border: 1px solid {COL_BLUE_DIM};
}}

QGroupBox[raised="true"] {{
    /* Les cadres top-level (Log, Joystick) gardent leur bordure cyan
       diluee pour marquer leur statut de conteneur principal. */
    border: 1.5px solid {COL_BLUE_DIM};
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 {COL_PANEL_GRAD_TOP},
        stop:1 {COL_PANEL_GRAD_BOT}
    );
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 16px;
    padding: 2px 10px;
    color: {COL_BLUE};
    background-color: {COL_FRAME_BG};
    border: 1px solid {COL_BLUE_DIM};
    border-radius: 4px;
    letter-spacing: 1.5px;
    text-transform: uppercase;
    font-size: 11px;
    font-weight: bold;
}}

QPushButton {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #243858,
        stop:1 #182842
    );
    color: {COL_TEXT};
    border: none;
    border-radius: 6px;
    padding: 6px 18px;
    min-height: 24px;
    letter-spacing: 1px;
    font-weight: bold;
    text-transform: uppercase;
    font-size: 11px;
}}
QPushButton:hover {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #2f4878,
        stop:1 #1f3260
    );
    color: {COL_BLUE};
}}
QPushButton:pressed {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #182842,
        stop:1 #243858
    );
    color: {COL_BLUE};
}}
QPushButton:checked {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #33e6ff,
        stop:1 #00a8cc
    );
    color: {COL_DARK};
    border: none;
    font-weight: bold;
}}
QPushButton:disabled {{
    background-color: {COL_BG};
    color: {COL_OVERLAY};
    border: none;
}}

QPushButton[btnStyle="success"] {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #4cdb8a,
        stop:1 #2ea361
    );
    color: {COL_DARK};
}}
QPushButton[btnStyle="success"]:hover {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #5fee9d,
        stop:1 #38b772
    );
}}
QPushButton[btnStyle="success"]:pressed {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #2ea361,
        stop:1 #4cdb8a
    );
}}

QPushButton[btnStyle="danger"] {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #e85c75,
        stop:1 #a93047
    );
    color: {COL_TEXT};
}}
QPushButton[btnStyle="danger"]:hover {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #f57288,
        stop:1 #c14059
    );
}}
QPushButton[btnStyle="danger"]:pressed {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #a93047,
        stop:1 #e85c75
    );
}}

QPushButton[btnStyle="warning"] {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #ee9c5e,
        stop:1 #a8602a
    );
    color: {COL_DARK};
}}
QPushButton[btnStyle="warning"]:hover {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #ffb072,
        stop:1 #c0743a
    );
}}
QPushButton[btnStyle="warning"]:pressed {{
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 #a8602a,
        stop:1 #ee9c5e
    );
}}

QLineEdit {{
    background-color: #0d1828;
    color: {COL_TEXT};
    border: 1px solid {COL_BLUE_DIM};
    border-radius: 6px;
    padding: 5px 10px;
    selection-background-color: {COL_BLUE};
    selection-color: {COL_DARK};
}}
QLineEdit:focus {{
    border-color: {COL_BLUE};
}}

QSpinBox, QDoubleSpinBox {{
    background-color: #0d1828;
    color: {COL_TEXT};
    border: 1px solid {COL_BLUE_DIM};
    border-radius: 6px;
    padding: 3px 4px;
    padding-right: 18px;
}}
QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {COL_BLUE};
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 16px;
    height: 12px;
    border-left: 1px solid {COL_OVERLAY};
    border-bottom: 1px solid {COL_OVERLAY};
    border-top-right-radius: 2px;
    background-color: {COL_SURFACE};
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover {{
    background-color: {COL_BLUE_DIM};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 8 8'><path d='M1 5 L4 2 L7 5' stroke='%2300d4ff' stroke-width='1.5' fill='none' stroke-linecap='round' stroke-linejoin='round'/></svg>");
    width: 8px;
    height: 8px;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 16px;
    height: 12px;
    border-left: 1px solid {COL_OVERLAY};
    border-top: 1px solid {COL_OVERLAY};
    border-bottom-right-radius: 2px;
    background-color: {COL_SURFACE};
}}
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background-color: {COL_BLUE_DIM};
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 8 8'><path d='M1 3 L4 6 L7 3' stroke='%2300d4ff' stroke-width='1.5' fill='none' stroke-linecap='round' stroke-linejoin='round'/></svg>");
    width: 8px;
    height: 8px;
}}

QComboBox {{
    background-color: #0d1828;
    color: {COL_TEXT};
    border: 1px solid {COL_BLUE_DIM};
    border-radius: 6px;
    padding: 4px 8px;
    padding-right: 24px;
    min-height: 22px;
    combobox-popup: 0;
}}
QComboBox:hover {{
    border-color: {COL_BLUE};
}}
QComboBox:focus {{
    border-color: {COL_BLUE};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: center right;
    border: none;
    width: 22px;
    background-color: transparent;
}}
QComboBox::down-arrow {{
    image: url({_CHEVRON_DOWN});
    width: 12px;
    height: 12px;
}}
QComboBox::down-arrow:on {{
    image: url({_CHEVRON_UP});
}}
QComboBox QAbstractItemView {{
    background-color: #060c18;
    color: {COL_TEXT};
    border: 1px solid {COL_BLUE};
    border-radius: 4px;
    outline: 0;
    padding: 0px;
    margin: 0px;
}}
QComboBox QAbstractItemView:focus {{
    outline: 0;
    border: 1px solid {COL_BLUE};
}}
QComboBox QListView {{
    background-color: #060c18;
    border: none;
    outline: 0;
    padding: 0px;
    margin: 0px;
}}
QComboBox QListView::viewport {{
    background-color: #060c18;
}}
QComboBox QFrame {{
    background-color: #060c18;
    border: none;
    padding: 0px;
    margin: 0px;
}}
QComboBox QScrollBar:vertical {{
    background-color: #060c18;
    width: 0px;
    border: none;
}}
QComboBox QScrollBar::handle:vertical {{
    background-color: #060c18;
    border: none;
}}
QComboBox QScrollBar::add-line:vertical,
QComboBox QScrollBar::sub-line:vertical {{
    background-color: #060c18;
    height: 0px;
    border: none;
}}
QComboBox QAbstractItemView::item {{
    padding: 5px 10px;
    background-color: transparent;
    color: {COL_TEXT};
    border: none;
}}
QComboBox QAbstractItemView::item:selected {{
    background-color: transparent;
    color: {COL_BLUE};
}}
QComboBox QAbstractItemView::item:hover {{
    background-color: {COL_BLUE};
    color: #060c18;
}}

QCheckBox {{
    color: {COL_TEXT};
    spacing: 8px;
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border: 1.5px solid {COL_BLUE_DIM};
    border-radius: 3px;
    background-color: {COL_PANEL};
}}
QCheckBox::indicator:hover {{
    border-color: {COL_BLUE};
}}
QCheckBox::indicator:checked {{
    background-color: {COL_BLUE};
    border-color: {COL_BLUE};
    image: url({_CHECK});
}}
QCheckBox::indicator:checked:hover {{
    background-color: {COL_BLUE};
    border-color: {COL_TEXT};
}}

QTextEdit, QPlainTextEdit {{
    background-color: #0e1732;
    color: {COL_SUBTEXT};
    border: 1px solid {COL_BLUE_DIM};
    border-radius: 6px;
    padding: 4px;
    font-family: "Share Tech Mono", "JetBrains Mono", "Fira Code", monospace;
    font-size: 11px;
}}

QLabel {{
    color: {COL_TEXT};
    background-color: transparent;
}}

QLabel[heading="true"] {{
    font-size: 15px;
    font-weight: bold;
    color: {COL_BLUE};
    letter-spacing: 1px;
    text-transform: uppercase;
}}

QLabel[value="true"] {{
    font-size: 18px;
    font-weight: bold;
    font-family: "Share Tech Mono", "JetBrains Mono", "Fira Code", monospace;
    color: {COL_BLUE};
}}

QSlider::groove:horizontal {{
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 {COL_BLUE},
        stop:0.2 #5a8090,
        stop:0.35 {COL_ACCENT},
        stop:0.5 {COL_ACCENT},
        stop:0.65 {COL_ACCENT},
        stop:0.8 #5a8090,
        stop:1 {COL_BLUE}
    );
    height: 6px;
    border-radius: 3px;
    border: 1px solid {COL_BLUE_DIM};
}}
QSlider::sub-page:horizontal {{
    background: transparent;
    height: 6px;
    border-radius: 3px;
}}
QSlider::add-page:horizontal {{
    background: transparent;
    height: 6px;
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    background-color: {COL_BLUE};
    width: 16px;
    height: 16px;
    margin: -7px 0;
    border-radius: 10px;
    border: 2px solid #060c18;
}}

QScrollBar:vertical {{
    background-color: {COL_DARK};
    width: 8px;
    border-radius: 4px;
}}
QScrollBar::handle:vertical {{
    background-color: {COL_OVERLAY};
    border-radius: 4px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background-color: {COL_BLUE_DIM};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}

QTabWidget::pane {{
    border: 1.5px solid {COL_BLUE_DIM};
    border-top-left-radius: 0px;
    border-top-right-radius: 10px;
    border-bottom-left-radius: 10px;
    border-bottom-right-radius: 10px;
    background-color: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 {COL_PANEL_GRAD_TOP},
        stop:1 {COL_PANEL_GRAD_BOT}
    );
    top: -1px;
}}
QTabBar::tab {{
    /* Non selectionne : meme fond que les QGroupBox pour que les onglets
       se fondent avec les sous-cadres du panneau. */
    background-color: {COL_FRAME_BG};
    color: {COL_SUBTEXT};
    border: 1.5px solid {COL_BLUE_DIM};
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 7px 18px;
    margin-right: 3px;
    letter-spacing: 1.5px;
    text-transform: uppercase;
    font-size: 11px;
    font-weight: bold;
}}
QTabBar::tab:selected {{
    /* Selectionne : meme fond que le pane du TabWidget (top stop du
       gradient) pour que l'onglet actif se continue visuellement dans le
       panneau en dessous. Bordures top/sides en cyan vif pour matcher
       le trait du bas. */
    background-color: {COL_PANEL_GRAD_TOP};
    color: {COL_BLUE};
    border: 1.5px solid {COL_BLUE};
    border-bottom: 2px solid {COL_BLUE};
    border-bottom-left-radius: 0px;
    border-bottom-right-radius: 0px;
}}
QTabBar::tab:hover:!selected {{
    background-color: #0a1320;
    color: {COL_TEXT};
}}

QSplitter::handle {{
    background-color: transparent;
}}
QSplitter::handle:horizontal {{
    width: 12px;
    border-left: 5px solid transparent;
    border-right: 5px solid transparent;
    background-color: transparent;
}}
QSplitter::handle:vertical {{
    height: 12px;
    border-top: 5px solid transparent;
    border-bottom: 5px solid transparent;
    background-color: transparent;
}}
QSplitter::handle:horizontal:hover {{
    border-left: 5px solid transparent;
    border-right: 5px solid transparent;
    background-color: {COL_ACCENT};
}}
QSplitter::handle:vertical:hover {{
    border-top: 5px solid transparent;
    border-bottom: 5px solid transparent;
    background-color: {COL_ACCENT};
}}

QToolTip {{
    background-color: {COL_PANEL};
    color: {COL_BLUE};
    border: 1px solid {COL_BLUE};
    padding: 4px;
}}
"""
