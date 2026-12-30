"""QA: PrinterService + transporte simulado + formato TSPL verificado en la impresora real."""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

from app.backend.api import ConnState, DeviceInfo, PrinterStatus, PrintOptions
from app.backend.protocols.tspl import TSPLEncoder
from app.backend.service import PrinterError, PrinterService
from app.backend.transports.mock import MOCK_DEVICE, MockTransport
from app.model.label import BarcodeElement, LabelDocument, QRElement, ShapeElement, TextElement

from .conftest import connect_mock, wait_until

TSPL_RE = re.compile(
    rb"\ASIZE (?P<w>[\d.]+) mm,(?P<h>[\d.]+) mm\r\n"
    rb"GAP (?P<gap>[\d.]+) mm,0 mm\r\n"
    rb"DIRECTION 1,0\r\n"
    rb"DENSITY (?P<d>\d+)\r\n"
    rb"CLS\r\n"
    rb"BITMAP 0,0,(?P<wb>\d+),(?P<rows>\d+),0,", re.S)


def parse_tspl(data: bytes) -> dict:
    """Valida un trabajo TSPL de UNA etiqueta y devuelve sus campos."""
    m = TSPL_RE.match(data)
    assert m, data[:120]
    wb, rows = int(m["wb"]), int(m["rows"])
    start = m.end()
    bitmap = data[start:start + wb * rows]
    rest = data[start + wb * rows:]
    pm = re.fullmatch(rb"\r\nPRINT 1,(\d+)\r\n", rest)
    assert pm, rest[:60]
    return {"w": m["w"].decode(), "h": m["h"].decode(), "gap": m["gap"].decode(),
            "density": int(m["d"]), "wb": wb, "rows": rows, "bitmap": bitmap,
            "copies": int(pm[1])}


def demo_doc(name: str = "QA demo") -> LabelDocument:
    return LabelDocument(name=name, elements=[
        TextElement(text="App PrintLabel", font_size_pt=14, bold=True, width_mm=30, height_mm=8),
        QRElement(data="https://example.com", x_mm=34, y_mm=1, size_mm=14),
        BarcodeElement(data="123456789012", x_mm=1, y_mm=18, width_mm=30, height_mm=10),
        ShapeElement(shape="rect", x_mm=0, y_mm=0, width_mm=50, height_mm=30),
    ])


def jobs(d: Path) -> tuple[list[Path], list[Path]]:
    return sorted(d.glob("*.bin")), sorted(d.glob("*.png"))


# ------------------------------------------------------------- configuración
def test_service_uses_printlabel_config_mock_dir(svc: PrinterService, jobs_dir: Path) -> None:
    assert svc.jobs_dir == jobs_dir
    assert svc.get_profile().name == "pt260_tspl"


def test_default_profile_is_pt260_tspl_and_verified(svc: PrinterService) -> None:
    p = svc.get_profile()
    assert p.encoder == "tspl" and p.rotation_deg == 0 and p.printhead_dots == 400 and p.verified


# -------------------------------------------------------------- TSPL exacto
def test_verified_tspl_job_50x30(svc: PrinterService, jobs_dir: Path) -> None:
    doc = demo_doc()
    connect_mock(svc)
    svc.print_label(doc, PrintOptions(copies=2, density=11)).result(10)
    bins, pngs = jobs(jobs_dir)
    assert len(bins) == 1 and len(pngs) == 1
    data = bins[0].read_bytes()
    assert data.startswith(b"SIZE 50 mm,30 mm\r\nGAP 3 mm,0 mm\r\nDIRECTION 1,0\r\n"
                           b"DENSITY 11\r\nCLS\r\nBITMAP 0,0,50,240,0,")
    assert data.endswith(b"\r\nPRINT 1,2\r\n")
    j = parse_tspl(data)
    ref = svc.render(doc)
    assert ref.mode == "1" and ref.size == (400, 240)
    assert j["bitmap"] == ref.tobytes()                       # SIN invertir
    assert len(data) == len(b"SIZE 50 mm,30 mm\r\nGAP 3 mm,0 mm\r\nDIRECTION 1,0\r\n"
                            b"DENSITY 11\r\nCLS\r\nBITMAP 0,0,50,240,0,") + 12000 + 2 + 11
    png = Image.open(pngs[0])
    assert png.size == (400, 240)
    assert png.convert("1").tobytes() == ref.tobytes()


def test_black_pixel_is_bit_zero_end_to_end(svc: PrinterService, jobs_dir: Path) -> None:
    doc = LabelDocument(elements=[ShapeElement(shape="rect", filled=True, x_mm=0, y_mm=0,
                                               width_mm=1, height_mm=1)])
    connect_mock(svc)
    svc.print_label(doc, PrintOptions()).result(10)
    j = parse_tspl(jobs(jobs_dir)[0][0].read_bytes())
    assert j["bitmap"][0] == 0x00              # 8 píxeles negros -> 0x00
    assert j["bitmap"][1] == 0xFF              # blanco -> 0xFF
    assert j["bitmap"][-1] == 0xFF


