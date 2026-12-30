"""QA (3ª ronda): zoom automático, CSV extra y semántica de cancelación de BUG-9."""
from __future__ import annotations

import asyncio
import threading

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QAction, QWheelEvent
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QPushButton

from app.backend.transports.mock import MockTransport

from .conftest import connect_mock, screenshot, wait_until


def act(w, name):  # noqa: ANN001, ANN201
    return w.findChild(QAction, name)


def child(w, cls, name):  # noqa: ANN001, ANN201
    c = w.findChild(cls, name)
    assert c is not None, name
    return c


def label_fully_visible(window, slack: int = 1) -> bool:  # noqa: ANN001
    v = window.view
    r = v.mapFromScene(v.label_scene.label_rect()).boundingRect()
    return v.viewport().rect().adjusted(-slack, -slack, slack, slack).contains(r)


# ================================================================ zoom
def fit_zoom(window) -> float:  # noqa: ANN001
    """Zoom de «Ajustar» esperado para el viewport ACTUAL (misma fórmula que el contrato:
    etiqueta + 3 mm de margen, mínimo 50 %). Independiente de DPI, fuentes y barras de
    desplazamiento de cada plataforma."""
    v = window.view
    r = v.label_scene.label_rect().adjusted(-3, -3, 3, 3)
    vw, vh = max(v.viewport().width(), 50), max(v.viewport().height(), 50)
    z = min(vw / (r.width() * v.px_per_mm_real), vh / (r.height() * v.px_per_mm_real))
    return max(v.MIN_ZOOM, min(v.MAX_ZOOM, z))


def fitted(window) -> bool:  # noqa: ANN001
    z, exp = window.view.zoom, fit_zoom(window)
    return abs(z - exp) / exp < 0.03


def test_auto_fit_on_start_and_resize(window, qapp) -> None:  # noqa: ANN001
    wait_until(lambda: fitted(window), 5)
    assert window.view.auto_fit
    zooms = {}
    for w in (900, 1600, 1000):
        window.resize(w, 760)
        wait_until(lambda: fitted(window), 5)        # reajusta al tamaño real del viewport
        zooms[w] = (window.view.viewport().width(), window.view.zoom)
        assert window.view.auto_fit
    (vw900, z900), (vw1600, z1600) = zooms[900], zooms[1600]
    if vw1600 > vw900:                                # la plataforma aplicó el redimensionado
        assert z1600 >= z900
    window.resize(1600, 900)
    wait_until(lambda: fitted(window), 5)
    screenshot(window, "r3_autofit_1600.png")


def test_auto_fit_label_visible_when_it_fits(window, qapp) -> None:  # noqa: ANN001
    """Con el ajuste aplicado, la etiqueta se ve entera (salvo que el zoom mínimo lo impida)."""
    window.resize(1400, 860)
    wait_until(lambda: fitted(window), 5)
    if fit_zoom(window) > window.view.MIN_ZOOM:
        wait_until(lambda: label_fully_visible(window, slack=4), 5)


def test_manual_zoom_disables_auto_fit(window, qapp) -> None:  # noqa: ANN001
    act(window, "actZoomIn").trigger()
    assert not window.view.auto_fit
    z = window.view.zoom
    window.resize(900, 700)
    qapp.processEvents()
    assert window.view.zoom == pytest.approx(z)
    act(window, "actZoomFit").trigger()
    assert window.view.auto_fit
    window.resize(1300, 800)
    qapp.processEvents()
    wait_until(lambda: label_fully_visible(window), 3)


@pytest.mark.parametrize("action", ["actZoomOut", "actZoomReal"])
def test_other_manual_zooms_disable_auto_fit(window, action) -> None:  # noqa: ANN001
    act(window, action).trigger()
    assert not window.view.auto_fit


