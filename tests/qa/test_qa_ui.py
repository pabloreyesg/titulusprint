"""QA: interfaz (app/ui) con el backend REAL + impresora simulada (offscreen)."""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QAbstractButton, QCheckBox, QComboBox, QDoubleSpinBox, QLabel,
                               QListWidget, QPlainTextEdit, QProgressBar, QPushButton, QSlider,
                               QSpinBox, QTabBar, QTreeWidget, QWidget)

from app.backend.api import ConnState
from app.backend.transports.mock import MockTransport
from app.model.label import (BarcodeElement, ImageElement, LabelDocument, QRElement,
                             ShapeElement, TextElement)

from .conftest import connect_mock, screenshot, wait_until


def act(w, name: str) -> QAction:  # noqa: ANN001
    a = w.findChild(QAction, name)
    assert a is not None, name
    return a


def child(w, cls, name: str):  # noqa: ANN001, ANN201
    c = w.findChild(cls, name)
    assert c is not None, name
    return c


def layers(w) -> QListWidget:  # noqa: ANN001
    return child(w, QListWidget, "layersList")


def qimage_to_bytes_1bit(q: QImage) -> bytes:
    q = q.convertToFormat(QImage.Format.Format_Grayscale8)
    w, h = q.width(), q.height()
    raw = bytes(q.constBits())[: q.bytesPerLine() * h]
    img = Image.frombuffer("L", (w, h), raw, "raw", "L", q.bytesPerLine(), 1)
    return img.point(lambda v: 255 if v >= 128 else 0).convert("1").tobytes()


# ------------------------------------------------------------------ estructura
def test_object_names_present(window) -> None:  # noqa: ANN001
    assert window.objectName() == "mainWindow"
    for cls, n in [(QWidget, "canvasView"), (QComboBox, "presetCombo"),
                   (QDoubleSpinBox, "labelWidthSpin"), (QDoubleSpinBox, "labelHeightSpin"),
                   (QDoubleSpinBox, "labelGapSpin"), (QComboBox, "orientationCombo"),
                   (QListWidget, "layersList"), (QPushButton, "btnLayerUp"),
                   (QPushButton, "btnLayerDown"), (QPushButton, "btnLayerDuplicate"),
                   (QPushButton, "btnLayerDelete"), (QWidget, "propertiesPanel"),
                   (QDoubleSpinBox, "geomX"), (QDoubleSpinBox, "geomY"),
                   (QDoubleSpinBox, "geomW"), (QDoubleSpinBox, "geomH"),
                   (QPlainTextEdit, "textContent"), (QComboBox, "textFont"),
                   (QDoubleSpinBox, "textSize"), (QAbstractButton, "textBold"),
                   (QCheckBox, "textFit"), (QAbstractButton, "textValign_top"),
                   (QAbstractButton, "textValign_middle"), (QAbstractButton, "textValign_bottom"),
                   (QLabel, "textOverflowWarning")]:
        child(window, cls, n)
    assert window.scene.objectName() == "canvasScene"
    for n in ["actNew", "actOpen", "actSave", "actSaveAs", "actUndo", "actRedo", "actAddText",
              "actAddImage", "actAddQR", "actAddBarcode", "actAddShape", "actPreview",
              "actConnect", "actPrint", "actBatch"]:
        act(window, n)


def test_new_document_defaults_50x30(window) -> None:  # noqa: ANN001
    d = window.model.doc
    assert (d.width_mm, d.height_mm, d.gap_mm) == (50, 30, 3)
    pc = child(window, QComboBox, "presetCombo")
    p = pc.currentData()
    assert (p.width_mm, p.height_mm) == (50, 30) and "PT-260" in p.name
    assert not window.isWindowModified()


def test_fonts_come_from_backend(window, svc) -> None:  # noqa: ANN001
    combo = child(window, QComboBox, "textFont")
    names = [combo.itemText(i) for i in range(combo.count())]
    assert names == svc.list_fonts()


# ------------------------------------------------------------------ elementos
@pytest.fixture
def png(tmp_path: Path) -> str:
    p = tmp_path / "logo.png"
    Image.new("L", (60, 30), 0).save(p)
    return str(p)


