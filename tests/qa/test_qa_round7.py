"""QA (7ª ronda): BLE ack/credit/none con cliente GATT falso, resincronización al abortar."""
from __future__ import annotations

import asyncio
import re
import sys
import threading
import time
import types

import pytest

from app.backend.api import ConnState, DeviceInfo, PrintOptions
from app.backend.protocols.registry import PROFILES
from app.backend.service import PrinterError, PrinterService
from app.backend.transports import ble
from app.backend.transports.base import TransportError
from app.backend.transports.mock import MockTransport
from app.model.label import LabelDocument, QRElement, TextElement

from .conftest import connect_mock, wait_until

ORIG_BLE_OPEN = ble.BleTransport.open          # antes del fixture no_real_hardware
BLE_DEV = DeviceInfo("ble", "AA-BB-PT260", "PT-260_0000", -60)


def demo() -> LabelDocument:
    return LabelDocument(name="ble", elements=[TextElement(text="BLE"), QRElement(x_mm=30)])


def verified(svc, doc, copies=1, density=8) -> bytes:  # noqa: ANN001
    return (b"SIZE 50 mm,30 mm\r\nGAP 3 mm,0 mm\r\nDIRECTION 1,0\r\n"
            + f"DENSITY {density}\r\n".encode() + b"CLS\r\nBITMAP 0,0,50,240,0,"
            + svc.render(doc).tobytes() + b"\r\n" + f"PRINT 1,{copies}\r\n".encode())


# =========================================================== cliente GATT falso
class FChar:
    def __init__(self, uuid, props, handle=1):  # noqa: ANN001
        self.uuid = ble.norm_uuid(uuid)
        self.properties = props
        self.service_handle = handle
        self.max_write_without_response_size = 244


class FService:
    def __init__(self, uuid, chars, handle=1):  # noqa: ANN001
        self.uuid = ble.norm_uuid(uuid)
        self.characteristics = chars
        self.handle = handle


class FServices(list):
    def get_characteristic(self, u):  # noqa: ANN001, ANN201
        u = ble.norm_uuid(u)
        return next((c for s in self for c in s.characteristics if c.uuid == u), None)

    def get_service(self, h):  # noqa: ANN001, ANN201
        return next((s for s in self if s.handle == h), None)


class FakePrinter:
    """Estado compartido de la 'impresora' BLE simulada."""

    def __init__(self, credit_char=True, grant_every=4, grant=4, mtu=185, status=b"\x00",
                 extra_ff03=()):  # noqa: ANN001
        self.credit_char, self.grant_every, self.grant, self.mtu = credit_char, grant_every, grant, mtu
        self.status, self.extra_ff03 = status, list(extra_ff03)
        self.writes: list[tuple[bytes, bool]] = []
        self.stream = bytearray()
        self.credits_granted = 4     # créditos iniciales que asume el transporte
        self.max_outstanding = 0


def make_bleak(printer: FakePrinter):  # noqa: ANN201
    class BleakClient:
        def __init__(self, target, disconnected_callback=None, timeout=15.0):  # noqa: ANN001
            self.target = target
            self.is_connected = False
            self.mtu_size = printer.mtu
            chars = [FChar("ff01", ["notify"]),
                     FChar("ff02", ["write", "write-without-response"])]
            if printer.credit_char:
                chars.append(FChar("ff03", ["notify"]))
            self.services = FServices([FService("1800", [FChar("2a00", ["read"], 9)], 9),
                                       FService("ff00", chars, 1)])
            self.cbs: dict[str, object] = {}
            self.wwr_since_grant = 0

        async def connect(self):  # noqa: ANN201
            self.is_connected = True
            for d in printer.extra_ff03:
                asyncio.get_running_loop().call_soon(self._notify, "ff03", d)

        async def disconnect(self):  # noqa: ANN201
            self.is_connected = False

        async def start_notify(self, char, cb):  # noqa: ANN001, ANN201
            self.cbs[char.uuid] = cb

        async def stop_notify(self, char):  # noqa: ANN001, ANN201
            self.cbs.pop(char.uuid, None)

        def _notify(self, short, data):  # noqa: ANN001, ANN202
            cb = self.cbs.get(ble.norm_uuid(short))
            if cb:
                cb(None, bytearray(data))

        async def write_gatt_char(self, char, data, response=False):  # noqa: ANN001, ANN201
            data = bytes(data)
            assert char.uuid == ble.norm_uuid("ff02")
            printer.writes.append((data, response))
            loop = asyncio.get_running_loop()
            if not response:      # cada paquete sin respuesta consume un crédito (también ESC ! ?)
                used = sum(1 for _d, r in printer.writes if not r)
                printer.max_outstanding = max(printer.max_outstanding,
                                              used - (printer.credits_granted - 4))
                self.wwr_since_grant += 1
                if printer.grant_every and self.wwr_since_grant >= printer.grant_every:
                    self.wwr_since_grant = 0
                    printer.credits_granted += printer.grant
                    loop.call_soon(self._notify, "ff03", bytes([0x01, printer.grant]))
            if data == b"\x1b!?":
                loop.call_soon(self._notify, "ff01", printer.status)
                return
            printer.stream += data

    return types.SimpleNamespace(BleakClient=BleakClient, BleakScanner=None)


