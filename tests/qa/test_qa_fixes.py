"""QA (2ª ronda): verificación de los arreglos y de lo nuevo, y búsqueda de regresiones."""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QComboBox, QDoubleSpinBox, QLabel, QPushButton

from app.backend.api import ConnState, PrintOptions
from app.backend.render import render_document, text_layout
from app.backend.service import PrinterError, PrinterService
from app.backend.transports.mock import MOCK_DEVICE, MockTransport
from app.model.label import LabelDocument, ShapeElement, TextElement

from .conftest import connect_mock, screenshot, wait_until


def act(w, name: str) -> QAction:  # noqa: ANN001
    return w.findChild(QAction, name)


def child(w, cls, name: str):  # noqa: ANN001, ANN201
    c = w.findChild(cls, name)
    assert c is not None, name
    return c


def bbox(img: Image.Image):  # noqa: ANN201
    return Image.eval(img.convert("L"), lambda v: 255 - v).getbbox()


# =============================================================== backend
@pytest.mark.parametrize("byte,frag", [(b"\x02", "paper jam"), (b"\x80", "printer error"),
                                       (b"\x08", "ribbon out"), (b"\x0a", "paper jam")])
def test_tspl_error_states_block_and_recover(svc, jobs_dir, byte, frag) -> None:  # noqa: ANN001
    connect_mock(svc)
    svc._transport.status_reply = byte
    with pytest.raises(PrinterError) as ei:
        svc.print_label(LabelDocument(), PrintOptions()).result(10)
    assert str(ei.value).startswith("Cannot print: ")
    assert frag in str(ei.value).lower()
    assert not list(jobs_dir.glob("*.bin"))
    assert svc.status().state == ConnState.CONNECTED
    svc._transport.status_reply = b"\x00"
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    assert len(list(jobs_dir.glob("*.bin"))) == 1


def test_recovery_message_impresora_lista(svc) -> None:  # noqa: ANN001
    connect_mock(svc)
    msgs: list[str] = []
    svc.on_status(lambda st: msgs.append(st.message))
    svc._loop.call_soon_threadsafe(svc._on_notify, b"\x02")
    wait_until(lambda: any("jam" in m.lower() for m in msgs), 3, qt=False)
    svc._loop.call_soon_threadsafe(svc._on_notify, b"\x00")
    wait_until(lambda: svc.status().message == "Printer ready", 3, qt=False)


def test_ready_and_busy_bits_do_not_block(svc, jobs_dir) -> None:  # noqa: ANN001
    connect_mock(svc)
    svc._transport.status_reply = b"\x00"
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    assert len(list(jobs_dir.glob("*.bin"))) == 1


def test_error_cleared_on_reconnect(svc, jobs_dir) -> None:  # noqa: ANN001
    connect_mock(svc)
    svc._loop.call_soon_threadsafe(svc._on_notify, b"\x80")
    wait_until(lambda: "rror" in svc.status().message, 3, qt=False)
    svc.disconnect().result(5)
    connect_mock(svc)               # la simulada responde 00
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    assert len(list(jobs_dir.glob("*.bin"))) == 1


def test_shrink_min_is_12px_at_203dpi() -> None:
    el = TextElement(text="Supercalifragilisticoespialidoso", width_mm=10, height_mm=8,
                     x_mm=0, y_mm=0)
    assert text_layout(el, 203).size_px == 12
    el2 = TextElement(text="uno dos tres cuatro cinco seis siete ocho nueve diez once doce",
                      width_mm=12, height_mm=4, x_mm=0, y_mm=0)
    assert text_layout(el2, 203).size_px >= 12


@pytest.mark.parametrize("w,exp", [(50, 400), (50.05, 408), (50.1, 408), (49.9, 400), (40, 320),
                                   (12, 96), (1, 8), (8 * 25.4 / 203 * 50, 400)])
def test_width_ceil_rounding(w, exp) -> None:  # noqa: ANN001
    from app.backend.render import doc_size_px
    assert doc_size_px(LabelDocument(width_mm=w))[0] == exp