@pytest.mark.parametrize("action,cls", [
    ("actAddText", TextElement), ("actAddQR", QRElement), ("actAddBarcode", BarcodeElement),
    ("actAddShape", ShapeElement), ("actAddImage", ImageElement),
])
def test_add_each_element_and_undo(window, dialogs, png, action, cls) -> None:  # noqa: ANN001
    dialogs["open"] = png
    act(window, action).trigger()
    els = window.model.doc.elements
    assert len(els) == 1 and isinstance(els[0], cls)
    assert layers(window).count() == 1
    assert window.selected_ids() == [els[0].id]
    assert window.isWindowModified()
    # dentro de la etiqueta
    e = els[0]
    w = getattr(e, "width_mm", getattr(e, "size_mm", 0))
    assert 0 <= e.x_mm and e.x_mm + w <= window.model.doc.width_mm + 1e-6
    act(window, "actUndo").trigger()
    assert window.model.doc.elements == [] and layers(window).count() == 0
    assert not window.isWindowModified()
    act(window, "actRedo").trigger()
    assert len(window.model.doc.elements) == 1


def test_add_image_unreadable_warns(window, dialogs, tmp_path: Path) -> None:  # noqa: ANN001
    bad = tmp_path / "x.png"
    bad.write_text("no es una imagen", encoding="utf-8", newline="")
    dialogs["open"] = str(bad)
    act(window, "actAddImage").trigger()
    assert window.model.doc.elements == []
    assert any(k == "warning" for k, _ in dialogs["log"])


def test_added_elements_render_in_backend(window, svc, dialogs, png) -> None:  # noqa: ANN001
    dialogs["open"] = png
    for a in ("actAddText", "actAddQR", "actAddBarcode", "actAddShape", "actAddImage"):
        act(window, a).trigger()
    img = svc.render(window.model.doc)
    assert img.size == (400, 240)
    # ningún elemento por defecto acaba como recuadro de error (X) -> comprobamos que
    # el render coincide con render de cada elemento sin errores en log
    import logging
    rec: list = []
    h = logging.Handler()
    h.emit = rec.append  # type: ignore[method-assign]
    logging.getLogger("app.backend.render").addHandler(h)
    try:
        svc.render(window.model.doc)
    finally:
        logging.getLogger("app.backend.render").removeHandler(h)
    assert rec == []