def test_gap_zero_continuous(svc: PrinterService, jobs_dir: Path) -> None:
    connect_mock(svc)
    svc.print_label(LabelDocument(width_mm=60, height_mm=15, gap_mm=0), PrintOptions()).result(10)
    data = jobs(jobs_dir)[0][0].read_bytes()
    assert b"\r\nGAP 0 mm,0 mm\r\n" in data
    j = parse_tspl(data)
    assert (j["w"], j["h"], j["wb"], j["rows"]) == ("60", "15", 60, 120)


@pytest.mark.parametrize("dens,exp", [(0, 0), (8, 8), (15, 15), (-3, 0), (99, 15)])
def test_density_range_0_15(svc: PrinterService, jobs_dir: Path, dens: int, exp: int) -> None:
    connect_mock(svc)
    svc.print_label(LabelDocument(), PrintOptions(density=dens)).result(10)
    assert parse_tspl(jobs(jobs_dir)[0][0].read_bytes())["density"] == exp


@pytest.mark.parametrize("w,h,wb,rows", [(40, 30, 40, 240), (15, 40, 15, 320), (1, 1, 1, 8)])
def test_other_sizes_tspl(svc: PrinterService, jobs_dir: Path, w, h, wb, rows) -> None:  # noqa: ANN001
    connect_mock(svc)
    svc.print_label(LabelDocument(width_mm=w, height_mm=h), PrintOptions()).result(10)
    j = parse_tspl(jobs(jobs_dir)[0][0].read_bytes())
    assert (j["w"], j["h"], j["wb"], j["rows"]) == (str(w), str(h), wb, rows)


def test_default_copies_is_print_1_1(svc: PrinterService, jobs_dir: Path) -> None:
    connect_mock(svc)
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    assert parse_tspl(jobs(jobs_dir)[0][0].read_bytes())["copies"] == 1


def test_status_query_bytes_and_ready_byte() -> None:
    enc = TSPLEncoder()
    assert enc.status_request() == b"\x1b!?"
    ok = enc.parse_status(b"\x00")
    assert ok.cover_open is False and ok.paper_out is False and ok.error is None
    assert enc.parse_status(b"\x01").cover_open is True
    assert enc.parse_status(b"\x04").paper_out is True
    assert enc.parse_status(b"\x80").error
    assert enc.parse_status(b"\x00\x00") is None


def test_usb_ids() -> None:
    from app.backend.transports import usb
    assert (usb.PT260_VID, usb.PT260_PID) == (0x0483, 0x5720)


# ----------------------------------------------------------- flujo / estado
def test_on_status_called_from_backend_thread(svc: PrinterService) -> None:
    threads: list[str] = []
    seen: list[PrinterStatus] = []

    def cb(st: PrinterStatus) -> None:
        threads.append(threading.current_thread().name)
        seen.append(st)

    svc.on_status(cb)
    connect_mock(svc)
    assert seen and all(t != threading.main_thread().name for t in threads)
    states = [s.state for s in seen]
    assert ConnState.CONNECTING in states and states[-1] == ConnState.CONNECTED


def test_futures_are_concurrent_futures(svc: PrinterService) -> None:
    import concurrent.futures as cf
    f = svc.connect(MOCK_DEVICE)
    assert isinstance(f, cf.Future)
    f.result(5)
    assert isinstance(svc.scan(("mock",), 0.1), cf.Future)


def test_scan_mock_never_touches_hardware(svc: PrinterService) -> None:
    assert svc.scan(("mock",), 0.1).result(5) == [MOCK_DEVICE]


def test_scan_hidden_mock_with_show_mock_false(tmp_path: Path) -> None:
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"show_mock": False, "mock_dir": str(tmp_path / "j")}), encoding="utf-8", newline="")
    s = PrinterService(config_path=cfg)
    try:
        assert s.scan((), 0.1).result(5) == []
        assert s.scan(("mock",), 0.1).result(5) == [MOCK_DEVICE]   # pedido explícito
    finally:
        s.shutdown()


def test_print_without_connection_raises_spanish(svc: PrinterService) -> None:
    with pytest.raises(PrinterError, match="No printer connected"):
        svc.print_label(LabelDocument(), PrintOptions()).result(5)