@pytest.mark.parametrize("sym,data", [("ean13", "590123412345"), ("ean13", "5901234123457"),
                                      ("ean8", "9638507"), ("ean8", "96385074"),
                                      ("upca", "03600029145"), ("upca", "036000291452")])
def test_valid_or_computed_checksums_still_render(sym, data, caplog) -> None:  # noqa: ANN001
    from app.model.label import BarcodeElement
    with caplog.at_level("WARNING", logger="app.backend.render"):
        img = render_document(LabelDocument(elements=[BarcodeElement(data=data, symbology=sym)]))
    assert not caplog.records and bbox(img) is not None


def test_after_shutdown_all_futures_fail_fast(qa_config) -> None:  # noqa: ANN001
    s = PrinterService()
    s.shutdown()
    s.shutdown()
    t0 = time.monotonic()
    for f in (s.print_label(LabelDocument(), PrintOptions()), s.connect(MOCK_DEVICE),
              s.disconnect(), s.scan(("mock",), 0.1), s.print_batch([LabelDocument()], PrintOptions())):
        with pytest.raises(PrinterError, match="The service is stopped"):
            f.result(1)
    assert time.monotonic() - t0 < 1
    assert isinstance(s.status().state, ConnState)      # status() sigue respondiendo
    s.cancel()                                          # no lanza


def test_cancel_idle_is_noop(svc) -> None:  # noqa: ANN001
    connect_mock(svc)
    before = svc.status()
    svc.cancel()
    assert svc.status() == before


