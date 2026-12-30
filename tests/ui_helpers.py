"""Utilidades compartidas por los tests de UI (sin pytest-qt)."""
from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from app.ui.bridge import BackendBridge
from app.ui.fake_backend import FakeBackend

SCRATCH = os.environ.get("PRINTLABEL_SCREENSHOTS", "")


def wait_until(cond: Callable[[], bool], timeout: float = 5.0) -> None:
    """Procesa eventos Qt hasta que `cond()` sea cierto (o falla por tiempo)."""
    app = QApplication.instance()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("Tiempo de espera agotado")


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication([])
    from app.ui.theme import apply_theme
    apply_theme(app)
    return app


@pytest.fixture
def messages(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Sustituye los QMessageBox modales por un registro."""
    log: list[tuple[str, str]] = []

    def fake(kind: str, ret: QMessageBox.StandardButton) -> Callable[..., QMessageBox.StandardButton]:
        def _f(_parent: object, title: str, text: str, *a: object, **k: object) -> QMessageBox.StandardButton:
            log.append((kind, f"{title}: {text}"))
            return ret
        return _f

    monkeypatch.setattr(QMessageBox, "critical", fake("critical", QMessageBox.StandardButton.Ok))
    monkeypatch.setattr(QMessageBox, "warning", fake("warning", QMessageBox.StandardButton.Ok))
    monkeypatch.setattr(QMessageBox, "information", fake("information", QMessageBox.StandardButton.Ok))
    monkeypatch.setattr(QMessageBox, "question", fake("question", QMessageBox.StandardButton.Discard))
    return log


@pytest.fixture
def settings(tmp_path) -> QSettings:  # noqa: ANN001
    return QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend(delay_s=0.02)


@pytest.fixture
def bridge(qapp: QApplication, backend: FakeBackend) -> BackendBridge:
    return BackendBridge(backend, simulated=True)


@pytest.fixture
def window(qapp: QApplication, bridge: BackendBridge, settings: QSettings,
           messages: list) -> Iterator:  # noqa: ANN001
    from app.ui.main_window import MainWindow
    w = MainWindow(bridge, settings)
    w.resize(1200, 760)
    w.show()
    qapp.processEvents()
    yield w
    w.undo.setClean()
    w.close()
    w.deleteLater()
    qapp.processEvents()


def connect_fake(bridge: BackendBridge, name: str = "Impresora simulada") -> None:
    from app.backend.api import ConnState, DeviceInfo
    bridge.backend.connect(DeviceInfo("mock", "mock://simulada", name)).result(timeout=5)
    wait_until(lambda: bridge.status().state == ConnState.CONNECTED)


def screenshot(widget, name: str) -> None:  # noqa: ANN001
    """Guarda una captura si se definió PRINTLABEL_SCREENSHOTS=<carpeta>."""
    if SCRATCH:
        os.makedirs(SCRATCH, exist_ok=True)
        widget.grab().save(os.path.join(SCRATCH, name))