@pytest.fixture
def ble_env(monkeypatch, tmp_path):  # noqa: ANN001, ANN201
    monkeypatch.setattr(ble.BleTransport, "open", ORIG_BLE_OPEN)

    def make(flow="ack", **kw):  # noqa: ANN001, ANN202
        printer = FakePrinter(**kw)
        monkeypatch.setitem(sys.modules, "bleak", make_bleak(printer))
        import json
        cfg = tmp_path / f"c_{flow}.json"
        cfg.write_text(json.dumps({"ble_flow": flow, "mock_dir": str(tmp_path / "j"),
                                   "status_poll_s": 0}), encoding="utf-8", newline="")
        s = PrinterService(config_path=cfg)
        services.append(s)
        return s, printer
    services: list[PrinterService] = []
    yield make
    for s in services:
        s.shutdown()


def data_writes(p: FakePrinter) -> list[tuple[bytes, bool]]:
    return [(d, r) for d, r in p.writes if d != b"\x1b!?"]


# ------------------------------------------------------------------ ack
@pytest.mark.parametrize("mtu,chunk", [(185, 180), (247, 180), (100, 97), (23, 20)])
def test_ble_ack_write_with_response_chunks(ble_env, mtu, chunk) -> None:  # noqa: ANN001
    svc, p = ble_env("ack", mtu=mtu)
    svc.connect(BLE_DEV).result(5)
    assert "experimental Bluetooth" not in svc.status().message
    doc = demo()
    svc.print_label(doc, PrintOptions()).result(20)
    w = data_writes(p)
    assert all(r for _d, r in w)                                   # response=True
    assert all(len(d) <= chunk for d, _r in w)
    total = verified(svc, doc)
    assert bytes(p.stream) == total                                # flujo íntegro
    # 3 paquetes lógicos (setup, BITMAP, PRINT) troceados a `chunk`
    import math
    pk = [total[:total.index(b"BITMAP")], total[total.index(b"BITMAP"):total.index(b"PRINT 1")],
          total[total.index(b"PRINT 1"):]]
    assert len(w) == sum(math.ceil(len(x) / chunk) for x in pk)


def test_ble_status_query_and_cover_open(ble_env) -> None:  # noqa: ANN001
    svc, p = ble_env("ack", status=b"\x01")
    svc.connect(BLE_DEV).result(5)
    with pytest.raises(PrinterError, match="Cover open"):
        svc.print_label(demo(), PrintOptions()).result(10)
    assert data_writes(p) == []


# ------------------------------------------------------------------ credit
def test_ble_credit_consumes_credits(ble_env) -> None:  # noqa: ANN001
    svc, p = ble_env("credit", grant_every=4, grant=4,
                     extra_ff03=[b"\x02\xb6\x00"])                 # tamaño de paquete: no es estado
    svc.connect(BLE_DEV).result(5)
    assert svc.status().message.endswith(" — experimental Bluetooth mode: credit")
    doc = demo()
    svc.print_label(doc, PrintOptions()).result(20)
    w = data_writes(p)
    assert w and not any(r for _d, r in w)                         # write-without-response
    assert bytes(p.stream) == verified(svc, doc)
    assert p.max_outstanding <= 4                                  # nunca más que los créditos
    t = svc._transport
    assert t.effective_flow == "credit"