def test_messages_are_spanish(svc: PrinterService) -> None:
    msgs: list[str] = []
    svc.on_status(lambda st: msgs.append(st.message))
    connect_mock(svc)
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    svc.disconnect().result(5)
    joined = " | ".join(msgs)
    for frag in ("Connecting to Simulated printer", "Connected to Simulated printer",
                 "Print job sent", "Disconnected"):
        assert frag in joined, joined


def test_progress_goes_to_one(svc: PrinterService) -> None:
    prog: list[float] = []
    svc.on_status(lambda st: st.progress is not None and prog.append(st.progress))
    connect_mock(svc)
    svc.print_label(demo_doc(), PrintOptions()).result(10)
    assert prog and prog[-1] == 1.0 and prog == sorted(prog)
    st = svc.status()
    assert st.state == ConnState.CONNECTED and st.progress is None


@pytest.mark.parametrize("byte,flag,text", [(b"\x01", "cover_open", "Cover open"),
                                            (b"\x04", "paper_out", "Out of paper"),
                                            (b"\x05", "cover_open", "Cover open")])
def test_cover_or_paper_blocks_print(svc: PrinterService, jobs_dir: Path,
                                     monkeypatch: pytest.MonkeyPatch, byte, flag, text) -> None:  # noqa: ANN001
    orig = MockTransport.open

    async def open_bad(self: MockTransport) -> None:
        await orig(self)
        self.status_reply = byte

    monkeypatch.setattr(MockTransport, "open", open_bad)
    connect_mock(svc)
    with pytest.raises(PrinterError, match=text):
        svc.print_label(LabelDocument(), PrintOptions()).result(10)
    assert getattr(svc.status(), flag)
    assert jobs(jobs_dir) == ([], [])
    assert svc.status().state == ConnState.CONNECTED


def test_recovers_after_cover_closed(svc: PrinterService, jobs_dir: Path) -> None:
    connect_mock(svc)
    t = svc._transport
    t.status_reply = b"\x01"
    with pytest.raises(PrinterError):
        svc.print_label(LabelDocument(), PrintOptions()).result(10)
    t.status_reply = b"\x00"
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    assert len(jobs(jobs_dir)[0]) == 1
    assert not svc.status().cover_open


def _slow_mock(monkeypatch: pytest.MonkeyPatch, started: threading.Event) -> None:
    orig = MockTransport._write_chunk

    async def slow(self: MockTransport, chunk: bytes) -> None:
        if chunk != b"\x1b!?":
            started.set()
            await asyncio.sleep(0.01)
        await orig(self, chunk)

    monkeypatch.setattr(MockTransport, "_write_chunk", slow)
    monkeypatch.setattr(MockTransport, "default_chunk_size", 64)


