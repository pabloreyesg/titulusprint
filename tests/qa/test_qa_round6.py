"""QA (6ª ronda): perfil recordado por dispositivo, vista previa al dpi del perfil, cancelación."""
from __future__ import annotations

import asyncio
import json
import threading

import pytest
from PIL import Image

from app.backend.api import DeviceInfo, PrintOptions
from app.backend.service import PrinterService
from app.backend.transports.mock import MockTransport, mock_device
from app.model.label import LabelDocument, QRElement

from .conftest import connect_mock, wait_until


def _devid(monkeypatch, info) -> None:  # noqa: ANN001
    monkeypatch.setattr(MockTransport, "device_id", lambda self: dict(info), raising=False)


XP = {"MODEL": "XP-420B", "COMMAND SET": "TSPL"}


# ------------------------------------------------------------ perfil por dispositivo
def test_device_key() -> None:
    k = PrinterService.device_key
    assert k(DeviceInfo("usb", "usb:0483:5720:1:7", "x")) == "0483:5720"
    assert k(DeviceInfo("usb", "usb:0483:5720:2:9", "x")) == "0483:5720"      # estable
    assert k(DeviceInfo("ble", "3CA8-UUID", "x")) == "3CA8-UUID"
    assert k(DeviceInfo("usb", "winspool:PT-260", "x")) == "winspool:PT-260"
    assert k(DeviceInfo("usb", "/dev/usb/lp0", "x")) == "/dev/usb/lp0"


def test_manual_choice_beats_detection_on_reconnect(svc, monkeypatch, qa_config) -> None:  # noqa: ANN001
    _devid(monkeypatch, XP)
    connect_mock(svc)
    assert svc.get_profile().name == "generic_tspl"
    svc.set_profile("generic_escpos")                      # elección manual con dispositivo
    cfg = json.loads(qa_config.read_text())
    assert cfg["device_profiles"][svc.device_key(mock_device())] == "generic_escpos"
    svc.disconnect().result(5)
    connect_mock(svc)
    assert svc.get_profile().name == "generic_escpos"      # prevalece sobre la autodetección
    assert svc.detected_profile() == "generic_tspl"        # lo detectado sigue informándose
    s2 = PrinterService()                                  # y sobrevive a reiniciar
    try:
        connect_mock(s2)
        assert s2.get_profile().name == "generic_escpos"
    finally:
        s2.shutdown()


def test_remember_false_does_not_store(svc, monkeypatch, qa_config) -> None:  # noqa: ANN001
    _devid(monkeypatch, XP)
    connect_mock(svc)
    svc.set_profile("generic_escpos", remember=False)
    assert not (json.loads(qa_config.read_text()).get("device_profiles") or {})
    svc.disconnect().result(5)
    connect_mock(svc)
    assert svc.get_profile().name == "generic_tspl"


def test_choice_without_device_not_remembered(svc, qa_config) -> None:  # noqa: ANN001
    svc.set_profile("generic_escpos")
    assert not (json.loads(qa_config.read_text()).get("device_profiles") or {})
    assert json.loads(qa_config.read_text())["profile"] == "generic_escpos"


def test_saved_invalid_device_profile_ignored(svc, monkeypatch, qa_config) -> None:  # noqa: ANN001
    cfg = json.loads(qa_config.read_text())
    cfg["device_profiles"] = {svc.device_key(mock_device()): "no-existe"}
    qa_config.write_text(json.dumps(cfg))
    s = PrinterService()
    try:
        _devid(monkeypatch, XP)
        connect_mock(s)
        assert s.get_profile().name == "generic_tspl"
    finally:
        s.shutdown()


def test_pt260_bytes_after_remembered_choice(svc, jobs_dir, monkeypatch) -> None:  # noqa: ANN001
    _devid(monkeypatch, {"MODEL": "PT260"})
    connect_mock(svc)
    svc.set_profile("pt260_tspl")
    svc.disconnect().result(5)
    connect_mock(svc)
    doc = LabelDocument(elements=[QRElement()])
    svc.print_label(doc, PrintOptions(copies=2, density=8)).result(10)
    data = next(jobs_dir.glob("*.bin")).read_bytes()
    assert data == (b"SIZE 50 mm,30 mm\r\nGAP 3 mm,0 mm\r\nDIRECTION 1,0\r\nDENSITY 8\r\nCLS\r\n"
                    b"BITMAP 0,0,50,240,0," + svc.render(doc).tobytes() + b"\r\nPRINT 1,2\r\n")