def test_ble_credit_notifications_not_status(ble_env) -> None:  # noqa: ANN001
    svc, p = ble_env("credit")
    seen: list[str] = []
    svc.on_status(lambda st: seen.append(st.message))
    svc.connect(BLE_DEV).result(5)
    svc.print_label(demo(), PrintOptions()).result(20)
    assert b"\x01\x04" not in svc.notifications()
    assert not any("error" in m.lower() or "cover" in m.lower() for m in seen)


def test_ble_credit_fallback_to_ack_after_2s(ble_env) -> None:  # noqa: ANN001
    svc, p = ble_env("credit", grant_every=0)                      # nunca concede créditos
    svc.connect(BLE_DEV).result(5)
    doc = demo()
    t0 = time.monotonic()
    svc.print_label(doc, PrintOptions()).result(30)
    el = time.monotonic() - t0
    w = data_writes(p)
    allf = [r for _d, r in p.writes]               # incluye las consultas ESC ! ?
    assert allf[:4] == [False] * 4 and all(allf[4:]) and len(allf) > 5
    assert 1.8 <= el < 20
    assert bytes(p.stream) == verified(svc, doc)
    assert svc._transport.effective_flow == "ack"
    # el resto de la conexión sigue en ack sin esperas
    t0 = time.monotonic()
    svc.print_label(doc, PrintOptions()).result(30)
    assert time.monotonic() - t0 < 1.9          # sin la espera de 2 s por crédito


def test_ble_credit_without_ff03_uses_ack(ble_env) -> None:  # noqa: ANN001
    svc, p = ble_env("credit", credit_char=False)
    svc.connect(BLE_DEV).result(5)
    svc.print_label(demo(), PrintOptions()).result(20)
    assert all(r for _d, r in data_writes(p))
    assert svc._transport.effective_flow == "ack"


def test_ble_none_mode(ble_env) -> None:  # noqa: ANN001
    svc, p = ble_env("none", grant_every=0)
    svc.connect(BLE_DEV).result(5)
    assert "experimental Bluetooth mode: none" in svc.status().message
    doc = demo()
    t0 = time.monotonic()
    svc.print_label(doc, PrintOptions()).result(20)
    assert time.monotonic() - t0 < 1.9
    assert not any(r for _d, r in data_writes(p))
    assert bytes(p.stream) == verified(svc, doc)


def test_ble_invalid_flow_defaults_to_ack(ble_env) -> None:  # noqa: ANN001
    svc, p = ble_env("turbo")
    svc.connect(BLE_DEV).result(5)
    svc.print_label(demo(), PrintOptions()).result(20)
    assert all(r for _d, r in data_writes(p))


def test_ble_on_notify_char_hook() -> None:
    t = ble.BleTransport(BLE_DEV, flow="credit")
    got: list = []
    delivered: list = []
    t.on_notify_char = lambda u, d: got.append((u, d))
    t.on_notify = delivered.append
    t._on_ble_notify(ble.CREDIT_CHAR, b"\x01\x04")
    t._on_ble_notify(ble.CREDIT_CHAR, b"\x02\xb6\x00")
    t._on_ble_notify(ble.norm_uuid("ff01"), b"\x00")
    assert [d for _u, d in got] == [b"\x01\x04", b"\x02\xb6\x00", b"\x00"]
    assert delivered == [b"\x02\xb6\x00", b"\x00"]                 # 01 NN no llega al parser
    assert t._credits == 4
    assert ble.parse_credit(b"\x01\x00") is None and ble.parse_credit(b"\x01\x04\x00") is None


def test_pt260_profile_description() -> None:
    assert PROFILES["pt260_tspl"].description == "PT-260 · TSPL — verified (USB; Bluetooth in ack mode)"
    from app.locales.es import MESSAGES
    assert PROFILES["pt260_tspl"].description in MESSAGES


