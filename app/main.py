"""Punto de entrada: `python -m app.main [etiqueta.titulus | plantilla.plabel]`."""
from __future__ import annotations

import logging
import os
import sys

from PySide6.QtCore import QCoreApplication, QLibraryInfo, QLocale, QSettings, QTimer, QTranslator
from PySide6.QtWidgets import QApplication

from app.i18n import AVAILABLE, DEFAULT, set_language
from app.ui.backend_factory import get_backend
from app.ui.bridge import BackendBridge
from app.ui.icons import app_icon
from app.ui.lifecycle import cleanup_before_exit, install_exit_guard
from app.ui.main_window import FILE_EXTENSIONS, LANGUAGE_KEY, MainWindow
from app.ui.theme import follow_system_theme
from app.version import APP_NAME

ORG_NAME = "TitulusPrint"
ORG_DOMAIN = "titulusprint.app"
_OLD_ORG = _OLD_APP = "PrintLabel"
_OLD_DOMAIN = "printlabel.local"
_MIGRATED_KEY = "meta/migrated_from_printlabel"


def old_settings() -> QSettings:
    """QSettings de la app antigua, con el mismo formato/ámbito con que los creaba.

    La app vieja usaba QSettings() con organizationName «PrintLabel» y
    organizationDomain «printlabel.local». En macOS el almacén se deriva del DOMINIO
    (com.printlabel-local.PrintLabel.plist); en Windows/Linux, del NOMBRE de organización.
    """
    org = _OLD_DOMAIN if sys.platform == "darwin" else _OLD_ORG
    return QSettings(QSettings.Format.NativeFormat, QSettings.Scope.UserScope, org, _OLD_APP)


_APP_KEY_PREFIXES = ("files/", "print/", "printer/", "view/", "window/", "batch/", "ui/")


def _is_app_key(key: str) -> bool:
    return key.startswith(_APP_KEY_PREFIXES)


def migrate_old_settings(new: QSettings | None = None, old: QSettings | None = None) -> bool:
    """Copia los ajustes de «PrintLabel» al almacén por defecto de TitulusPrint (una vez).

    `new` por defecto = QSettings() (requiere organización/app ya configuradas).
    Devuelve True si copió algo. Solo marca la migración tras comprobar el almacén viejo.
    """
    new = new if new is not None else QSettings()
    if new.value(_MIGRATED_KEY, False, type=bool):
        return False
    old = old if old is not None else old_settings()
    # En macOS allKeys() incluye claves globales del sistema (Apple*, NS*, com/apple/…):
    # solo se copian las de la app, y sin sobrescribir lo que ya exista en el almacén nuevo.
    existing = {k for k in new.allKeys() if _is_app_key(k)}
    copied = False
    for key in old.allKeys():
        if _is_app_key(key) and key not in existing:
            new.setValue(key, old.value(key))
            copied = True
    new.setValue(_MIGRATED_KEY, True)
    new.sync()
    return copied


def resolve_language(settings: QSettings) -> str:
    """Prioridad: TITULUSPRINT_LANG > QSettings (ui/language) > «en»."""
    lang = os.environ.get("TITULUSPRINT_LANG") or str(settings.value(LANGUAGE_KEY, DEFAULT) or DEFAULT)
    return set_language(lang if lang.split("_")[0] in AVAILABLE else DEFAULT)


def install_qt_translations(app: QApplication, lang: str) -> None:
    """Traduce los textos propios de Qt (botones estándar de QMessageBox, etc.)."""
    if lang == "en":
        return
    tr = QTranslator(app)
    path = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if tr.load(QLocale(lang), "qtbase", "_", path):
        app.installTranslator(tr)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    QCoreApplication.setOrganizationName(ORG_NAME)
    QCoreApplication.setOrganizationDomain(ORG_DOMAIN)
    QCoreApplication.setApplicationName(APP_NAME)
    migrate_old_settings()
    lang = resolve_language(QSettings())      # ANTES de construir la ventana
    app = QApplication(argv)
    install_exit_guard()
    install_qt_translations(app, lang)
    app.setWindowIcon(app_icon())
    follow_system_theme(app)

    backend, simulated = get_backend()
    bridge = BackendBridge(backend, simulated)
    win = MainWindow(bridge)
    files = [a for a in argv[1:] if a.lower().endswith(FILE_EXTENSIONS)]
    if files:
        win.load_path(files[0])
    win.show()
    QTimer.singleShot(400, win.auto_reconnect)
    code = app.exec()
    cleanup_before_exit(app, win, backend)
    del win
    return code


if __name__ == "__main__":
    exit_code = main()
    # Último recurso: evita los destructores estáticos de Qt tras finalizar Python.
    logging.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(exit_code)
