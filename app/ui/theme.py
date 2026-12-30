"""Estilo moderno (Fusion) con paleta clara u oscura según el sistema."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

ACCENT = QColor(0, 122, 255)


def is_dark() -> bool:
    hints = QGuiApplication.styleHints()
    return hints.colorScheme() == Qt.ColorScheme.Dark


def _palette(dark: bool) -> QPalette:
    p = QPalette()
    if dark:
        base, window, text, mid = QColor(30, 30, 32), QColor(40, 40, 43), QColor(235, 235, 240), QColor(60, 60, 64)
        alt, button = QColor(36, 36, 39), QColor(52, 52, 56)
    else:
        base, window, text, mid = QColor(255, 255, 255), QColor(244, 244, 246), QColor(28, 28, 30), QColor(210, 210, 214)
        alt, button = QColor(248, 248, 250), QColor(252, 252, 253)
    roles = {
        QPalette.ColorRole.Window: window, QPalette.ColorRole.WindowText: text,
        QPalette.ColorRole.Base: base, QPalette.ColorRole.AlternateBase: alt,
        QPalette.ColorRole.Text: text, QPalette.ColorRole.Button: button,
        QPalette.ColorRole.ButtonText: text, QPalette.ColorRole.ToolTipBase: base,
        QPalette.ColorRole.ToolTipText: text, QPalette.ColorRole.Highlight: ACCENT,
        QPalette.ColorRole.HighlightedText: QColor(255, 255, 255), QPalette.ColorRole.Mid: mid,
        QPalette.ColorRole.Link: ACCENT, QPalette.ColorRole.PlaceholderText: QColor(140, 140, 146),
    }
    for role, color in roles.items():
        p.setColor(role, color)
    disabled = QColor(130, 130, 136)
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
        p.setColor(QPalette.ColorGroup.Disabled, role, disabled)
    return p


STYLESHEET = """
QToolBar { border: none; spacing: 2px; padding: 3px; }
QToolButton { border-radius: 6px; padding: 3px 4px; }
QToolButton:hover { background: rgba(127,127,127,0.18); }
QToolButton:checked { background: rgba(0,122,255,0.22); }
QGroupBox { font-weight: 600; border: 1px solid palette(mid); border-radius: 8px;
            margin-top: 12px; padding: 8px 6px 6px 6px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QDockWidget::title { padding: 6px; font-weight: 600; }
QListWidget { border-radius: 6px; }
QPushButton { border-radius: 6px; padding: 5px 12px; }
QStatusBar QLabel { padding: 0 6px; }
"""


def apply_theme(app: QApplication, dark: bool | None = None) -> None:
    app.setStyle("Fusion")
    app.setPalette(_palette(is_dark() if dark is None else dark))
    app.setStyleSheet(STYLESHEET)


def follow_system_theme(app: QApplication) -> None:
    """Aplica el tema y lo actualiza si el sistema cambia de claro a oscuro."""
    apply_theme(app)
    QGuiApplication.styleHints().colorSchemeChanged.connect(lambda _s: apply_theme(app))
