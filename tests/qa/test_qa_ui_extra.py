"""QA: más flujos de UI (edición en línea, ratón, portapapeles, lote CSV, arranque)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QLabel, QLineEdit, QListWidget,
                               QPlainTextEdit, QPushButton, QSpinBox, QTableWidget)

from app.backend.render import render_document
from app.model.label import LabelDocument, QRElement, ShapeElement, TextElement

from .conftest import connect_mock, wait_until

ROOT = Path(__file__).resolve().parents[2]


def act(w, name: str) -> QAction:  # noqa: ANN001
    return w.findChild(QAction, name)


def child(w, cls, name: str):  # noqa: ANN001, ANN201
    c = w.findChild(cls, name)
    assert c is not None, name
    return c


# ------------------------------------------------------- edición en línea
def test_inline_edit_commit_and_undo(window) -> None:  # noqa: ANN001
    t = window.add_text()
    window.view.start_text_edit(t.id)
    ed = window.view._editor
    assert ed is not None
    ed.setPlainText("Editado en línea")
    QTest.keyClick(ed, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert t.text == "Editado en línea"
    act(window, "actUndo").trigger()
    assert t.text == "Text"


def test_inline_edit_escape_cancels(window) -> None:  # noqa: ANN001
    t = window.add_text()
    window.view.start_text_edit(t.id)
    ed = window.view._editor
    ed.setPlainText("no")
    QTest.keyClick(ed, Qt.Key.Key_Escape)
    assert t.text == "Text"


def test_backspace_in_inline_editor_does_not_delete_element(window) -> None:  # noqa: ANN001
    t = window.add_text()
    window.view.start_text_edit(t.id)
    ed = window.view._editor
    ed.setPlainText("abc")
    c = ed.textCursor()
    c.movePosition(c.MoveOperation.End)
    ed.setTextCursor(c)
    QTest.keyClick(ed, Qt.Key.Key_Backspace)
    QTest.keyClick(ed, Qt.Key.Key_Delete)
    assert window.model.element(t.id) is not None
    assert ed.toPlainText() == "ab"


def test_delete_key_in_canvas_deletes(window) -> None:  # noqa: ANN001
    window.add_qr()
    window.view.setFocus()
    QTest.keyClick(window.view, Qt.Key.Key_Delete)
    assert window.model.doc.elements == []


def test_typing_in_properties_text_box_does_not_delete(window) -> None:  # noqa: ANN001
    t = window.add_text()
    box = child(window, QPlainTextEdit, "textContent")
    box.setFocus()
    c = box.textCursor()
    c.movePosition(c.MoveOperation.End)
    box.setTextCursor(c)
    QTest.keyClick(box, Qt.Key.Key_Backspace)
    assert window.model.element(t.id) is not None and t.text == "Tex"


def test_typing_text_is_one_undo_step(window) -> None:  # noqa: ANN001
    t = window.add_text()
    box = child(window, QPlainTextEdit, "textContent")
    box.setFocus()
    box.selectAll()
    QTest.keyClicks(box, "Hola mundo")
    assert t.text == "Hola mundo"
    act(window, "actUndo").trigger()
    assert t.text == "Text"


# ---------------------------------------------------------------- ratón
def test_mouse_drag_moves_and_undo(window, qapp) -> None:  # noqa: ANN001
    window.a_snap.setChecked(False)
    window.scene.snap_enabled = False
    s = window.add_shape()
    window._props_edited(s.id, {"filled": True, "x_mm": 5.0, "y_mm": 5.0,
                                "width_mm": 10.0, "height_mm": 10.0}, "")
    window.scene.select_ids([])
    qapp.processEvents()
    v = window.view
    start = v.mapFromScene(10, 10)
    end = v.mapFromScene(20, 15)
    QTest.mousePress(v.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    for i in range(1, 6):
        p = start + (end - start) * i / 5
        QTest.mouseMove(v.viewport(), QPoint(int(p.x()), int(p.y())))
    QTest.mouseRelease(v.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
    qapp.processEvents()
    assert s.x_mm == pytest.approx(15, abs=0.5) and s.y_mm == pytest.approx(10, abs=0.5)
    act(window, "actUndo").trigger()
    assert (s.x_mm, s.y_mm) == (5.0, 5.0)


# ------------------------------------------------------------ portapapeles
def test_copy_paste_creates_offset_clone(window) -> None:  # noqa: ANN001
    q = window.add_qr()
    act(window, "actCopy").trigger()
    act(window, "actPaste").trigger()
    els = window.model.doc.elements
    assert len(els) == 2 and els[1].data == q.data and els[1].id != q.id
    assert els[1].x_mm == pytest.approx(q.x_mm + 2)


# ------------------------------------------------------------------ líneas
# Regresión de BUG-6 (corregido y verificado por QA)
def test_ui_can_make_horizontal_line(window) -> None:  # noqa: ANN001
    s = window.add_shape()
    st = child(window, QComboBox, "shapeType")
    i = st.findData("line")
    st.setCurrentIndex(i)
    st.activated.emit(i)
    assert s.shape == "line"
    child(window, QDoubleSpinBox, "geomH").setValue(0.0)
    img = render_document(window.model.doc)
    bb = Image_bbox(img)
    stroke = round(s.stroke_mm * 203 / 25.4)
    assert bb[3] - bb[1] <= stroke


def Image_bbox(img):  # noqa: ANN001, ANN201, N802
    from PIL import Image
    return Image.eval(img.convert("L"), lambda v: 255 - v).getbbox()


# ------------------------------------------------------------- lote CSV
def _batch_doc(window) -> None:  # noqa: ANN001
    t = window.add_text()
    window._props_edited(t.id, {"text": "{{nombre}} {{sin_columna}}"}, "")
    q = window.add_qr()
    window._props_edited(q.id, {"data": "{{codigo}}"}, "")


def _open_batch(window, no_exec):  # noqa: ANN001, ANN201
    act(window, "actBatch").trigger()
    return [d for d in no_exec if d.objectName() == "batchDialog"][-1]


@pytest.mark.parametrize("content,enc", [
    ("nombre;codigo\nAna;A1\nJosé;B2\nÑu;C3\n", "utf-8"),
    ("nombre,codigo\nAna,A1\nJosé,B2\nÑu,C3\n", "utf-8"),
    ("nombre\tcodigo\nAna\tA1\nJosé\tB2\nÑu\tC3\n", "utf-8"),
    ("﻿nombre;codigo\nAna;A1\nJosé;B2\nÑu;C3\n", "utf-8"),
    ("nombre;codigo\nAna;A1\nJosé;B2\nÑu;C3\n", "latin-1"),
], ids=["semicolon", "comma", "tab", "utf8-bom", "latin1"])
def test_batch_csv_print(window, no_exec, svc, dialogs, jobs_dir, tmp_path, content, enc) -> None:  # noqa: ANN001
    _batch_doc(window)
    csvp = tmp_path / "datos.csv"
    csvp.write_bytes(content.encode(enc))
    dlg = _open_batch(window, no_exec)
    dialogs["open"] = str(csvp)
    child(dlg, QPushButton, "btnChooseCsv").click()
    assert child(dlg, QLineEdit, "csvPath").text() == str(csvp)
    table = child(dlg, QTableWidget, "mappingTable")
    assert table.rowCount() == 3
    m = dlg.mapping()
    assert m == {"nombre": "nombre", "sin_columna": None, "codigo": "codigo"}
    docs = dlg.documents()
    assert [d.elements[0].text for d in docs] == ["Ana {{sin_columna}}", "José {{sin_columna}}",
                                                  "Ñu {{sin_columna}}"]
    assert [d.elements[1].data for d in docs] == ["A1", "B2", "C3"]
    assert child(dlg, QListWidget, "batchPreview").count() == 3
    connect_mock(svc)
    child(dlg, QPushButton, "btnBatchPrint").click()
    pd = [d for d in no_exec if d.objectName() == "printDialog"][-1]
    child(pd, QSpinBox, "copiesSpin").setValue(1)
    child(pd, QPushButton, "btnPrint").click()
    wait_until(lambda: pd.finished_ok, 15)
    bins = sorted(jobs_dir.glob("*.bin"))
    pngs = sorted(jobs_dir.glob("*.png"))
    assert len(bins) == 3 and len(pngs) == 3
    from PIL import Image
    rendered = {svc.render(d).tobytes() for d in docs}
    assert {Image.open(p).convert("1").tobytes() for p in pngs} == rendered


def test_batch_mapping_change(window, no_exec, dialogs, tmp_path) -> None:  # noqa: ANN001
    _batch_doc(window)
    csvp = tmp_path / "d.csv"
    csvp.write_text("NOMBRE;otra;codigo\nAna;X;1\n", "utf-8", newline="")
    dlg = _open_batch(window, no_exec)
    dlg.load_csv(str(csvp))
    assert dlg.mapping()["nombre"] == "NOMBRE"             # sin distinguir mayúsculas
    combo = dlg.findChild(QComboBox, "mapCombo_sin_columna")
    combo.setCurrentIndex(combo.findData("otra"))
    assert dlg.documents()[0].elements[0].text == "Ana X"


def test_batch_without_placeholders_info(window, no_exec) -> None:  # noqa: ANN001
    window.add_text()
    dlg = _open_batch(window, no_exec)
    assert "no variable fields" in child(dlg, QLabel, "batchInfo").text()
    assert not child(dlg, QPushButton, "btnBatchPrint").isEnabled()


# Regresión de BUG-7 (corregido y verificado por QA)
def test_single_column_csv_with_commas(tmp_path) -> None:  # noqa: ANN001
    from app.ui.batch import read_csv
    p = tmp_path / "una.csv"
    p.write_text("nombre\nPérez, Ana\nGómez, Luis\n", "utf-8", newline="")
    cols, rows = read_csv(p)
    assert cols == ["nombre"]
    assert [r["nombre"] for r in rows] == ["Pérez, Ana", "Gómez, Luis"]


def test_csv_quoted_and_decimal_commas(tmp_path) -> None:  # noqa: ANN001
    from app.ui.batch import read_csv
    p = tmp_path / "q.csv"
    p.write_text('producto;precio;nota\nCafé;1,50;"bueno; barato"\nTé;2,00;x\n', "utf-8", newline="")
    cols, rows = read_csv(p)
    assert cols == ["producto", "precio", "nota"]
    assert rows[0] == {"producto": "Café", "precio": "1,50", "nota": "bueno; barato"}


def test_csv_blank_rows_skipped_and_header_only(tmp_path) -> None:  # noqa: ANN001
    from app.ui.batch import read_csv
    p = tmp_path / "b.csv"
    p.write_text("a;b\n1;2\n;\n\n3;4\n", "utf-8", newline="")
    assert read_csv(p)[1] == [{"a": "1", "b": "2"}, {"a": "3", "b": "4"}]
    p.write_text("a;b\n", "utf-8", newline="")
    assert read_csv(p) == (["a", "b"], [])


def test_fill_document_unassigned_literal_and_spaces() -> None:
    from app.ui.batch import fill_document, placeholders
    doc = LabelDocument(elements=[TextElement(text="{{ a }}-{{b}}-{{a}}"), QRElement(data="{{b}}")])
    assert placeholders(doc) == ["a", "b"]
    out = fill_document(doc, {"A": "1"}, {"a": "A", "b": None})
    assert out.elements[0].text == "1-{{b}}-1" and out.elements[1].data == "{{b}}"
    assert doc.elements[0].text == "{{ a }}-{{b}}-{{a}}"          # original intacto


# ------------------------------------------------------- auto-reconexión
def test_auto_reconnect_to_simulated(window, settings, svc) -> None:  # noqa: ANN001
    from app.backend.transports.mock import MOCK_DEVICE
    from app.ui.connect_dialog import save_last_device
    save_last_device(settings, MOCK_DEVICE)
    settings.setValue("printer/auto_reconnect", True)
    window.auto_reconnect()
    from app.backend.api import ConnState
    wait_until(lambda: svc.status().state == ConnState.CONNECTED)


# ------------------------------------------------------------ FakeBackend
def test_fake_backend_window_basic_print(fake_window, no_exec) -> None:  # noqa: ANN001
    w = fake_window
    w.add_text()
    from app.backend.api import DeviceInfo
    w.bridge.backend.connect(DeviceInfo("mock", "mock://simulada", "Impresora simulada")).result(5)
    act(w, "actPrint").trigger()
    pd = [d for d in no_exec if d.objectName() == "printDialog"][-1]
    child(pd, QSpinBox, "copiesSpin").setValue(2)
    child(pd, QPushButton, "btnPrint").click()
    wait_until(lambda: pd.finished_ok, 10)
    assert len(w.bridge.backend.printed) == 2


# ------------------------------------------------------------------ arranque
def test_app_main_starts_offscreen_and_opens_file(tmp_path: Path, qa_config: Path) -> None:
    doc = tmp_path / "arranque.plabel"
    LabelDocument(name="arranque", elements=[QRElement(data="hola")]).save(doc)
    runner = Path(__file__).with_name("_run_main.py")
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PRINTLABEL_CONFIG": str(qa_config),
           "QA_SETTINGS_DIR": str(tmp_path / "qs"), "QA_OUT": str(tmp_path / "out.json"),
           "PYTHONPATH": str(ROOT)}
    r = subprocess.run([sys.executable, str(runner), str(doc)], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    out = json.loads((tmp_path / "out.json").read_text("utf-8"))
    assert "arranque.plabel" in out["title"] and out["title"].startswith("TitulusPrint")
    assert out["elements"] == 1 and out["simulated"] is False


# Regresión de BUG-8 (corregido): barra dividida, Conectar e Imprimir siempre visibles.
@pytest.mark.parametrize("width", [900, 1200])
def test_print_and_connect_visible(window, qapp, width) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QToolBar, QToolButton, QWidget
    window.resize(width, 760)
    qapp.processEvents()
    assert window.width() == width
    for n in ("btnPrint", "btnConnectToolbar"):
        btn = window.findChild(QToolButton, n)
        assert btn is not None and btn.isVisible(), n
        r = btn.rect().translated(btn.mapTo(window, btn.rect().topLeft()))
        assert r.left() >= 0 and r.right() <= window.width(), (n, r, width)
    right = window.findChild(QToolBar, "printerToolbar")
    assert window.findChild(QToolBar, "editToolbar") is not None
    assert window.findChild(QWidget, "toolbarContainer") is not None
    assert right.widgetForAction(window.a_print).objectName() == "btnPrint"
    screenshot_local(window, f"fix_toolbar_{width}.png")


def test_edit_toolbar_compacts_to_icons_when_narrow(window, qapp) -> None:  # noqa: ANN001
    """Umbrales relativos al sizeHint REAL de las barras (fuentes/DPI distintos en cada SO)."""
    from PySide6.QtWidgets import QToolBar
    edit, right = window.toolbar, window.findChild(QToolBar, "printerToolbar")
    need = window._toolbar_text_width + right.sizeHint().width() + 24   # ancho con textos
    narrow, wide = max(600, int(need * 0.6)), int(need * 1.3) + 100
    window.resize(narrow, 760)
    qapp.processEvents()
    if window.width() >= need:
        pytest.skip(f"la plataforma no dejó estrechar la ventana ({window.width()} >= {need})")
    wait_until(lambda: edit.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonIconOnly, 3)
    window.resize(wide, 760)
    qapp.processEvents()
    if window.width() < need:
        pytest.skip(f"la plataforma no dejó ensanchar la ventana ({window.width()} < {need})")
    wait_until(lambda: edit.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonTextUnderIcon, 3)


def screenshot_local(widget, name: str) -> None:  # noqa: ANN001
    from .conftest import screenshot
    screenshot(widget, name)
