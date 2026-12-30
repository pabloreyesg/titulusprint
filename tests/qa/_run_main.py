"""Lanza app.main.main() offscreen con QSettings ini temporal y lo cierra solo (usado por QA)."""
import json
import os
import sys

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication, QLabel

# QA: QSettings(org, app) usa SIEMPRE formato nativo (ignora setDefaultFormat); se fuerza
# ini temporal para no tocar ~/Library/Preferences del usuario (p.ej. migrate_old_settings).
import PySide6.QtCore as _qc  # noqa: E402
_RealQSettings = _qc.QSettings


class _SafeQSettings(_RealQSettings):
    def __init__(self, *a, **k):  # noqa: ANN002, ANN003
        if len(a) in (1, 2) and all(isinstance(x, str) for x in a) and not k:
            super().__init__(_RealQSettings.Format.IniFormat, _RealQSettings.Scope.UserScope, *a)
        else:
            super().__init__(*a, **k)


_qc.QSettings = _SafeQSettings
QSettings.setDefaultFormat(QSettings.Format.IniFormat)
for scope in (QSettings.Scope.UserScope, QSettings.Scope.SystemScope):
    QSettings.setPath(QSettings.Format.IniFormat, scope, os.environ["QA_SETTINGS_DIR"])

import app.main as m  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402

orig_init = MainWindow.__init__


def patched(self, *a, **k):  # noqa: ANN001, ANN002, ANN003
    orig_init(self, *a, **k)
    self.settings.setValue("printer/auto_reconnect", False)

    def finish() -> None:
        with open(os.environ["QA_OUT"], "w", encoding="utf-8") as f:
            json.dump({"title": self.windowTitle(), "elements": len(self.model.doc.elements),
                       "simulated": self.bridge.simulated,
                       "conn": self.findChild(QLabel, "connLabel").text(),
                       "menus": [a.text() for a in self.menuBar().actions()],
                       "status": self.bridge.status().message,
                       "lang_setting": self.settings.value("ui/language")}, f)
        self.undo.setClean()
        QApplication.instance().quit()
    QTimer.singleShot(800, finish)


MainWindow.__init__ = patched
sys.exit(m.main([sys.argv[0], *sys.argv[1:]]))