def test_cancel_running_job(svc: PrinterService, monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    _slow_mock(monkeypatch, started)
    connect_mock(svc)
    fut = svc.print_label(demo_doc(), PrintOptions())
    assert started.wait(5)
    svc.cancel()
    assert fut.result(10) is None                  # sin excepción
    st = svc.status()
    assert st.message == "Printing cancelled" and st.state == ConnState.CONNECTED
    assert st.progress is None


def test_cancel_also_drops_queued_jobs(svc: PrinterService, monkeypatch: pytest.MonkeyPatch,
                                       jobs_dir: Path) -> None:
    started = threading.Event()
    _slow_mock(monkeypatch, started)
    connect_mock(svc)
    f1 = svc.print_label(demo_doc("uno"), PrintOptions())
    f2 = svc.print_label(demo_doc("dos"), PrintOptions())
    assert started.wait(5)
    svc.cancel()
    assert f1.result(10) is None and f2.result(10) is None
    names = [p.name for p in jobs_dir.glob("*.bin")]
    assert not any("dos" in n for n in names)


def test_print_works_after_cancel(svc: PrinterService, monkeypatch: pytest.MonkeyPatch,
                                  jobs_dir: Path) -> None:
    started = threading.Event()
    _slow_mock(monkeypatch, started)
    connect_mock(svc)
    f = svc.print_label(demo_doc("c1"), PrintOptions())
    assert started.wait(5)
    svc.cancel()
    f.result(10)
    svc.print_label(LabelDocument(name="despues"), PrintOptions()).result(20)
    assert any("despues" in p.name for p in jobs_dir.glob("*.bin"))
    assert svc.status().message.startswith("Print job sent")


# Regresión de BUG-3 (corregido y verificado por QA)
def test_cancel_when_idle_does_not_leave_cancelling(svc: PrinterService) -> None:
    connect_mock(svc)
    svc.cancel()
    time.sleep(0.2)
    assert svc.status().message != "Cancelling…"


def test_print_batch_one_job_per_doc(svc: PrinterService, jobs_dir: Path) -> None:
    connect_mock(svc)
    docs = [LabelDocument(name=f"lote{i}", elements=[TextElement(text=f"N {i}")])
            for i in range(3)]
    svc.print_batch(docs, PrintOptions(copies=2, density=5)).result(20)
    bins = sorted(jobs_dir.glob("*.bin"), key=lambda p: p.stat().st_mtime_ns)
    assert len(bins) == 3
    for i, b in enumerate(sorted(bins, key=lambda p: p.name.split("_", 1)[1])):
        j = parse_tspl(b.read_bytes())
        assert j["copies"] == 2 and j["density"] == 5
        assert j["bitmap"] == svc.render(docs[i]).tobytes()
    assert "3 label(s) × 2" in svc.status().message


def test_png_equals_render_for_each_batch_doc(svc: PrinterService, jobs_dir: Path) -> None:
    connect_mock(svc)
    docs = [LabelDocument(name=f"p{i}", elements=[QRElement(data=f"d{i}")]) for i in range(2)]
    svc.print_batch(docs, PrintOptions()).result(20)
    pngs = {p.stem.split("_", 1)[1]: p for p in jobs_dir.glob("*.png")}
    for d in docs:
        assert Image.open(pngs[d.name]).convert("1").tobytes() == svc.render(d).tobytes()


def test_job_filenames_unique_same_name(svc: PrinterService, jobs_dir: Path) -> None:
    connect_mock(svc)
    for _ in range(3):
        svc.print_label(LabelDocument(name="igual"), PrintOptions()).result(10)
    assert len(list(jobs_dir.glob("*.bin"))) == 3


def test_disconnect_then_print_fails(svc: PrinterService) -> None:
    connect_mock(svc)
    svc.disconnect().result(5)
    assert svc.status().state == ConnState.DISCONNECTED and svc.status().device is None
    with pytest.raises(PrinterError):
        svc.print_label(LabelDocument(), PrintOptions()).result(5)


def test_connect_unknown_transport_spanish_error(svc: PrinterService) -> None:
    with pytest.raises(Exception):
        svc.connect(DeviceInfo("mock2", "x", "rara")).result(5)  # type: ignore[arg-type]


def test_connect_mock_dir_not_creatable(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8", newline="")
    s = PrinterService(config_path=tmp_path / "c.json", jobs_dir=blocker / "sub")
    try:
        with pytest.raises(PrinterError, match="Could not connect"):
            s.connect(MOCK_DEVICE).result(5)
        assert s.status().state == ConnState.ERROR
    finally:
        s.shutdown()


# ---------------------------------------------------------------- perfiles
def test_profiles_set_list_persist(svc: PrinterService, qa_config: Path) -> None:
    names = [p.name for p in svc.list_profiles()]
    assert "pt260_tspl" in names and len(names) >= 3
    svc.set_profile("pt260_tspl_rot90")
    assert svc.get_profile().name == "pt260_tspl_rot90"
    assert json.loads(qa_config.read_text("utf-8"))["profile"] == "pt260_tspl_rot90"
    s2 = PrinterService()
    try:
        assert s2.get_profile().name == "pt260_tspl_rot90"
    finally:
        s2.shutdown()
    with pytest.raises(ValueError):
        svc.set_profile("no-existe")


def test_rot90_profile_swaps_size_and_rotates(svc: PrinterService, jobs_dir: Path) -> None:
    svc.set_profile("pt260_tspl_rot90")
    connect_mock(svc)
    doc = LabelDocument(width_mm=50, height_mm=30)
    svc.print_label(doc, PrintOptions()).result(10)
    data = next(jobs_dir.glob("*.bin")).read_bytes()
    assert data.startswith(b"SIZE 30 mm,50 mm\r\n")
    assert b"BITMAP 0,0,30,400,0," in data
    # el PNG de la simulada sigue siendo el render sin rotar
    png = Image.open(next(jobs_dir.glob("*.png")))
    assert png.size == (400, 240)


def test_back_to_tspl_profile(svc: PrinterService, jobs_dir: Path) -> None:
    svc.set_profile("pt260_escpos")
    svc.set_profile("pt260_tspl")
    connect_mock(svc)
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    parse_tspl(next(jobs_dir.glob("*.bin")).read_bytes())


# ---------------------------------------------------------------- shutdown
def test_shutdown_idempotent(qa_config: Path) -> None:
    s = PrinterService()
    connect_mock(s)
    s.shutdown()
    s.shutdown()
    assert not s._thread.is_alive()


# Regresión de BUG-4 (corregido y verificado por QA)
def test_calls_after_shutdown_fail_fast(qa_config: Path) -> None:
    s = PrinterService()
    s.shutdown()
    f = s.print_label(LabelDocument(), PrintOptions())
    with pytest.raises(Exception) as ei:
        f.result(2)
    assert not isinstance(ei.value, TimeoutError)
