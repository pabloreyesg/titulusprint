"""Tests end-to-end de PrinterService con la impresora simulada."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Iterator

import pytest
from PIL import Image

from app.backend.api import ConnState, PrinterStatus, PrintOptions
from app.backend.service import PrinterError, PrinterService
from app.backend.transports.mock import MOCK_DEVICE, MockTransport
from app.model.label import LabelDocument, QRElement, TextElement


@pytest.fixture
def svc(tmp_path: Path) -> Iterator[PrinterService]:
    s = PrinterService(config_path=tmp_path / "config.json", jobs_dir=tmp_path / "jobs")
    yield s
    s.shutdown()


def doc(name: str = "Prueba") -> LabelDocument:
    return LabelDocument(name=name, elements=[TextElement(text="Hola"), QRElement(x_mm=30)])


def test_scan_mock_only(svc: PrinterService) -> None:
    devices = svc.scan(("mock",), 0.1).result(5)
    assert devices == [MOCK_DEVICE]


def test_print_end_to_end(svc: PrinterService, tmp_path: Path) -> None:
    seen: list[PrinterStatus] = []
    svc.on_status(seen.append)
    svc.connect(MOCK_DEVICE).result(5)
    assert svc.status().state == ConnState.CONNECTED
    svc.print_label(doc(), PrintOptions(copies=3, density=10)).result(10)

    st = svc.status()
    assert st.state == ConnState.CONNECTED and st.progress is None
    assert any(s.state == ConnState.PRINTING for s in seen)
    assert any(s.progress == 1.0 for s in seen)

    bins = sorted((tmp_path / "jobs").glob("*.bin"))
    pngs = sorted((tmp_path / "jobs").glob("*.png"))
    assert len(bins) == 1 and len(pngs) == 1
    data = bins[0].read_bytes()
    assert data.startswith(b"SIZE 50 mm,30 mm\r\nGAP 3 mm,0 mm\r\n")
    assert b"DENSITY 10\r\n" in data and data.endswith(b"PRINT 1,3\r\n")
    prefix = b"BITMAP 0,0,50,240,0,"
    i = data.index(prefix) + len(prefix)
    expected = svc.render(doc())
    assert data[i:i + 50 * 240] == expected.tobytes()
    assert Image.open(pngs[0]).size == (400, 240)


def test_print_batch(svc: PrinterService, tmp_path: Path) -> None:
    svc.connect(MOCK_DEVICE).result(5)
    svc.print_batch([doc("a"), doc("b")], PrintOptions()).result(10)
    assert len(list((tmp_path / "jobs").glob("*.bin"))) == 2


def test_print_without_connection(svc: PrinterService) -> None:
    with pytest.raises(PrinterError):
        svc.print_label(doc(), PrintOptions()).result(5)


def test_profile_persisted(svc: PrinterService, tmp_path: Path) -> None:
    names = [p.name for p in svc.list_profiles()]
    assert "pt260_tspl" in names and svc.get_profile().name == "pt260_tspl"
    svc.set_profile("pt260_escpos")
    assert json.loads((tmp_path / "config.json").read_text("utf-8"))["profile"] == "pt260_escpos"
    with pytest.raises(ValueError):
        svc.set_profile("nope")
    svc.connect(MOCK_DEVICE).result(5)
    svc.print_label(doc(), PrintOptions()).result(10)
    data = next((tmp_path / "jobs").glob("*.bin")).read_bytes()
    assert data.startswith(b"\x1b@") and b"\x1dv0\x00" in data


def test_cancel(svc: PrinterService, monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    orig = MockTransport._write_chunk

    async def slow(self: MockTransport, chunk: bytes) -> None:
        started.set()
        import asyncio
        await asyncio.sleep(0.01)
        await orig(self, chunk)

    monkeypatch.setattr(MockTransport, "_write_chunk", slow)
    monkeypatch.setattr(MockTransport, "default_chunk_size", 64)
    svc.connect(MOCK_DEVICE).result(5)
    fut = svc.print_label(doc(), PrintOptions())
    assert started.wait(5)
    svc.cancel()
    assert fut.result(10) is None
    st = svc.status()
    assert st.message == "Printing cancelled" and st.state == ConnState.CONNECTED


def test_status_notification(svc: PrinterService) -> None:
    svc.connect(MOCK_DEVICE).result(5)
    svc._loop.call_soon_threadsafe(svc._on_notify, b"\x04")  # TSPL: sin papel
    import time
    for _ in range(50):
        if svc.status().paper_out:
            break
        time.sleep(0.02)
    st = svc.status()
    assert st.paper_out and st.message == "Out of paper"
    # el mock responde 00 a ESC ! ? antes de imprimir -> se limpia el estado y se imprime
    svc.print_label(doc(), PrintOptions()).result(10)
    assert svc.status().paper_out is False


def test_disconnect(svc: PrinterService) -> None:
    svc.connect(MOCK_DEVICE).result(5)
    svc.disconnect().result(5)
    assert svc.status().state == ConnState.DISCONNECTED


def test_cover_open_blocks_print(svc: PrinterService, monkeypatch: pytest.MonkeyPatch,
                                 tmp_path: Path) -> None:
    orig_open = MockTransport.open

    async def open_cover(self: MockTransport) -> None:
        await orig_open(self)
        self.status_reply = b"\x01"  # TSPL: tapa abierta

    monkeypatch.setattr(MockTransport, "open", open_cover)
    svc.connect(MOCK_DEVICE).result(5)
    with pytest.raises(PrinterError, match="Cover open"):
        svc.print_label(doc(), PrintOptions()).result(10)
    assert svc.status().cover_open
    assert not list((tmp_path / "jobs").glob("*.bin"))
