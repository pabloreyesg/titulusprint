"""Fixtures de QA independiente.

Garantías de seguridad (autouse):
- QT_QPA_PLATFORM=offscreen antes de importar Qt.
- PRINTLABEL_CONFIG apunta a un JSON temporal con mock_dir temporal (nunca ~/Documents
  ni ~/.printlabel).
- Escaneo BLE / USB y apertura de transportes reales quedan PROHIBIDOS: si algún código
  los intenta usar, el test falla con AssertionError.
- QMessageBox / QFileDialog / QDialog.exec nunca bloquean (se sustituyen por registros).
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest  # noqa: E402

FORBIDDEN_HOME_DIRS = [Path.home() / ".printlabel", Path.home() / "Documents" / "printlabel_jobs",
                       Path.home() / ".titulusprint", Path.home() / "Documents" / "TitulusPrint jobs"]
PREFS_DIR = Path.home() / "Library" / "Preferences"


def _prefs_snapshot() -> dict:
    """mtime de los plist nativos de la app (QSettings nativos en macOS)."""
    if not PREFS_DIR.is_dir():
        return {}
    return {p.name: p.stat().st_mtime for p in PREFS_DIR.iterdir()
            if "titulusprint" in p.name.lower() or "printlabel" in p.name.lower()}


# --------------------------------------------------------------------------- seguridad
@pytest.fixture(autouse=True)
def qa_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Config temporal del backend (PRINTLABEL_CONFIG) con mock_dir temporal."""
    cfg = tmp_path / "printlabel_config.json"
    jobs = tmp_path / "jobs"
    cfg.write_text(json.dumps({"mock_dir": str(jobs), "show_mock": True,
                               "status_poll_s": 0}), "utf-8", newline="")
    monkeypatch.setenv("TITULUSPRINT_CONFIG", str(cfg))
    monkeypatch.setenv("PRINTLABEL_CONFIG", str(cfg))
    for v in ("PRINTLABEL_FAKE", "TITULUSPRINT_FAKE", "TITULUSPRINT_LANG"):
        monkeypatch.delenv(v, raising=False)
    import app.backend.config as config_mod
    # rutas por defecto/legado apuntan a tmp (y distintas de cfg: no se dispara la migración real)
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG_PATH", tmp_path / "default_home" / "config.json")
    monkeypatch.setattr(config_mod, "LEGACY_CONFIG_PATH", tmp_path / "legacy_home" / "config.json")
    monkeypatch.setattr(config_mod, "DEFAULT_JOBS_DIR", jobs)
    import app.backend.transports.mock as mock_mod
    monkeypatch.setattr(mock_mod, "DEFAULT_JOBS_DIR", jobs)
    return cfg