def test_arrow_nudge_and_single_undo(window, qapp) -> None:  # noqa: ANN001
    el = window.add_text()
    x0, y0 = el.x_mm, el.y_mm
    view = window.view
    view.setFocus()
    for _ in range(3):
        QTest.keyClick(view, Qt.Key.Key_Right)
    QTest.keyClick(view, Qt.Key.Key_Down)
    assert (el.x_mm, el.y_mm) == (x0 + 3, y0 + 1)
    QTest.keyClick(view, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    assert el.x_mm == x0 + 8
    assert child(window, QDoubleSpinBox, "geomX").value() == pytest.approx(x0 + 8)
    act(window, "actUndo").trigger()                 # un solo paso deshace todo el movimiento
    assert (el.x_mm, el.y_mm) == (x0, y0)
    assert window.scene.items_by_id[el.id].pos().x() == pytest.approx(x0)


def test_geometry_spin_edits_model_and_undo(window) -> None:  # noqa: ANN001
    el = window.add_qr()
    gx = child(window, QDoubleSpinBox, "geomX")
    gx.setValue(5.0)
    assert el.x_mm == 5.0
    act(window, "actUndo").trigger()
    assert el.x_mm != 5.0


def test_delete_duplicate_and_layer_order(window) -> None:  # noqa: ANN001
    a = window.add_text()
    b = window.add_qr()
    window.scene.select_ids([a.id])
    child(window, QPushButton, "btnLayerUp").click()
    assert window.model.ids() == [b.id, a.id]
    act(window, "actUndo").trigger()
    assert window.model.ids() == [a.id, b.id]
    window.scene.select_ids([a.id])
    child(window, QPushButton, "btnLayerDuplicate").click()
    assert len(window.model.doc.elements) == 3
    dup = window.model.doc.elements[-1]
    assert dup.id != a.id and dup.text == a.text and dup.x_mm == a.x_mm + 1
    child(window, QPushButton, "btnLayerDelete").click()
    assert len(window.model.doc.elements) == 2
    act(window, "actUndo").trigger()
    assert len(window.model.doc.elements) == 3
    # layersList: arriba = delante
    lst = layers(window)
    assert lst.item(0).data(Qt.ItemDataRole.UserRole) == window.model.ids()[-1]


# ----------------------------------------------------------- tamaño / preset
def test_preset_change_and_undo(window) -> None:  # noqa: ANN001
    combo = child(window, QComboBox, "presetCombo")
    idx = next(i for i in range(combo.count()) if combo.itemText(i).strip().startswith("40 × 20"))
    combo.setCurrentIndex(idx)
    combo.activated.emit(idx)
    d = window.model.doc
    assert (d.width_mm, d.height_mm) == (40, 20)
    assert child(window, QDoubleSpinBox, "labelWidthSpin").value() == 40
    act(window, "actUndo").trigger()
    assert (d.width_mm, d.height_mm) == (50, 30)
    assert (combo.currentData().width_mm, combo.currentData().height_mm) == (50, 30)
    assert child(window, QDoubleSpinBox, "labelWidthSpin").value() == 50


def test_continuous_preset_sets_gap_zero(window) -> None:  # noqa: ANN001
    combo = child(window, QComboBox, "presetCombo")
    idx = next(i for i in range(combo.count()) if "Continuo" in combo.itemText(i))
    combo.setCurrentIndex(idx)
    combo.activated.emit(idx)
    assert window.model.doc.gap_mm == 0
    assert child(window, QDoubleSpinBox, "labelGapSpin").value() == 0


def test_width_spin_edit_and_undo(window) -> None:  # noqa: ANN001
    sp = child(window, QDoubleSpinBox, "labelWidthSpin")
    sp.setValue(42.5)
    assert window.model.doc.width_mm == 42.5
    act(window, "actUndo").trigger()
    assert window.model.doc.width_mm == 50


def test_orientation_swaps_and_undo(window) -> None:  # noqa: ANN001
    oc = child(window, QComboBox, "orientationCombo")
    i = oc.findData("portrait")
    oc.setCurrentIndex(i)
    oc.activated.emit(i)
    d = window.model.doc
    assert (d.width_mm, d.height_mm) == (30, 50)
    act(window, "actUndo").trigger()
    assert (d.width_mm, d.height_mm) == (50, 30)
    assert oc.currentData() == "landscape"


def test_portrait_then_preset_keeps_portrait(window) -> None:  # noqa: ANN001
    oc = child(window, QComboBox, "orientationCombo")
    i = oc.findData("portrait")
    oc.setCurrentIndex(i)
    oc.activated.emit(i)
    combo = child(window, QComboBox, "presetCombo")
    idx = next(j for j in range(combo.count()) if combo.itemText(j).strip().startswith("40 × 30"))
    combo.setCurrentIndex(idx)
    combo.activated.emit(idx)
    assert (window.model.doc.width_mm, window.model.doc.height_mm) == (30, 40)


# ------------------------------------------------------- guardar / abrir
def _design(window) -> None:  # noqa: ANN001
    t = window.add_text()
    window._props_edited(t.id, {"text": "Hola {{nombre}}", "bold": True, "valign": "middle",
                                "fit": "wrap", "align": "center"}, "")
    window.add_qr()
    window.add_barcode()
    window.add_shape()


def test_save_open_roundtrip(window, dialogs, tmp_path: Path) -> None:  # noqa: ANN001
    _design(window)
    before = LabelDocument.from_dict(window.model.doc.to_dict())
    dialogs["save"] = str(tmp_path / "mi_etiqueta")          # sin extensión
    act(window, "actSaveAs").trigger()
    saved = tmp_path / "mi_etiqueta.titulus"
    assert saved.exists()
    assert not window.isWindowModified()
    assert "mi_etiqueta.titulus" in window.windowTitle()
    act(window, "actNew").trigger()
    assert window.model.doc.elements == []
    dialogs["open"] = str(saved)
    act(window, "actOpen").trigger()
    after = window.model.doc
    before.name = after.name
    assert after == before
    assert layers(window).count() == 4
    assert not window.isWindowModified()
    assert window.recent_files()[0] == str(saved.resolve())


def test_save_uses_existing_path_without_dialog(window, dialogs, tmp_path: Path) -> None:  # noqa: ANN001
    dialogs["save"] = str(tmp_path / "a.plabel")
    window.add_text()
    act(window, "actSave").trigger()                       # sin ruta -> Guardar como
    assert (tmp_path / "a.plabel").exists()
    dialogs["save"] = str(tmp_path / "NO.plabel")
    window.add_qr()
    act(window, "actSave").trigger()
    assert not (tmp_path / "NO.plabel").exists()
    assert len(LabelDocument.load(tmp_path / "a.plabel").elements) == 2


def test_damaged_file_shows_error_and_keeps_document(window, dialogs, tmp_path: Path) -> None:  # noqa: ANN001
    t = window.add_text()
    bad = tmp_path / "roto.plabel"
    bad.write_text("{ esto no es json", "utf-8", newline="")
    assert window.load_path(str(bad)) is False
    assert any(k == "critical" and "roto.plabel" in m for k, m in dialogs["log"])
    assert window.model.doc.elements == [t]
    assert str(bad.resolve()) not in window.recent_files()


def test_open_with_missing_image_warns(window, dialogs, tmp_path: Path) -> None:  # noqa: ANN001
    p = tmp_path / "img.plabel"
    LabelDocument(elements=[ImageElement(path=str(tmp_path / "falta.png"))]).save(p)
    assert window.load_path(str(p))
    assert any(k == "warning" and "falta.png" in m for k, m in dialogs["log"])


def test_recent_files_max_8_and_dedup(window, tmp_path: Path) -> None:  # noqa: ANN001
    paths = []
    for i in range(10):
        p = tmp_path / f"r{i}.plabel"
        LabelDocument().save(p)
        paths.append(p)
        assert window.load_path(str(p))
    rec = window.recent_files()
    assert len(rec) == 8
    assert rec[0] == str(paths[-1].resolve())
    window.load_path(str(paths[5]))
    rec = window.recent_files()
    assert rec[0] == str(paths[5].resolve()) and len(rec) == 8 and len(set(rec)) == 8
    menu_actions = [a for a in window.recent_menu.actions() if a.text().endswith(".plabel")]
    assert len(menu_actions) == 8


def test_recent_menu_opens_file(window, tmp_path: Path) -> None:  # noqa: ANN001
    p = tmp_path / "rec.plabel"
    LabelDocument(elements=[QRElement(data="desde-recientes")]).save(p)
    window.load_path(str(p))
    act(window, "actNew").trigger()
    a = next(a for a in window.recent_menu.actions() if a.text() == "rec.plabel")
    a.trigger()
    assert window.model.doc.elements[0].data == "desde-recientes"


def test_dirty_indicator(window, dialogs, tmp_path: Path) -> None:  # noqa: ANN001
    assert not window.isWindowModified()
    window.add_text()
    assert window.isWindowModified() and "[*]" in window.windowTitle()
    dialogs["save"] = str(tmp_path / "d.plabel")
    act(window, "actSave").trigger()
    assert not window.isWindowModified()
    window.view.setFocus()
    window.scene.select_ids(window.model.ids())
    QTest.keyClick(window.view, Qt.Key.Key_Left)
    assert window.isWindowModified()
    act(window, "actUndo").trigger()
    assert not window.isWindowModified()


def test_close_with_changes_cancel_keeps_window(window) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QMessageBox
    window.add_text()
    window._ask_save_changes = lambda: QMessageBox.StandardButton.Cancel
    assert window.close() is False
    assert window.isVisible()


def test_new_with_changes_asks(window) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QMessageBox
    calls = []
    window.add_text()
    window._ask_save_changes = lambda: calls.append(1) or QMessageBox.StandardButton.Cancel
    act(window, "actNew").trigger()
    assert calls and len(window.model.doc.elements) == 1


# ------------------------------------------------------------ propiedades texto
def test_text_properties_panel_edits(window) -> None:  # noqa: ANN001
    t = window.add_text()
    child(window, QPlainTextEdit, "textContent").setPlainText("Nuevo texto")
    assert t.text == "Nuevo texto"
    child(window, QAbstractButton, "textBold").click()
    assert t.bold
    child(window, QAbstractButton, "textValign_bottom").click()
    assert t.valign == "bottom"
    child(window, QAbstractButton, "textValign_middle").click()
    assert t.valign == "middle"
    fit = child(window, QCheckBox, "textFit")
    assert fit.isChecked() and t.fit == "shrink"
    fit.click()
    assert t.fit == "wrap"
    child(window, QDoubleSpinBox, "textSize").setValue(20)
    assert t.font_size_pt == 20
    assert "Nuevo texto" in layers(window).item(0).text()


def test_wrap_overflow_shows_warning(window) -> None:  # noqa: ANN001
    t = window.add_text()
    warn = child(window, QLabel, "textOverflowWarning")
    panel = child(window, QWidget, "propertiesPanel")
    assert not warn.isVisibleTo(panel)
    child(window, QCheckBox, "textFit").click()          # wrap
    child(window, QPlainTextEdit, "textContent").setPlainText(
        "Un texto bastante largo que no cabe de ninguna manera en esta caja pequeña")
    assert t.fit == "wrap"
    assert warn.isVisibleTo(panel)
    child(window, QCheckBox, "textFit").click()          # shrink -> cabe
    assert t.fit == "shrink"
    assert not warn.isVisibleTo(panel)


def test_regression_app_printlabel_ui(window, svc) -> None:  # noqa: ANN001
    t = window.add_text()
    window._props_edited(t.id, {"text": "App PrintLabel", "font_size_pt": 14.0, "bold": True,
                                "width_mm": 30.0, "height_mm": 8.0}, "")
    window.props.refresh()
    assert not child(window, QLabel, "textOverflowWarning").isVisibleTo(window.props)
    from app.backend.render import text_layout
    assert text_layout(t, 203).lines == ["App PrintLabel"]


# ------------------------------------------------------------- vista previa
def test_preview_uses_backend_render(window, svc, monkeypatch) -> None:  # noqa: ANN001
    calls = []
    orig = svc.render

    def spy(doc):  # noqa: ANN001, ANN202
        calls.append(doc)
        return orig(doc)

    monkeypatch.setattr(svc, "render", spy)
    window.scene.render_fn = svc.render     # MainWindow toma la referencia al construir
    _design(window)
    act(window, "actPreview").trigger()
    assert calls and calls[-1] is window.model.doc
    pm = window.scene._preview_item.pixmap()
    assert (pm.width(), pm.height()) == (400, 240)
    assert qimage_to_bytes_1bit(pm.toImage()) == orig(window.model.doc).tobytes()
    assert not act(window, "actAddText").isEnabled()
    screenshot(window, "ui_preview.png")
    act(window, "actPreview").trigger()
    assert act(window, "actAddText").isEnabled()


def test_preview_bound_to_real_backend_render(window, svc) -> None:  # noqa: ANN001
    doc = window.model.doc
    window.add_qr()
    assert window.scene.render_fn(doc).tobytes() == svc.render(doc).tobytes()


def test_preview_refreshes_after_edit(window, svc) -> None:  # noqa: ANN001
    act(window, "actPreview").trigger()
    q = window.add_qr()
    window._props_edited(q.id, {"data": "otro"}, "")
    wait_until(lambda: qimage_to_bytes_1bit(window.scene._preview_item.pixmap().toImage())
               == svc.render(window.model.doc).tobytes(), 3)


# ----------------------------------------------------------- conexión
def _open_connect(window, no_exec):  # noqa: ANN001, ANN201
    act(window, "actConnect").trigger()
    dlg = next(d for d in no_exec if d.objectName() == "connectDialog")
    return dlg


def test_connect_dialog_to_simulated(window, no_exec, settings, svc) -> None:  # noqa: ANN001
    dlg = _open_connect(window, no_exec)
    tabs = child(dlg, QTabBar, "transportTabs")
    sim = next(i for i in range(tabs.count()) if tabs.tabText(i) == "Simulated")
    tabs.setCurrentIndex(sim)
    lst = child(dlg, QTreeWidget, "deviceList")
    wait_until(lambda: lst.topLevelItemCount() == 1 and not dlg._scanning)
    assert lst.topLevelItem(0).text(0) == "Simulated printer"
    lst.topLevelItem(0).setSelected(True)
    btn = child(dlg, QPushButton, "btnConnect")
    assert btn.isEnabled()
    btn.click()
    wait_until(lambda: svc.status().state == ConnState.CONNECTED)
    # (sin aserciones sobre connLabel/actConnect: el frontend los está cambiando)
    wait_until(lambda: bool(settings.value("printer/last_device")))
    assert json.loads(settings.value("printer/last_device"))["transport"] == "mock"
    screenshot(dlg, "ui_connect.png")
    dlg.close()


def test_connect_dialog_profile_combo(window, no_exec, svc) -> None:  # noqa: ANN001
    dlg = _open_connect(window, no_exec)
    pc = child(dlg, QComboBox, "profileCombo")
    assert pc.currentData() == "pt260_tspl"
    i = pc.findData("pt260_tspl_rot90")
    pc.setCurrentIndex(i)
    assert svc.get_profile().name == "pt260_tspl_rot90"
    dlg.close()


# ------------------------------------------------------------- impresión
def _open_print(window, no_exec):  # noqa: ANN001, ANN201
    act(window, "actPrint").trigger()
    return [d for d in no_exec if d.objectName() == "printDialog"][-1]


def test_print_not_connected_warns(window, no_exec, dialogs, jobs_dir) -> None:  # noqa: ANN001
    dlg = _open_print(window, no_exec)
    child(dlg, QPushButton, "btnPrint").click()
    assert any(k == "warning" and "not connected" in m for k, m in dialogs["log"])
    assert not list(jobs_dir.glob("*.bin")) if jobs_dir.exists() else True
    dlg.close()


def test_print_n_copies_density(window, no_exec, svc, jobs_dir, settings) -> None:  # noqa: ANN001
    _design(window)
    connect_mock(svc)
    dlg = _open_print(window, no_exec)
    child(dlg, QSpinBox, "copiesSpin").setValue(3)
    child(dlg, QSlider, "densitySlider").setValue(12)
    assert child(dlg, QSlider, "densitySlider").minimum() == 0
    assert child(dlg, QSlider, "densitySlider").maximum() == 15
    # vista previa del diálogo = backend.render
    prev = child(dlg, QLabel, "printPreview").pixmap()
    assert not prev.isNull()
    child(dlg, QPushButton, "btnPrint").click()
    wait_until(lambda: dlg.finished_ok, 10)
    bins = list(jobs_dir.glob("*.bin"))
    assert len(bins) == 1
    data = bins[0].read_bytes()
    assert b"DENSITY 12\r\n" in data and data.endswith(b"PRINT 1,3\r\n")
    assert int(settings.value("print/copies")) == 3


def test_print_cancel_from_dialog(window, no_exec, svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    started = threading.Event()
    orig = MockTransport._write_chunk

    async def slow(self, chunk):  # noqa: ANN001, ANN202
        if chunk != b"\x1b!?":
            started.set()
            await asyncio.sleep(0.02)
        await orig(self, chunk)

    monkeypatch.setattr(MockTransport, "_write_chunk", slow)
    monkeypatch.setattr(MockTransport, "default_chunk_size", 64)
    _design(window)
    connect_mock(svc)
    dlg = _open_print(window, no_exec)
    child(dlg, QPushButton, "btnPrint").click()
    wait_until(started.is_set, 5)
    cancel = child(dlg, QPushButton, "btnPrintCancel")
    assert cancel.text() == "Cancel"
    cancel.click()
    wait_until(lambda: not dlg.printing, 10)
    wait_until(lambda: svc.status().message == "Printing cancelled", 5)
    assert dlg.cancelled


# Regresión de BUG-5 (corregido y verificado por QA)
def test_print_cancel_not_reported_as_success(window, no_exec, svc, monkeypatch) -> None:  # noqa: ANN001
    started = threading.Event()
    orig = MockTransport._write_chunk

    async def slow(self, chunk):  # noqa: ANN001, ANN202
        if chunk != b"\x1b!?":
            started.set()
            await asyncio.sleep(0.02)
        await orig(self, chunk)

    monkeypatch.setattr(MockTransport, "_write_chunk", slow)
    monkeypatch.setattr(MockTransport, "default_chunk_size", 64)
    _design(window)
    connect_mock(svc)
    dlg = _open_print(window, no_exec)
    child(dlg, QPushButton, "btnPrint").click()
    wait_until(started.is_set, 5)
    child(dlg, QPushButton, "btnPrintCancel").click()
    wait_until(lambda: not dlg.printing, 10)
    assert not dlg.finished_ok
    assert "cancel" in child(dlg, QLabel, "printStatus").text().lower()


def test_print_error_shown_when_cover_open(window, no_exec, svc, dialogs, jobs_dir) -> None:  # noqa: ANN001
    connect_mock(svc)
    svc._transport.status_reply = b"\x01"
    dlg = _open_print(window, no_exec)
    child(dlg, QPushButton, "btnPrint").click()
    wait_until(lambda: not dlg.printing, 10)
    assert any(k == "critical" and "Cover open" in m for k, m in dialogs["log"])
    assert not list(jobs_dir.glob("*.bin"))


def test_status_bar_shows_print_message(window, svc) -> None:  # noqa: ANN001
    connect_mock(svc)
    svc.print_label(LabelDocument(), __import__("app.backend.api", fromlist=["PrintOptions"])
                    .PrintOptions()).result(10)
    wait_until(lambda: "Print job sent" in window.statusBar().currentMessage())
