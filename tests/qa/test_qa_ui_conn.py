"""QA: indicador de conexión (btnConnectToolbar, connLabel) y aviso de pérdida de conexión."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QAction, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QPushButton, QToolButton

from app.backend.api import ConnState, DeviceInfo, PrinterStatus
from app.ui.conn_status import button_text, short_name, state_color, status_text

from .conftest import connect_mock, wait_until

PT260_USB = DeviceInfo("usb", "usb:0483:5720:1:2", "PT-260 (USB)")


def label(w) -> QLabel:  # noqa: ANN001
    lb = w.findChild(QLabel, "connLabel")
    assert lb is not None
    return lb


def button(w) -> QToolButton:  # noqa: ANN001
    b = w.findChild(QToolButton, "btnConnectToolbar")
    assert b is not None
    return b


def colour(widget) -> str:  # noqa: ANN001
    ss = widget.styleSheet().lower()
    return ss


# ---------------------------------------------------------- funciones puras
@pytest.mark.parametrize("st,text", [
    (PrinterStatus(ConnState.DISCONNECTED), "● Not connected"),
    (PrinterStatus(ConnState.CONNECTED, device=PT260_USB), "● Connected: PT260 (USB)"),
    (PrinterStatus(ConnState.ERROR), "● Connection error"),
])
def test_status_text(st, text) -> None:  # noqa: ANN001
    assert status_text(st) == text


def test_status_text_connecting_printing_prefix() -> None:
    assert status_text(PrinterStatus(ConnState.CONNECTING, device=PT260_USB)).startswith("● Connecting to ")
    assert status_text(PrinterStatus(ConnState.PRINTING, device=PT260_USB)).startswith("● Printing: ")


def test_short_names_and_button_text() -> None:
    assert short_name(PT260_USB) == "PT260"
    assert short_name(DeviceInfo("mock", "mock:simulada", "Impresora simulada")) == "Simulated"
    assert button_text(PrinterStatus(ConnState.DISCONNECTED)) == "Connect"
    assert button_text(PrinterStatus(ConnState.CONNECTING, device=PT260_USB)) == "Connecting…"
    assert button_text(PrinterStatus(ConnState.CONNECTED, device=PT260_USB)) == "PT260"
    assert button_text(PrinterStatus(ConnState.ERROR, device=PT260_USB)) == "Connect"


@pytest.mark.parametrize("state,light", [
    (ConnState.DISCONNECTED, "#d93025"), (ConnState.ERROR, "#d93025"),
    (ConnState.CONNECTED, "#1e8e3e"), (ConnState.CONNECTING, "#e37400"),
    (ConnState.PRINTING, "#e37400"),
])
def test_state_colours_light(qapp, state, light) -> None:  # noqa: ANN001
    assert state_color(state).name() == light


def test_state_colours_dark_text(qapp, monkeypatch) -> None:  # noqa: ANN001
    import app.ui.conn_status as cs
    monkeypatch.setattr(cs, "palette_is_dark", lambda: True)
    assert state_color(ConnState.DISCONNECTED, for_text=True).name() == "#f28b82"
    assert state_color(ConnState.CONNECTED, for_text=True).name() == "#81c995"
    assert state_color(ConnState.CONNECTING, for_text=True).name() == "#fdd663"


# -------------------------------------------------------------- en la ventana
def test_initial_disconnected(window) -> None:  # noqa: ANN001
    assert label(window).text() == "● Not connected"
    assert label(window).property("connState") == "disconnected"
    assert button(window).property("connState") == "disconnected"
    assert button(window).text() == "Connect"
    assert "#d93025" in colour(button(window))
    assert window.findChild(QAction, "actConnect") is not None


def test_connected_to_simulated(window, svc) -> None:  # noqa: ANN001
    connect_mock(svc)
    wait_until(lambda: label(window).property("connState") == "connected")
    assert label(window).text() == "● Connected: Simulated printer"
    assert button(window).text() == "Simulated"
    assert button(window).property("connState") == "connected"
    assert "#1e8e3e" in colour(button(window))
    assert "#1e8e3e" in colour(label(window)) or "#81c995" in colour(label(window))


def test_conn_label_click_opens_connect_dialog(window, no_exec) -> None:  # noqa: ANN001
    lb = label(window)
    QTest.mouseClick(lb, Qt.MouseButton.LeftButton, pos=QPoint(3, 3))
    assert any(d.objectName() == "connectDialog" for d in no_exec)


def test_toolbar_button_opens_connect_dialog(window, no_exec) -> None:  # noqa: ANN001
    button(window).click()
    assert any(d.objectName() == "connectDialog" for d in no_exec)


def test_unexpected_loss_shows_warning(window, svc) -> None:  # noqa: ANN001
    connect_mock(svc)
    wait_until(lambda: label(window).property("connState") == "connected")
    svc._loop.call_soon_threadsafe(svc._on_lost)
    wait_until(lambda: label(window).property("connState") == "disconnected")
    msg = window.statusBar().currentMessage()
    assert msg.startswith("⚠ Connection to Simulated was lost")
    assert button(window).text() == "Connect"


def test_user_disconnect_shows_no_loss_warning(window, svc, no_exec) -> None:  # noqa: ANN001
    connect_mock(svc)
    wait_until(lambda: label(window).property("connState") == "connected")
    window.findChild(QAction, "actConnect").trigger()
    dlg = [d for d in no_exec if d.objectName() == "connectDialog"][-1]
    dlg.findChild(QPushButton, "btnDisconnect").click()
    wait_until(lambda: label(window).property("connState") == "disconnected")
    wait_until(lambda: True, 0.1)
    assert "was lost" not in window.statusBar().currentMessage()
    assert window.bridge.user_disconnect is False        # se restablece
    dlg.close()
    # una pérdida posterior (tras reconectar) sí debe avisar
    connect_mock(svc)
    wait_until(lambda: label(window).property("connState") == "connected")
    svc._loop.call_soon_threadsafe(svc._on_lost)
    wait_until(lambda: "was lost" in window.statusBar().currentMessage())


def test_printing_state_amber(window, svc) -> None:  # noqa: ANN001
    seen: list = []
    connect_mock(svc)
    wait_until(lambda: label(window).property("connState") == "connected")
    window.bridge.statusChanged.connect(
        lambda st: seen.append((st.state, label(window).text(), button(window).styleSheet())))
    from app.backend.api import PrintOptions
    from app.model.label import LabelDocument
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    wait_until(lambda: label(window).property("connState") == "connected")
    wait_until(lambda: True, 0.1)
    printing = [s for s in seen if s[0] == ConnState.PRINTING]
    assert printing
    assert printing[0][1].startswith("● Printing: Simulated printer")
    assert "#e37400" in printing[0][2].lower()


def test_error_state_after_failed_connect(window, svc, tmp_path) -> None:  # noqa: ANN001
    svc.jobs_dir = tmp_path / "f"
    (tmp_path / "f").write_text("bloquea mkdir", encoding="utf-8", newline="")
    svc.jobs_dir = tmp_path / "f" / "sub"
    from app.backend.transports.mock import MOCK_DEVICE
    with pytest.raises(Exception):
        svc.connect(MOCK_DEVICE).result(5)
    wait_until(lambda: label(window).property("connState") == "error")
    assert label(window).text() == "● Connection error"
    assert "#d93025" in colour(button(window))
    # CONNECTING -> ERROR no es una "pérdida"
    assert "was lost" not in window.statusBar().currentMessage()