def test_ctrl_wheel_disables_auto_fit(window, qapp) -> None:  # noqa: ANN001
    v = window.view
    z = v.zoom
    pos = QPointF(v.viewport().rect().center())
    ev = QWheelEvent(pos, QPointF(v.viewport().mapToGlobal(pos.toPoint())), QPoint(0, 0),
                     QPoint(0, 120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(v.viewport(), ev)
    assert v.zoom > z and not v.auto_fit


def test_zoom_minimum_50_percent(window) -> None:  # noqa: ANN001
    for _ in range(40):
        act(window, "actZoomOut").trigger()
    assert window.view.zoom == pytest.approx(0.5)
    window.view.set_zoom(0.01)
    assert window.view.zoom == pytest.approx(0.5)


def test_set_zoom_manual_flag(window) -> None:  # noqa: ANN001
    window.view.set_zoom(2.0, manual=False)
    assert window.view.auto_fit
    window.view.set_zoom(2.0)
    assert not window.view.auto_fit


def test_zoom_label_tracks_zoom(window) -> None:  # noqa: ANN001
    window.view.set_zoom(2.0)
    assert window.zoom_label.text() == "200 %"


def test_big_label_fit_respects_minimum(window, qapp) -> None:  # noqa: ANN001
    sp = window.findChild(__import__("PySide6.QtWidgets", fromlist=["QDoubleSpinBox"]).QDoubleSpinBox,
                          "labelWidthSpin")
    sp.setValue(200)
    qapp.processEvents()
    act(window, "actZoomFit").trigger()
    assert window.view.zoom >= 0.5


# ================================================================ CSV
@pytest.mark.parametrize("content,cols,rows", [
    ('nombre;dir\nAna;"Calle 1; piso 2"\nLuis;"Av 3; 4"\n', ["nombre", "dir"],
     [{"nombre": "Ana", "dir": "Calle 1; piso 2"}, {"nombre": "Luis", "dir": "Av 3; 4"}]),
    ('nombre,precio\nAna,"1,50"\nLuis,"2,75"\n', ["nombre", "precio"],
     [{"nombre": "Ana", "precio": "1,50"}, {"nombre": "Luis", "precio": "2,75"}]),
    ('nombre;cita\nAna;"dijo ""hola; adiós"""\n', ["nombre", "cita"],
     [{"nombre": "Ana", "cita": 'dijo "hola; adiós"'}]),
    ('producto;marca\nTV 55";LG\nTV 65";Sony\n', ["producto", "marca"],
     [{"producto": 'TV 55"', "marca": "LG"}, {"producto": 'TV 65"', "marca": "Sony"}]),
    ('nombre;dir\nAna;"Calle 1\nPiso 2"\nLuis;x\n', ["nombre", "dir"],
     [{"nombre": "Ana", "dir": "Calle 1\nPiso 2"}, {"nombre": "Luis", "dir": "x"}]),
    ("nombre;nota\nAna;ver (pág 3\nLuis;ok\n", ["nombre", "nota"],
     [{"nombre": "Ana", "nota": "ver (pág 3"}, {"nombre": "Luis", "nota": "ok"}]),
], ids=["quoted-semicolon", "quoted-decimal-comma", "escaped-quotes", "inch-mark",
        "multiline-quoted", "unbalanced-paren"])
def test_csv_quoting_cases(tmp_path, content, cols, rows) -> None:  # noqa: ANN001
    from app.ui.batch import read_csv
    p = tmp_path / "q.csv"
    p.write_text(content, "utf-8", newline="")
    assert read_csv(p) == (cols, rows)


def test_csv_inconsistent_rows(tmp_path) -> None:  # noqa: ANN001
    from app.ui.batch import read_csv
    p = tmp_path / "r.csv"
    p.write_text("a;b;c\n1;2;3\n4;5\n6;7;8;9\n", "utf-8", newline="")
    cols, rows = read_csv(p)
    assert cols == ["a", "b", "c"]
    assert rows[0] == {"a": "1", "b": "2", "c": "3"}
    assert rows[1]["c"] == ""                                # faltan columnas -> vacío
    assert (rows[2]["a"], rows[2]["b"], rows[2]["c"]) == ("6", "7", "8")


def test_csv_mostly_consistent_detects_separator(tmp_path) -> None:  # noqa: ANN001
    from app.ui.batch import sniff_delimiter
    assert sniff_delimiter("a;b\n1;2\n3;4\n5\n6;7\n") == ";"
    assert sniff_delimiter("a,b,c\n1,2,3\n4,5\n") == ","


@pytest.mark.parametrize("content", ["", "\n\n", "﻿"])
def test_csv_empty(tmp_path, content) -> None:  # noqa: ANN001
    from app.ui.batch import read_csv
    p = tmp_path / "e.csv"
    p.write_text(content, "utf-8", newline="")
    assert read_csv(p) == ([], [])


def test_csv_header_only(tmp_path) -> None:  # noqa: ANN001
    from app.ui.batch import read_csv
    p = tmp_path / "h.csv"
    p.write_text("a;b\n", "utf-8", newline="")
    assert read_csv(p) == (["a", "b"], [])


def test_batch_dialog_empty_and_header_only(window, no_exec, dialogs, tmp_path) -> None:  # noqa: ANN001
    t = window.add_text()
    window._props_edited(t.id, {"text": "{{a}}"}, "")
    act(window, "actBatch").trigger()
    dlg = [d for d in no_exec if d.objectName() == "batchDialog"][-1]
    for content in ("", "a;b\n"):
        p = tmp_path / "x.csv"
        p.write_text(content, "utf-8", newline="")
        dlg.load_csv(str(p))
        assert not child(dlg, QPushButton, "btnBatchPrint").isEnabled()
        assert dlg.documents() == []
    assert not any(k == "critical" for k, _ in dialogs["log"])


# ===================================================== BUG-9 semántica
def _slow(monkeypatch, started):  # noqa: ANN001, ANN202
    orig = MockTransport._write_chunk

    async def slow(self, chunk):  # noqa: ANN001, ANN202
        if chunk != b"\x1b!?":
            started.set()
            await asyncio.sleep(0.02)
        await orig(self, chunk)

    monkeypatch.setattr(MockTransport, "_write_chunk", slow)
    monkeypatch.setattr(MockTransport, "default_chunk_size", 64)


def test_error_after_cancel_click_is_reported_as_error(window, no_exec, svc, dialogs) -> None:  # noqa: ANN001
    """Pulsar Cancelar no debe ocultar un error real (tapa abierta)."""
    connect_mock(svc)
    svc._transport.status_reply = b"\x01"
    act(window, "actPrint").trigger()
    pd = [d for d in no_exec if d.objectName() == "printDialog"][-1]
    child(pd, QPushButton, "btnPrint").click()
    # el backend ya falló (tapa abierta) pero la UI aún no lo sabe; el usuario pulsa Cancelar
    wait_until(lambda: "Cover open" in svc.status().message, 10, qt=False)
    assert pd.printing
    child(pd, QPushButton, "btnPrintCancel").click()
    wait_until(lambda: not pd.printing, 10)
    assert not pd.finished_ok
    assert any(k == "critical" and "Cover open" in m for k, m in dialogs["log"])
    assert "cancel" not in child(pd, QLabel, "printStatus").text().lower()


def test_real_cancel_still_reported(window, no_exec, svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    started = threading.Event()
    _slow(monkeypatch, started)
    connect_mock(svc)
    act(window, "actPrint").trigger()
    pd = [d for d in no_exec if d.objectName() == "printDialog"][-1]
    child(pd, QPushButton, "btnPrint").click()
    wait_until(started.is_set, 5)
    child(pd, QPushButton, "btnPrintCancel").click()
    wait_until(lambda: not pd.printing, 10)
    assert not pd.finished_ok and pd.result() != 1
    assert "cancel" in child(pd, QLabel, "printStatus").text().lower()


def test_fake_backend_cancel_in_dialog(fake_window, no_exec) -> None:  # noqa: ANN001
    from app.backend.api import DeviceInfo
    w = fake_window
    w.bridge.backend._delay = 0.4
    w.bridge.backend.connect(DeviceInfo("mock", "mock://simulada", "Impresora simulada")).result(5)
    act(w, "actPrint").trigger()
    pd = [d for d in no_exec if d.objectName() == "printDialog"][-1]
    from PySide6.QtWidgets import QSpinBox
    # 40 copias x 0,2 s = 8 s: el trabajo no puede terminar antes de pulsar Cancelar
    # (con 1 copia duraba 0,2 s y en CI cargado terminaba antes -> éxito legítimo).
    child(pd, QSpinBox, "copiesSpin").setValue(40)
    child(pd, QPushButton, "btnPrint").click()
    wait_until(lambda: w.bridge.status().state.value == "printing", 5)
    assert pd.printing
    child(pd, QPushButton, "btnPrintCancel").click()
    wait_until(lambda: not pd.printing, 10)
    assert not pd.finished_ok
    assert "cancel" in child(pd, QLabel, "printStatus").text().lower()


# Regresión de BUG-13 (antes llamado BUG-12 por QA; corregido)
def test_panel_shows_zero_for_line_when_selected_after_rect(window) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QDoubleSpinBox
    from app.model.label import ShapeElement
    line = ShapeElement(shape="line", x_mm=2, y_mm=10, width_mm=40, height_mm=0)
    window.add_element(line)
    rect = window.add_shape()
    window.scene.select_ids([rect.id])
    window.scene.select_ids([line.id])
    assert child(window, QDoubleSpinBox, "geomH").value() == 0.0


# Regresión de BUG-13 (antes llamado BUG-12 por QA; corregido)
def test_editing_x_keeps_horizontal_line(window) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QDoubleSpinBox
    from app.model.label import ShapeElement
    line = ShapeElement(shape="line", x_mm=2, y_mm=10, width_mm=40, height_mm=0)
    window.add_element(line)
    rect = window.add_shape()
    window.scene.select_ids([rect.id])
    window.scene.select_ids([line.id])
    child(window, QDoubleSpinBox, "geomX").setValue(5.0)
    assert line.x_mm == 5.0 and line.height_mm == 0