# ------------------------------------------------------------ vista previa al dpi del perfil
def test_render_preview_uses_profile_dpi(svc) -> None:  # noqa: ANN001
    from app.ui.profiles import render_preview
    doc = LabelDocument()
    assert render_preview(svc, doc).size == (400, 240)
    svc.set_profile("generic_tspl")
    svc.set_profile_settings("generic_tspl", {"dpi": 300})
    img = render_preview(svc, doc)
    assert img.size == (592, 354) and doc.dpi == 203            # el doc original no cambia


def test_preview_canvas_print_batch_at_300dpi(window, svc, no_exec, dialogs, tmp_path, jobs_dir) -> None:  # noqa: ANN001
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QLabel, QListWidget, QPushButton
    svc.set_profile("generic_tspl")
    svc.set_profile_settings("generic_tspl", {"dpi": 300})
    t = window.add_text()
    window._props_edited(t.id, {"text": "{{n}}"}, "")
    window.findChild(QAction, "actPreview").trigger()
    pm = window.scene._preview_item.pixmap()
    assert (pm.width(), pm.height()) == (592, 354)
    window.findChild(QAction, "actPreview").trigger()
    # diálogo imprimir: la vista previa existe y la impresión simulada guarda PNG a 300 dpi
    connect_mock(svc)
    window.findChild(QAction, "actPrint").trigger()
    pd = [d for d in no_exec if d.objectName() == "printDialog"][-1]
    assert not pd.findChild(QLabel, "printPreview").pixmap().isNull()
    pd.findChild(QPushButton, "btnPrint").click()
    wait_until(lambda: pd.finished_ok, 10)
    png = next(jobs_dir.glob("*.png"))
    assert Image.open(png).size == (592, 354)
    # lote: vista previa generada
    p = tmp_path / "d.csv"
    p.write_text("n\nA\nB\n", "utf-8")
    window.findChild(QAction, "actBatch").trigger()
    bd = [d for d in no_exec if d.objectName() == "batchDialog"][-1]
    bd.load_csv(str(p))
    assert bd.findChild(QListWidget, "batchPreview").count() == 2


# ------------------------------------------------------------ cancelación
def test_cancel_messages(svc, monkeypatch) -> None:  # noqa: ANN001
    started = threading.Event()
    orig = MockTransport._write_chunk

    async def slow(self, chunk):  # noqa: ANN001, ANN202
        if chunk != b"\x1b!?":
            started.set()
            await asyncio.sleep(0.01)
        await orig(self, chunk)

    monkeypatch.setattr(MockTransport, "_write_chunk", slow)
    monkeypatch.setattr(MockTransport, "default_chunk_size", 64)
    msgs: list[str] = []
    svc.on_status(lambda st: msgs.append(st.message))
    connect_mock(svc)
    f = svc.print_label(LabelDocument(elements=[QRElement()]), PrintOptions())
    assert started.wait(5)
    svc.cancel()
    assert f.result(10) is None
    assert "Cancelling…" in msgs and svc.status().message == "Printing cancelled"


@pytest.mark.xfail(strict=True, reason="BUG-16: el FakeBackend termina la cancelación con "
                   "'Print cancelled' en vez de 'Printing cancelled' como el backend real (contrato)")
def test_fake_backend_cancel_message_matches_contract() -> None:
    import time
    from app.ui.fake_backend import FakeBackend
    fb = FakeBackend(delay_s=0.4)
    fb.connect(DeviceInfo("mock", "mock://simulada", "Simulated printer")).result(5)
    f = fb.print_label(LabelDocument(), PrintOptions(copies=5))
    time.sleep(0.1)
    fb.cancel()
    assert f.result(5) is None
    assert fb.status().message == "Printing cancelled"


# ------------------------------------------------------------ BUG-15 extra
def test_exp_suffix_refreshes_after_profile_change_in_connect_dialog(window, no_exec, svc) -> None:  # noqa: ANN001
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QComboBox
    connect_mock(svc)
    wait_until(lambda: window.findChild(QAction, "actConnect").iconText() == "Simulated")
    window.findChild(QAction, "actConnect").trigger()
    dlg = [d for d in no_exec if d.objectName() == "connectDialog"][-1]
    pc = dlg.findChild(QComboBox, "profileCombo")
    pc.setCurrentIndex(pc.findData("generic_tspl"))
    wait_until(lambda: window.findChild(QAction, "actConnect").iconText() == "Simulated (exp.)", 3)
    pc.setCurrentIndex(pc.findData("pt260_tspl"))
    wait_until(lambda: window.findChild(QAction, "actConnect").iconText() == "Simulated", 3)
