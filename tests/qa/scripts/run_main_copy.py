"""Subproceso QA (BUG-12): ejecuta `python -m app.main` (rama __main__ con os._exit) con un
QTimer que copia un elemento, guarda ajustes y llama a app.quit()."""
import json
import os
import runpy
import sys

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication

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

from app.ui.main_window import MainWindow  # noqa: E402

orig_init = MainWindow.__init__


def patched(self, *a, **k):  # noqa: ANN001, ANN002, ANN003
    orig_init(self, *a, **k)
    self.settings.setValue("printer/auto_reconnect", False)

    def go() -> None:
        self.add_text()
        self.copy_selection()
        self.settings.setValue("qa/marker", "persistido")
        self.undo.setClean()
        with open(os.environ["QA_OUT"], "w", encoding="utf-8") as f:
            json.dump({"copied": QApplication.clipboard().text()}, f)
        QApplication.instance().quit()
    QTimer.singleShot(500, go)


MainWindow.__init__ = patched
sys.argv = ["app.main", *sys.argv[1:]]
runpy.run_module("app.main", run_name="__main__", alter_sys=True)