@pytest.fixture(autouse=True)
def no_real_hardware(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cualquier intento de escaneo/conexión real (BLE o USB) falla el test."""
    def forbidden(*_a: object, **_k: object):  # noqa: ANN202
        raise AssertionError("QA: acceso a hardware real (BLE/USB) prohibido en tests")

    async def aforbidden(*_a: object, **_k: object):  # noqa: ANN202
        forbidden()

    import app.backend.transports.ble as ble
    import app.backend.transports.usb as usb
    monkeypatch.setattr(ble, "scan_ble", aforbidden)
    monkeypatch.setattr(ble.BleTransport, "open", aforbidden)
    monkeypatch.setattr(usb, "scan_usb_all", forbidden)
    monkeypatch.setattr(usb, "scan_usb_printers", forbidden)
    monkeypatch.setattr(usb, "scan_serial_ports", forbidden)
    monkeypatch.setattr(usb, "make_usb_transport", forbidden)
    monkeypatch.setattr(usb.UsbPrinterTransport, "open", aforbidden)
    monkeypatch.setattr(usb.SerialTransport, "open", aforbidden)


@pytest.fixture(autouse=True, scope="session")
def _home_untouched() -> Iterator[None]:
    """Comprueba al final de la sesión que no se creó nada nuevo en el HOME del usuario
    (carpetas de config/trabajos y QSettings nativos en ~/Library/Preferences)."""
    before = {p: (p.exists() and sorted(x.name for x in p.iterdir())) for p in FORBIDDEN_HOME_DIRS}
    prefs = _prefs_snapshot()
    yield
    after = {p: (p.exists() and sorted(x.name for x in p.iterdir())) for p in FORBIDDEN_HOME_DIRS}
    assert before == after, f"QA: los tests escribieron en el HOME: {before} -> {after}"
    assert _prefs_snapshot() == prefs, "QA: los tests modificaron QSettings nativos del usuario"


@pytest.fixture(autouse=True)
def english_ui() -> Iterator[None]:
    """Idioma por defecto (inglés) en cada test; se restaura al terminar."""
    from app import i18n
    prev = i18n.language()
    i18n.set_language("en")
    yield
    i18n.set_language(prev)


# --------------------------------------------------------------------------- utilidades
def wait_until(cond: Callable[[], bool], timeout: float = 5.0, qt: bool = True) -> None:
    """Espera (procesando eventos Qt si hay QApplication) hasta que cond() sea cierto."""
    app = None
    if qt:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if app is not None:
            app.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("Tiempo de espera agotado")


# --------------------------------------------------------------------------- backend real
@pytest.fixture
def svc(qa_config: Path) -> Iterator:
    """PrinterService real (config + mock_dir temporales vía PRINTLABEL_CONFIG)."""
    from app.backend.service import PrinterService
    s = PrinterService()
    yield s
    s.shutdown()


@pytest.fixture
def jobs_dir(qa_config: Path) -> Path:
    return Path(json.loads(qa_config.read_text("utf-8"))["mock_dir"])


# --------------------------------------------------------------------------- Qt
@pytest.fixture(scope="session")
def qapp(tmp_path_factory: pytest.TempPathFactory):  # noqa: ANN201
    from PySide6.QtCore import QCoreApplication, QSettings
    from PySide6.QtWidgets import QApplication
    QCoreApplication.setOrganizationName("PrintLabelQA")
    QCoreApplication.setApplicationName("PrintLabelQA")
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    qs_dir = str(tmp_path_factory.mktemp("qsettings_default"))
    for scope in (QSettings.Scope.UserScope, QSettings.Scope.SystemScope):
        QSettings.setPath(QSettings.Format.IniFormat, scope, qs_dir)
    app = QApplication.instance() or QApplication([])
    from app.ui.theme import apply_theme
    apply_theme(app)
    return app


@pytest.fixture
def settings(tmp_path: Path, qapp):  # noqa: ANN001, ANN201
    from PySide6.QtCore import QSettings
    s = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    s.setValue("printer/auto_reconnect", False)
    return s


@pytest.fixture
def dialogs(monkeypatch: pytest.MonkeyPatch, qapp) -> dict:  # noqa: ANN001
    """QMessageBox estáticos y QFileDialog no bloquean; registran y devuelven lo configurado.

    dialogs["open"] / dialogs["save"]: ruta a devolver por QFileDialog.
    dialogs["question"]: botón a devolver por QMessageBox.question.
    dialogs["log"]: lista de (tipo, texto).
    """
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    state: dict = {"log": [], "open": "", "save": "",
                   "question": QMessageBox.StandardButton.Discard}

    def box(kind: str):  # noqa: ANN202
        def f(_parent, title, text, *a, **k):  # noqa: ANN001, ANN202
            state["log"].append((kind, f"{title}: {text}"))
            return state["question"] if kind == "question" else QMessageBox.StandardButton.Ok
        return staticmethod(f)

    for kind in ("critical", "warning", "information", "question"):
        monkeypatch.setattr(QMessageBox, kind, box(kind))

    def about(_parent, title, text):  # noqa: ANN001, ANN202
        state["log"].append(("about", f"{title}: {text}"))
    monkeypatch.setattr(QMessageBox, "about", staticmethod(about))
    monkeypatch.setattr(QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (state["open"], "")))
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (state["save"], "")))
    return state


@pytest.fixture
def no_exec(monkeypatch: pytest.MonkeyPatch) -> list:
    """QDialog.exec no bloquea: muestra el diálogo y lo registra (el test lo maneja)."""
    from PySide6.QtWidgets import QDialog
    opened: list = []

    def fake_exec(self):  # noqa: ANN001, ANN202
        opened.append(self)
        self.show()
        return 0

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    return opened


def _make_window(bridge, settings):  # noqa: ANN001, ANN202
    from app.ui.main_window import MainWindow
    w = MainWindow(bridge, settings)
    w._ask_save_changes = lambda: __import__("PySide6.QtWidgets", fromlist=["QMessageBox"]) \
        .QMessageBox.StandardButton.Discard
    w.resize(1200, 760)
    w.show()
    return w


@pytest.fixture
def real_bridge(qapp, svc):  # noqa: ANN001, ANN201
    from app.ui.bridge import BackendBridge
    return BackendBridge(svc, simulated=False)


@pytest.fixture
def window(qapp, real_bridge, settings, dialogs, no_exec):  # noqa: ANN001, ANN201
    """MainWindow con el backend REAL (PrinterService + impresora simulada)."""
    w = _make_window(real_bridge, settings)
    qapp.processEvents()
    yield w
    _teardown_window(w, qapp)


@pytest.fixture
def fake_window(qapp, settings, dialogs, no_exec):  # noqa: ANN001, ANN201
    """MainWindow con el FakeBackend."""
    from app.ui.bridge import BackendBridge
    from app.ui.fake_backend import FakeBackend
    w = _make_window(BackendBridge(FakeBackend(delay_s=0.01), simulated=True), settings)
    qapp.processEvents()
    yield w
    _teardown_window(w, qapp)


def _teardown_window(w, qapp) -> None:  # noqa: ANN001
    """Cierra la ventana y libera el portapapeles (evita el segfault de BUG-12 al salir)."""
    from app.ui.lifecycle import release_clipboard
    w.undo.setClean()
    release_clipboard(qapp)
    w.close()
    w.deleteLater()
    qapp.processEvents()


def connect_mock(svc, timeout: float = 5.0) -> None:  # noqa: ANN001
    from app.backend.transports.mock import MOCK_DEVICE
    svc.connect(MOCK_DEVICE).result(timeout)


SCREENSHOT_DIR = os.environ.get("PRINTLABEL_QA_SHOTS", "")


def screenshot(widget, name: str) -> None:  # noqa: ANN001
    if SCREENSHOT_DIR:
        os.makedirs(SCREENSHOT_DIR, exist_ok=True)
        widget.grab().save(os.path.join(SCREENSHOT_DIR, name))