def test_cancel_immediately_after_submit_cancels(svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    """Cancelar justo tras encolar (antes de que empiece) también debe cancelar."""
    connect_mock(svc)
    gate = threading.Event()
    orig = MockTransport._write_chunk

    async def blocked(self, chunk):  # noqa: ANN001, ANN202
        while not gate.is_set():
            await asyncio.sleep(0.005)
        await orig(self, chunk)

    monkeypatch.setattr(MockTransport, "_write_chunk", blocked)
    f1 = svc.print_label(LabelDocument(name="a"), PrintOptions())
    svc.cancel()
    gate.set()
    assert f1.result(10) is None
    assert svc.status().message == "Printing cancelled"
    assert not list(jobs_dir.glob("*a.bin"))


def test_cancel_after_job_finished_does_not_affect_next(svc, jobs_dir) -> None:  # noqa: ANN001
    connect_mock(svc)
    svc.print_label(LabelDocument(name="uno"), PrintOptions()).result(10)
    time.sleep(0.05)
    svc.cancel()                                          # ya no hay trabajos: no-op
    svc.print_label(LabelDocument(name="dos"), PrintOptions()).result(10)
    assert len(list(jobs_dir.glob("*.bin"))) == 2


# =============================================================== CSV
BUG10 = ("BUG-10: si la cabecera contiene varios separadores candidatos (p.ej. 'producto;precio (€, IVA)' "
         "o tab + coma en un nombre de columna) el Sniffer elige ',' y parte las columnas mal "
         "(preexistente, no lo introdujo el arreglo de BUG-7)")
def test_sniff_delimiter_api() -> None:
    from app.ui.batch import SINGLE_COLUMN, sniff_delimiter
    assert SINGLE_COLUMN == ""
    assert sniff_delimiter("nombre\nPérez, Ana\n") == SINGLE_COLUMN
    assert sniff_delimiter("a;b\n1,5;2,5\n") == ";"
    assert sniff_delimiter("a,b\n1;2,3\n") == ","
    assert sniff_delimiter("a\tb\n1,5\t2\n") == "\t"
    assert sniff_delimiter("a|b\n1|2\n") == "|"
    assert sniff_delimiter("\n\na;b\n1;2\n") == ";"


@pytest.mark.parametrize("content,cols,first", [
    ('"Apellido, Nombre";Ciudad\n"Pérez, Ana";Bogotá\n', ["Apellido, Nombre", "Ciudad"],
     {"Apellido, Nombre": "Pérez, Ana", "Ciudad": "Bogotá"}),
    ('"Apellido, Nombre"\n"Pérez, Ana"\n', ["Apellido, Nombre"], {"Apellido, Nombre": "Pérez, Ana"}),
    pytest.param("nombre\tprecio, iva\nAna\t1,5\n", ["nombre", "precio, iva"],
                 {"nombre": "Ana", "precio, iva": "1,5"}, marks=()),
    pytest.param("producto;precio (€, IVA)\nCafé;1,50\n", ["producto", "precio (€, IVA)"],
                 {"producto": "Café", "precio (€, IVA)": "1,50"}, marks=()),
    ("nombre,apellido\nAna,de la Cruz\n", ["nombre", "apellido"], {"nombre": "Ana", "apellido": "de la Cruz"}),
], ids=["quoted-header-semicolon", "quoted-single", "tab-with-comma-header", "semicolon-comma-header",
        "comma"])
def test_read_csv_header_based_detection(tmp_path, content, cols, first) -> None:  # noqa: ANN001
    from app.ui.batch import read_csv
    p = tmp_path / "c.csv"
    p.write_text(content, "utf-8", newline="")
    c, rows = read_csv(p)
    assert c == cols and rows[0] == first


def test_read_csv_forced_delimiter(tmp_path) -> None:  # noqa: ANN001
    from app.ui.batch import SINGLE_COLUMN, read_csv
    p = tmp_path / "c.csv"
    p.write_text("a,b\n1,2\n", "utf-8", newline="")
    assert read_csv(p, ";") == (["a,b"], [{"a,b": "1,2"}])
    assert read_csv(p, SINGLE_COLUMN) == (["a,b"], [{"a,b": "1,2"}])
    assert read_csv(p, ",") == (["a", "b"], [{"a": "1", "b": "2"}])


def _batch_window(window):  # noqa: ANN001, ANN202
    t = window.add_text()
    window._props_edited(t.id, {"text": "{{nombre}}"}, "")


def test_batch_delimiter_combo(window, no_exec, dialogs, tmp_path) -> None:  # noqa: ANN001
    _batch_window(window)
    p = tmp_path / "una.csv"
    p.write_text("nombre\nPérez, Ana\nGómez, Luis\n", "utf-8", newline="")
    act(window, "actBatch").trigger()
    dlg = [d for d in no_exec if d.objectName() == "batchDialog"][-1]
    combo = child(dlg, QComboBox, "csvDelimiter")
    datas = [combo.itemData(i) for i in range(combo.count())]
    assert datas[0] is None and "" in datas and ";" in datas and "," in datas and "\t" in datas
    dialogs["open"] = str(p)
    child(dlg, QPushButton, "btnChooseCsv").click()
    assert "single column" in child(dlg, QLabel, "csvDelimiterDetected").text().lower()
    assert [d.elements[0].text for d in dlg.documents()] == ["Pérez, Ana", "Gómez, Luis"]
    i = combo.findData(",")                       # forzar coma: el usuario manda
    combo.setCurrentIndex(i)
    combo.activated.emit(i)
    assert dlg.columns == ["nombre", ""] or dlg.columns[0] == "nombre"
    assert [d.elements[0].text for d in dlg.documents()] == ["Pérez", "Gómez"]
    combo.setCurrentIndex(0)
    combo.activated.emit(0)
    assert [d.elements[0].text for d in dlg.documents()] == ["Pérez, Ana", "Gómez, Luis"]
    screenshot(dlg, "fix_batch_delimiter.png")


# =============================================================== UI
def test_font_combo_undo_steps(window, qapp) -> None:  # noqa: ANN001
    t = window.add_text()
    combo = child(window, QComboBox, "textFont")
    start_idx = window.undo.index()
    le = combo.lineEdit()
    le.setFocus()
    le.selectAll()
    QTest.keyClicks(le, "Courier New")
    assert window.undo.index() == start_idx            # 0 pasos al teclear
    assert t.font_family == "Arial"
    QTest.keyClick(le, Qt.Key.Key_Return)
    assert t.font_family == "Courier New"
    assert window.undo.index() == start_idx + 1        # 1 al confirmar
    act(window, "actUndo").trigger()
    assert t.font_family == "Arial"
    assert combo.currentText() == "Arial"


def test_font_combo_commit_on_focus_out(window, qapp) -> None:  # noqa: ANN001
    t = window.add_text()
    le = child(window, QComboBox, "textFont").lineEdit()
    le.setFocus()
    le.selectAll()
    QTest.keyClicks(le, "Helvetica")
    window.view.setFocus()
    qapp.processEvents()
    assert t.font_family == "Helvetica"


def test_font_combo_pick_from_list(window) -> None:  # noqa: ANN001
    t = window.add_text()
    combo = child(window, QComboBox, "textFont")
    i = next(j for j in range(combo.count()) if combo.itemText(j) != "Arial")
    combo.setCurrentIndex(i)
    combo.activated.emit(i)
    assert t.font_family == combo.itemText(i)


def _to_line(window):  # noqa: ANN001, ANN202
    s = window.add_shape()
    st = child(window, QComboBox, "shapeType")
    i = st.findData("line")
    st.setCurrentIndex(i)
    st.activated.emit(i)
    return s


def test_line_horizontal_and_vertical_from_spins(window) -> None:  # noqa: ANN001
    s = _to_line(window)
    gh, gw = child(window, QDoubleSpinBox, "geomH"), child(window, QDoubleSpinBox, "geomW")
    gh.setValue(0.0)
    assert s.height_mm == 0
    x0, y0, x1, y1 = bbox(render_document(window.model.doc))
    st = round(s.stroke_mm * 203 / 25.4)
    assert y1 - y0 == st
    gh.setValue(10.0)
    gw.setValue(0.0)
    assert s.width_mm == 0
    x0, y0, x1, y1 = bbox(render_document(window.model.doc))
    assert x1 - x0 == st and y1 - y0 == round(10 * 203 / 25.4)


def test_line_cannot_have_both_zero(window) -> None:  # noqa: ANN001
    s = _to_line(window)
    child(window, QDoubleSpinBox, "geomH").setValue(0.0)
    child(window, QDoubleSpinBox, "geomW").setValue(0.0)
    assert not (s.width_mm == 0 and s.height_mm == 0)


def test_line_shift_resize_forces_hv(window) -> None:  # noqa: ANN001
    from PySide6.QtCore import QPointF
    from app.ui.canvas_items import Handle
    s = _to_line(window)
    window._props_edited(s.id, {"x_mm": 5.0, "y_mm": 5.0, "width_mm": 20.0, "height_mm": 6.0}, "")
    item = window.scene.items_by_id[s.id]
    item.begin_resize(Handle.BR, QPointF(25, 11))
    item.resize_to(QPointF(30, 12), True)          # Mayús: más ancho que alto -> horizontal
    item.end_resize()
    assert s.height_mm == 0 and s.width_mm == pytest.approx(25)
    item.begin_resize(Handle.BR, QPointF(30, 5))
    item.resize_to(QPointF(6, 30), True)           # más alto que ancho -> vertical
    item.end_resize()
    assert s.width_mm == 0 and s.height_mm > 0
    act(window, "actUndo").trigger()
    assert s.height_mm == 0


# Regresión de BUG-11 (corregido y verificado por QA)
def test_zero_width_line_changed_to_rect_is_usable(window) -> None:  # noqa: ANN001
    s = _to_line(window)
    child(window, QDoubleSpinBox, "geomH").setValue(0.0)
    assert s.height_mm == 0
    before = window.undo.index()
    st = child(window, QComboBox, "shapeType")
    for shape in ("rect", "ellipse"):
        i = st.findData(shape)
        st.setCurrentIndex(i)
        st.activated.emit(i)
        assert s.shape == shape and s.height_mm == 5.0
        assert child(window, QDoubleSpinBox, "geomH").value() == 5.0
        assert child(window, QDoubleSpinBox, "geomH").minimum() == 0.5
        act(window, "actUndo").trigger()                      # un solo paso
        assert s.shape == "line" and s.height_mm == 0
        assert window.undo.index() == before
        # (el valor mostrado tras deshacer lo cubre BUG-12 en test_qa_round3.py)


def test_line_to_rect_keeps_valid_dimensions(window) -> None:  # noqa: ANN001
    s = _to_line(window)
    w0, h0 = s.width_mm, s.height_mm
    st = child(window, QComboBox, "shapeType")
    i = st.findData("rect")
    st.setCurrentIndex(i)
    st.activated.emit(i)
    assert (s.width_mm, s.height_mm) == (w0, h0)          # >= 0,5 mm: no se toca


def test_fake_backend_cancel_returns_none() -> None:
    from app.backend.api import DeviceInfo
    from app.ui.fake_backend import FakeBackend
    fb = FakeBackend(delay_s=0.4)
    fb.connect(DeviceInfo("mock", "mock://simulada", "Impresora simulada")).result(5)
    f = fb.print_label(LabelDocument(), PrintOptions(copies=5))
    time.sleep(0.1)
    fb.cancel()
    assert f.result(5) is None
    assert "cancel" in fb.status().message.lower()


def _slow(monkeypatch, started):  # noqa: ANN001, ANN202
    orig = MockTransport._write_chunk

    async def slow(self, chunk):  # noqa: ANN001, ANN202
        if chunk != b"\x1b!?":
            started.set()
            await asyncio.sleep(0.02)
        await orig(self, chunk)

    monkeypatch.setattr(MockTransport, "_write_chunk", slow)
    monkeypatch.setattr(MockTransport, "default_chunk_size", 64)


def test_batch_cancel_not_accepted(window, no_exec, svc, dialogs, tmp_path, monkeypatch) -> None:  # noqa: ANN001
    started = threading.Event()
    _slow(monkeypatch, started)
    _batch_window(window)
    p = tmp_path / "d.csv"
    p.write_text("nombre\nA\nB\nC\n", "utf-8", newline="")
    connect_mock(svc)
    act(window, "actBatch").trigger()
    bd = [d for d in no_exec if d.objectName() == "batchDialog"][-1]
    bd.load_csv(str(p))
    child(bd, QPushButton, "btnBatchPrint").click()
    pd = [d for d in no_exec if d.objectName() == "printDialog"][-1]
    child(pd, QPushButton, "btnPrint").click()
    wait_until(started.is_set, 5)
    child(pd, QPushButton, "btnPrintCancel").click()
    wait_until(lambda: not pd.printing, 10)
    assert not pd.finished_ok and pd.result() != 1
    assert "cancel" in child(pd, QLabel, "printStatus").text().lower()
    assert bd.result() != 1 and bd.isVisible()


def test_print_after_cancel_reports_success(window, no_exec, svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    """Tras cancelar, una nueva impresión desde el mismo diálogo debe salir bien."""
    started = threading.Event()
    _slow(monkeypatch, started)
    connect_mock(svc)
    act(window, "actPrint").trigger()
    pd = [d for d in no_exec if d.objectName() == "printDialog"][-1]
    child(pd, QPushButton, "btnPrint").click()
    wait_until(started.is_set, 5)
    child(pd, QPushButton, "btnPrintCancel").click()
    wait_until(lambda: not pd.printing, 10)
    monkeypatch.setattr(MockTransport, "default_chunk_size", 100000)
    child(pd, QPushButton, "btnPrint").click()
    wait_until(lambda: pd.finished_ok, 20)
    assert len(list(jobs_dir.glob("*.bin"))) >= 1


# Regresión de BUG-9 (corregido y verificado por QA)
def test_late_cancel_does_not_claim_cancelled(window, no_exec, svc, jobs_dir, qapp) -> None:  # noqa: ANN001
    connect_mock(svc)
    act(window, "actPrint").trigger()
    pd = [d for d in no_exec if d.objectName() == "printDialog"][-1]
    child(pd, QPushButton, "btnPrint").click()
    # esperar SIN procesar eventos Qt a que el backend termine de verdad
    wait_until(lambda: svc.status().message.startswith("Print job sent"), 10, qt=False)
    assert pd.printing                                  # la UI aún no lo sabe
    child(pd, QPushButton, "btnPrintCancel").click()    # el usuario pulsa Cancelar "tarde"
    wait_until(lambda: not pd.printing, 10)
    assert len(list(jobs_dir.glob("*.bin"))) == 1       # se imprimió
    assert pd.finished_ok
    assert "cancel" not in child(pd, QLabel, "printStatus").text().lower()