# ======================================================== resincronización
BITMAP_RE = re.compile(rb"BITMAP (\d+),(\d+),(\d+),(\d+),0,")


def parse_stream(data: bytes) -> dict:
    m = BITMAP_RE.search(data)
    wb, rows = int(m[3]), int(m[4])
    after = data[m.end() + wb * rows:]
    return {"pre": data[:m.start()], "bitmap_len_ok": len(data) >= m.end() + wb * rows,
            "after": after, "prints": data.count(b"PRINT ")}


def _slow_mock(monkeypatch, chunk=64, delay=0.003):  # noqa: ANN001, ANN202
    orig = MockTransport._write_chunk

    async def slow(self, c):  # noqa: ANN001, ANN202
        if c != b"\x1b!?":
            await asyncio.sleep(delay)
        await orig(self, c)

    monkeypatch.setattr(MockTransport, "_write_chunk", slow)
    monkeypatch.setattr(MockTransport, "default_chunk_size", chunk)


def test_cancel_mid_bitmap_resyncs(svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    _slow_mock(monkeypatch)
    connect_mock(svc)
    t = svc._transport
    doc = demo()
    f = svc.print_label(doc, PrintOptions(copies=2))
    wait_until(lambda: len(t._buf) > 2000, 10, qt=False)          # dentro de los datos BITMAP
    svc.cancel()
    assert f.result(15) is None and svc.status().message == "Printing cancelled"
    data = next(jobs_dir.glob("*.bin")).read_bytes()
    full = verified(svc, doc, copies=2)
    hdr_end = full.index(b"BITMAP 0,0,50,240,0,") + len(b"BITMAP 0,0,50,240,0,")
    assert data[:hdr_end] == full[:hdr_end]
    body = data[hdr_end:]
    assert len(body) == 12000 + len(b"\r\nCLS\r\n")                # BITMAP completo exacto
    assert body.endswith(b"\r\nCLS\r\n") and b"PRINT" not in data
    sent_real = body[:12000]
    i = next(k for k in range(12000) if sent_real[k:] == b"\xff" * (12000 - k)) if sent_real.endswith(b"\xff") else 12000
    assert sent_real[:min(i, 1500)] == full[hdr_end:hdr_end + min(i, 1500)]   # lo enviado es real
    # el SIGUIENTE trabajo sale íntegro
    monkeypatch.setattr(MockTransport, "default_chunk_size", 4096)
    svc.print_label(doc, PrintOptions()).result(10)
    bins = sorted(jobs_dir.glob("*.bin"), key=lambda p: p.stat().st_mtime_ns)
    assert bins[-1].read_bytes() == verified(svc, doc)


def _gated_mock(monkeypatch, chunk, stop_at):  # noqa: ANN001, ANN202
    """Mock que se DETIENE (sin depender de la resolución del temporizador, ~15 ms en
    Windows) cuando el trabajo en curso alcanza `stop_at` bytes, hasta que el test
    libera la puerta; después escribe a toda velocidad."""
    orig = MockTransport._write_chunk
    gate = threading.Event()
    reached = threading.Event()

    async def gated(self, c):  # noqa: ANN001, ANN202
        if c != b"\x1b!?" and self._job_name is not None and len(self._buf) >= stop_at:
            reached.set()
            while not gate.is_set():
                await asyncio.sleep(0.001)
        await orig(self, c)

    monkeypatch.setattr(MockTransport, "_write_chunk", gated)
    monkeypatch.setattr(MockTransport, "default_chunk_size", chunk)
    return gate, reached


def test_cancel_mid_bitmap_header_completes_header(svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    doc = demo()
    setup_len = verified(svc, doc).index(b"BITMAP")
    gate, reached = _gated_mock(monkeypatch, chunk=5, stop_at=setup_len + 5)   # dentro de la cabecera
    connect_mock(svc)
    t = svc._transport
    f = svc.print_label(doc, PrintOptions())
    assert reached.wait(10)
    assert setup_len < len(t._buf) < setup_len + len(b"BITMAP 0,0,50,240,0,")
    svc.cancel()
    gate.set()
    assert f.result(30) is None and svc.status().message == "Printing cancelled"
    data = next(jobs_dir.glob("*.bin")).read_bytes()
    assert data.startswith(verified(svc, doc)[:setup_len] + b"BITMAP 0,0,50,240,0,")
    assert len(data) == setup_len + len(b"BITMAP 0,0,50,240,0,") + 12000 + len(b"\r\nCLS\r\n")
    assert data.endswith(b"\xff" * 100 + b"\r\nCLS\r\n") and b"PRINT" not in data


class _ScaledAsyncio:
    """Proxy de asyncio para app.backend.service que reduce los timeouts de wait_for
    (15 s -> 0,15 s) y así reproduce en poco tiempo un enlace lento."""

    def __init__(self, real, factor):  # noqa: ANN001
        self._real, self._factor = real, factor

    def __getattr__(self, name):  # noqa: ANN001, ANN204
        return getattr(self._real, name)

    def wait_for(self, aw, timeout):  # noqa: ANN001, ANN201
        return self._real.wait_for(aw, None if timeout is None else timeout * self._factor)


# Regresión de BUG-18 (corregido): enlace lento pero vivo -> el relleno termina.
def test_resync_completes_on_slow_link(svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    import app.backend.service as service_mod
    doc = demo()
    setup_len = verified(svc, doc).index(b"BITMAP")
    gate, reached = _gated_mock(monkeypatch, chunk=20, stop_at=setup_len + 40)
    connect_mock(svc)
    f = svc.print_label(doc, PrintOptions())
    assert reached.wait(10)
    # Enlace "lento pero vivo": 5 ms por trozo de 20 B (~16 ms en Windows por la resolución
    # del reloj). Límite mínimo escalado 15 s -> 1,5 s. Márgenes proporcionales:
    #  - un tramo (256 B = 13 trozos) tarda 65-210 ms  << 1,5 s (no vence por granularidad)
    #  - el relleno completo (~600 trozos) tarda 3-10 s >> 1,5 s (un único timeout global
    #    como el de antes de BUG-18 lo cortaría)
    orig = MockTransport._write_chunk

    async def slow(self, c):  # noqa: ANN001, ANN202
        await asyncio.sleep(0.005)
        await orig(self, c)
    monkeypatch.setattr(MockTransport, "_write_chunk", slow)
    monkeypatch.setattr(service_mod, "asyncio", _ScaledAsyncio(asyncio, 0.1))
    t0 = time.monotonic()
    svc.cancel()
    gate.set()
    f.result(60)
    assert time.monotonic() - t0 > 1.5            # el relleno duró más que un timeout mínimo
    data = next(jobs_dir.glob("*.bin")).read_bytes()
    st = parse_stream(data)
    assert st["bitmap_len_ok"] and st["after"] == b"\r\nCLS\r\n" and st["prints"] == 0


def _stall_resync(monkeypatch, svc, jobs_dir):  # noqa: ANN001, ANN202
    """Cancela a mitad del BITMAP y hace que el enlace se ATASQUE durante el relleno."""
    import app.backend.service as service_mod
    doc = demo()
    setup_len = verified(svc, doc).index(b"BITMAP")
    gate, reached = _gated_mock(monkeypatch, chunk=64, stop_at=setup_len + 2000)
    connect_mock(svc)
    t = svc._transport
    f = svc.print_label(doc, PrintOptions())
    assert reached.wait(10)
    stall = threading.Event()
    stall.set()
    orig = MockTransport._write_chunk
    state = {"n": 0}

    async def stalling(self, c):  # noqa: ANN001, ANN202
        state["n"] += 1
        if state["n"] > 20:                       # tras unos trozos de relleno, se atasca
            while stall.is_set():
                await asyncio.sleep(0.005)
        await orig(self, c)
    monkeypatch.setattr(MockTransport, "_write_chunk", stalling)
    monkeypatch.setattr(service_mod, "asyncio", _ScaledAsyncio(asyncio, 0.02))   # 15 s -> 0,3 s
    svc.cancel()
    gate.set()
    assert f.result(30) is None
    return doc, t, stall, orig


RESYNC_FAILED = ("Printing cancelled, but the printer may still be waiting for data. "
                 "Turn it off and on before printing again.")


def test_stalled_resync_marks_pending_and_next_job_flushes(svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    doc, t, stall, orig = _stall_resync(monkeypatch, svc, jobs_dir)
    assert svc.status().message == RESYNC_FAILED and svc.needs_resync()
    first = next(jobs_dir.glob("*.bin")).read_bytes()
    assert b"PRINT" not in first and not first.endswith(b"\r\nCLS\r\n")   # quedó a medias
    # el enlace se recupera: el siguiente trabajo reenvía el relleno pendiente y luego imprime
    stall.clear()
    monkeypatch.setattr(MockTransport, "_write_chunk", orig)
    t.loose_bytes.clear()
    svc.print_label(doc, PrintOptions()).result(30)
    assert not svc.needs_resync()
    pending = bytes(t.loose_bytes).replace(b"\x1b!?", b"")
    assert pending.endswith(b"\r\nCLS\r\n") and b"PRINT" not in pending
    # relleno total (primer .bin + pendiente) = BITMAP exacto + CLS
    st = parse_stream(first + pending)
    assert st["bitmap_len_ok"] and st["after"] == b"\r\nCLS\r\n" and st["prints"] == 0
    bins = sorted(jobs_dir.glob("*.bin"), key=lambda p: p.stat().st_mtime_ns)
    assert bins[-1].read_bytes() == verified(svc, doc)                       # íntegro


def test_stalled_resync_rejects_next_job_if_still_stuck(svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    doc, t, stall, orig = _stall_resync(monkeypatch, svc, jobs_dir)
    n_bins = len(list(jobs_dir.glob("*.bin")))
    with pytest.raises(PrinterError, match="Turn it off and on"):
        svc.print_label(doc, PrintOptions()).result(30)
    assert svc.needs_resync() and len(list(jobs_dir.glob("*.bin"))) == n_bins   # no imprimió
    stall.clear()


def test_pending_resync_flushed_on_reconnect(svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    doc, t, stall, orig = _stall_resync(monkeypatch, svc, jobs_dir)
    assert svc.needs_resync()
    stall.clear()
    monkeypatch.setattr(MockTransport, "_write_chunk", orig)
    svc.disconnect().result(5)
    connect_mock(svc)                                   # mismo dispositivo
    assert not svc.needs_resync()
    assert bytes(svc._transport.loose_bytes).replace(b"\x1b!?", b"").endswith(b"\r\nCLS\r\n")


def test_resync_timeout_formula() -> None:
    f = PrinterService.resync_timeout
    assert f(256, None) == 15.0                         # mínimo
    assert f(100_000, None) == pytest.approx(100_000 / 500 * 2 + 5)
    assert f(10_000, 100) == pytest.approx(10_000 / 100 * 2 + 5)
    assert f(10_000, 1e6) == 15.0


def test_resync_failed_message_translated() -> None:
    from app.locales.es import MESSAGES
    assert RESYNC_FAILED in MESSAGES


def test_cancel_mid_setup_only_cls(svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    _slow_mock(monkeypatch, chunk=4)
    connect_mock(svc)
    t = svc._transport
    f = svc.print_label(demo(), PrintOptions())
    wait_until(lambda: 8 <= len(t._buf) < 30, 10, qt=False)
    svc.cancel()
    f.result(15)
    data = next(jobs_dir.glob("*.bin")).read_bytes()
    assert data.endswith(b"\r\nCLS\r\n") and b"BITMAP" not in data and b"PRINT" not in data


def test_transport_error_mid_bitmap_resyncs(svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    connect_mock(svc)
    monkeypatch.setattr(MockTransport, "default_chunk_size", 256)
    orig = MockTransport._write_chunk
    state = {"n": 0, "fail": True}

    async def flaky(self, c):  # noqa: ANN001, ANN202
        if c != b"\x1b!?":
            state["n"] += 1
            if state["n"] == 10 and state["fail"]:
                state["fail"] = False
                raise TransportError("Error sending via Bluetooth: simulated")
        await orig(self, c)

    monkeypatch.setattr(MockTransport, "_write_chunk", flaky)
    with pytest.raises(PrinterError):
        svc.print_label(demo(), PrintOptions()).result(10)
    data = next(jobs_dir.glob("*.bin")).read_bytes()
    st = parse_stream(data)
    assert st["bitmap_len_ok"] and st["after"] == b"\r\nCLS\r\n" and st["prints"] == 0
    svc.print_label(demo(), PrintOptions()).result(10)
    bins = sorted(jobs_dir.glob("*.bin"), key=lambda p: p.stat().st_mtime_ns)
    assert bins[-1].read_bytes() == verified(svc, demo())


def test_cancel_between_packets_no_resync_needed(svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    """Si se cancela justo al terminar el BITMAP no se envía PRINT (y no hace falta relleno)."""
    from app.backend.protocols.tspl import TSPLEncoder
    enc = TSPLEncoder()
    pk = b"BITMAP 0,0,2,1,0,\xff\xff\r\n"
    assert enc.resync_bytes(pk, len(pk)) is None and enc.resync_bytes(pk, 0) is None
    assert enc.resync_bytes(pk, 3) == b"MAP 0,0,2,1,0,\xff\xff\r\nCLS\r\n"[: len(b"MAP 0,0,2,1,0,")] \
        + b"\xff\xff" + b"\r\nCLS\r\n"
    assert enc.resync_bytes(b"SIZE 50 mm,30 mm\r\n", 4) == b"\r\nCLS\r\n"


def test_escpos_resync(svc, monkeypatch, jobs_dir) -> None:  # noqa: ANN001
    from app.backend.protocols.escpos_raster import EscPosRasterEncoder, decode_raster
    enc = EscPosRasterEncoder()
    band = b"\x1dv0\x00" + (2).to_bytes(2, "little") + (3).to_bytes(2, "little") + b"\xaa" * 6
    assert enc.resync_bytes(band, 10) == b"\x00" * 4 + b"\x1b@"
    assert enc.resync_bytes(band, 3) == band[3:8] + b"\x00" * 6 + b"\x1b@"
    assert enc.resync_bytes(band, len(band)) is None
    # end-to-end con el perfil ESC/POS
    svc.set_profile("pt260_escpos")
    _slow_mock(monkeypatch, chunk=64)
    connect_mock(svc)
    t = svc._transport
    f = svc.print_label(demo(), PrintOptions())
    wait_until(lambda: len(t._buf) > 1500, 10, qt=False)
    svc.cancel()
    f.result(15)
    data = next(jobs_dir.glob("*.bin")).read_bytes()
    assert data.endswith(b"\x1b@")
    imgs = decode_raster(data)
    assert imgs and all(im.width == 400 for im in imgs)          # bloques completos
    assert b"\x1d\x0c" not in data                               # no se avanzó etiqueta


def test_progress_counts_written_chunk_before_cancel(svc, monkeypatch) -> None:  # noqa: ANN001
    _slow_mock(monkeypatch, chunk=64)
    prog: list[float] = []
    svc.on_status(lambda st: st.progress is not None and prog.append(st.progress))
    connect_mock(svc)
    t = svc._transport
    f = svc.print_label(demo(), PrintOptions())
    wait_until(lambda: len(t._buf) > 3000, 10, qt=False)
    svc.cancel()
    f.result(15)
    assert prog == sorted(prog)


# ============================================================ tools/ble_test.py
def test_ble_tool_imports_and_builds_document() -> None:
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "tools" / "ble_test.py"
    spec = importlib.util.spec_from_file_location("qa_ble_tool", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)                                  # no toca hardware al importar
    doc = mod.test_document("pt260_tspl", "ack", 50, 30)
    assert isinstance(doc, LabelDocument) and doc.elements
    with pytest.raises(SystemExit):
        sys_argv = sys.argv
        try:
            sys.argv = ["ble_test.py", "--flow", "nope"]
            mod.main()
        finally:
            sys.argv = sys_argv


# Regresión de BUG-17 (corregido)
def test_root_pytest_does_not_collect_tools() -> None:
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    r = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
                       cwd=root, capture_output=True, text=True, timeout=120)
    assert "ble_test.py" not in r.stdout and r.returncode == 0, r.stdout[-800:]
