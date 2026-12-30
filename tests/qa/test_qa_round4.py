"""QA (4ª ronda): cierre sin segfault (BUG-12), BUG-13, zoom manual y USB multiplataforma."""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from app.backend.api import ConnState, DeviceInfo, PrintOptions
from app.backend.service import PrinterError, PrinterService
from app.backend.transports import usb
from app.backend.transports.base import TransportError
from app.model.label import LabelDocument

from .conftest import wait_until

ROOT = Path(__file__).resolve().parents[2]
# El transporte Linux (/dev/usb/lp*) usa fcntl/select/pty: no existe en Windows.
unix_only = pytest.mark.skipif(sys.platform == "win32",
                               reason="transporte Linux lp: requiere fcntl/pty (POSIX)")
SCRIPTS = Path(__file__).with_name("scripts")
# Originales (antes de que el fixture autouse no_real_hardware los sustituya)
ORIG_SCAN_USB_ALL = usb.scan_usb_all
ORIG_MAKE_USB_TRANSPORT = usb.make_usb_transport


# ======================================================== BUG-12: cierre sin segfault
def _run(args: list[str], tmp_path: Path, qa_config: Path, i: int) -> tuple[subprocess.CompletedProcess, dict]:
    out = tmp_path / f"out{i}.json"
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PRINTLABEL_CONFIG": str(qa_config),
           "QA_SETTINGS": str(tmp_path / f"s{i}.ini"), "QA_SETTINGS_DIR": str(tmp_path / f"qs{i}"),
           "QA_OUT": str(out), "PYTHONPATH": str(ROOT), "PYTHONFAULTHANDLER": "1"}
    r = subprocess.run([sys.executable, *args], cwd=ROOT, env=env, capture_output=True,
                       text=True, timeout=60)
    data = json.loads(out.read_text("utf-8")) if out.exists() else {}
    return r, data


@pytest.mark.parametrize("mode", ["", "cleanup", "mock", "cleanup,mock", "sysexit",
                                  "fake", "fake,cleanup"])
def test_exit_after_copy_no_segfault(tmp_path, qa_config, mode) -> None:  # noqa: ANN001
    for i in range(3):
        r, data = _run([str(SCRIPTS / "copy_and_exit.py"), mode], tmp_path, qa_config, i)
        assert r.returncode == 0, (mode, i, r.returncode, r.stderr[-1500:])
        assert "Segmentation fault" not in r.stderr and "Fatal Python error" not in r.stderr
        assert data["has_custom"] and data["text"] == "Texto copiado QA"
        if "cleanup" in mode:
            # se conserva el texto plano para otras aplicaciones; se descarta el formato propio
            assert data["after_cleanup"] == {"has_custom": False, "text": "Texto copiado QA"}


def test_python_m_app_main_copy_and_quit(tmp_path, qa_config) -> None:  # noqa: ANN001
    for i in range(3):
        r, data = _run([str(SCRIPTS / "run_main_copy.py")], tmp_path, qa_config, i)
        assert r.returncode == 0, (i, r.returncode, r.stderr[-1500:])
        assert data["copied"] == "Text"
        # os._exit no debe perder los QSettings escritos durante la sesión
        inis = list((tmp_path / f"qs{i}").rglob("*.ini"))
        assert inis, "no se guardó ningún QSettings"
        txt = "\n".join(p.read_text("utf-8", "replace") for p in inis)
        assert "persistido" in txt
        assert "geometry" in txt                                # closeEvent guardó la ventana


def test_release_clipboard_in_process(qapp) -> None:  # noqa: ANN001
    from PySide6.QtCore import QByteArray, QMimeData
    from app.ui.lifecycle import install_exit_guard, release_clipboard
    md = QMimeData()
    md.setData("application/x-printlabel-elements", QByteArray(b"[]"))
    md.setText("hola")
    qapp.clipboard().setMimeData(md)
    release_clipboard(qapp)
    cur = qapp.clipboard().mimeData()
    assert cur.text() == "hola" and not cur.hasFormat("application/x-printlabel-elements")
    install_exit_guard()
    install_exit_guard()                     # idempotente
    release_clipboard(qapp)                  # sin QMimeData propio: no falla
    qapp.clipboard().clear()
    release_clipboard(qapp)


def test_copy_then_paste_still_works(window) -> None:  # noqa: ANN001
    from PySide6.QtGui import QAction
    q = window.add_qr()
    window.findChild(QAction, "actCopy").trigger()
    window.findChild(QAction, "actPaste").trigger()
    assert len(window.model.doc.elements) == 2 and window.model.doc.elements[1].data == q.data


# ===================================================== BUG-13 y zoom manual
def test_manual_zoom_survives_preset_and_size_change(window, qapp) -> None:  # noqa: ANN001
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QComboBox, QDoubleSpinBox
    window.findChild(QAction, "actZoomIn").trigger()
    z = window.view.zoom
    combo = window.findChild(QComboBox, "presetCombo")
    idx = next(i for i in range(combo.count()) if combo.itemText(i).strip().startswith("40 × 20"))
    combo.setCurrentIndex(idx)
    combo.activated.emit(idx)
    window.findChild(QDoubleSpinBox, "labelWidthSpin").setValue(45)
    wait_until(lambda: True, 0.1)
    assert not window.view.auto_fit and window.view.zoom == pytest.approx(z)


def test_auto_fit_still_refits_on_preset_change(window, qapp) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QComboBox
    assert window.view.auto_fit
    z = window.view.zoom
    combo = window.findChild(QComboBox, "presetCombo")
    idx = next(i for i in range(combo.count()) if "Continuo" in combo.itemText(i))   # 60 mm
    combo.setCurrentIndex(idx)
    combo.activated.emit(idx)
    wait_until(lambda: window.view.zoom < z - 1e-6, 2)
    assert window.view.auto_fit


def test_open_file_with_horizontal_line_shows_zero(window, tmp_path) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QDoubleSpinBox
    from app.model.label import ShapeElement
    p = tmp_path / "l.plabel"
    LabelDocument(elements=[ShapeElement(shape="line", width_mm=40, height_mm=0)]).save(p)
    assert window.load_path(str(p))
    el = window.model.doc.elements[0]
    window.scene.select_ids([el.id])
    assert window.findChild(QDoubleSpinBox, "geomH").value() == 0.0
    window.findChild(QDoubleSpinBox, "geomY").setValue(7.0)
    assert el.y_mm == 7.0 and el.height_mm == 0


# ======================================================== USB multiplataforma
def test_platform_modules_import() -> None:
    importlib.import_module("app.backend.transports.win_spooler")
    if sys.platform != "win32":                    # linux_lp importa fcntl (solo POSIX)
        importlib.import_module("app.backend.transports.linux_lp")


def test_udev_rules_file() -> None:
    txt = (ROOT / "packaging" / "linux" / "99-titulusprint.rules").read_text("utf-8")
    rules = [ln for ln in txt.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    usb_rule = [r for r in rules if 'SUBSYSTEM=="usb"' in r]
    misc_rule = [r for r in rules if 'SUBSYSTEM=="usbmisc"' in r]
    assert usb_rule and misc_rule
    for r in usb_rule + misc_rule:
        assert '"0483"' in r and '"5720"' in r
        assert "MODE=" in r or "uaccess" in r
    assert 'ATTR{idVendor}=="0483"' in usb_rule[0]
    assert 'ATTRS{idVendor}=="0483"' in misc_rule[0]     # usbmisc mira al padre (ATTRS)


def test_mac_path_uses_pyusb(monkeypatch) -> None:  # noqa: ANN001
    calls = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(usb, "scan_usb_printers",
                        lambda *a: calls.append(("pyusb", a)) or [DeviceInfo("usb", "usb:0483:5720:1:2", "PT260 (USB)")])
    monkeypatch.setattr(usb, "scan_serial_ports", lambda: calls.append(("serial", ())) or [])
    devs = ORIG_SCAN_USB_ALL()
    assert [c[0] for c in calls] == ["pyusb", "serial"] and calls[0][1] == ()
    assert devs[0].address == "usb:0483:5720:1:2"
    t = ORIG_MAKE_USB_TRANSPORT(devs[0])
    assert isinstance(t, usb.UsbPrinterTransport) and t.supports_status


@pytest.mark.parametrize("addr,cls", [
    ("usb:0483:5720:1:2", "UsbPrinterTransport"), ("winspool:PT-260", "WinSpoolerTransport"),
    pytest.param("/dev/usb/lp0", "LinuxLpTransport", marks=unix_only),
    ("/dev/cu.usbserial-1", "SerialTransport"),
    ("COM3", "SerialTransport"),
])
def test_make_usb_transport_by_prefix(addr, cls) -> None:  # noqa: ANN001
    t = ORIG_MAKE_USB_TRANSPORT(DeviceInfo("usb", addr, "x"))
    assert type(t).__name__ == cls


def test_libusb_backend_order(monkeypatch, tmp_path) -> None:  # noqa: ANN001
    """libusb_package -> sys._MEIPASS -> find_library -> rutas."""
    import usb.backend.libusb1 as libusb1
    tried: list[str] = []
    monkeypatch.setattr(libusb1, "get_backend",
                        lambda find_library=None: tried.append(find_library("usb-1.0") if find_library
                                                               else "default") or None)
    fake_pkg = types.ModuleType("libusb_package")
    fake_pkg.get_libusb1_backend = lambda: None
    monkeypatch.setitem(sys.modules, "libusb_package", fake_pkg)
    (tmp_path / "libusb_package").mkdir()
    frozen = tmp_path / "libusb_package" / "libusb-1.0.dylib"
    frozen.write_bytes(b"")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    import ctypes.util
    monkeypatch.setattr(ctypes.util, "find_library", lambda n: "/x/found/libusb-1.0.dylib")
    usb.libusb_backend.cache_clear()
    try:
        assert usb.libusb_backend() is None
    finally:
        usb.libusb_backend.cache_clear()
    assert tried[0] == str(frozen)
    assert tried[1] == "/x/found/libusb-1.0.dylib"
    assert tried[-1] == "default"
    # libusb_package con backend: se usa directamente
    sentinel = object()
    fake_pkg.get_libusb1_backend = lambda: sentinel
    tried.clear()
    try:
        assert usb.libusb_backend() is sentinel and tried == []
    finally:
        usb.libusb_backend.cache_clear()


# ----------------------------------------------------------------- Windows
class FakeWin32Print(types.ModuleType):
    PRINTER_ENUM_LOCAL = 2
    PRINTER_ENUM_CONNECTIONS = 4

    def __init__(self, printers) -> None:  # noqa: ANN001
        super().__init__("win32print")
        self.printers = printers
        self.docs: list[dict] = []
        self.handles: list[str] = []
        self.closed: list[str] = []
        self._cur: dict | None = None

    def EnumPrinters(self, flags, name, level):  # noqa: ANN001, ANN201, N802
        assert flags == 6 and level == 2
        return [dict(p) for p in self.printers]

    def OpenPrinter(self, name):  # noqa: ANN001, ANN201, N802
        if name not in [p["pPrinterName"] for p in self.printers]:
            raise OSError("impresora no encontrada")
        self.handles.append(name)
        return f"H:{name}"

    def StartDocPrinter(self, h, level, info):  # noqa: ANN001, ANN201, N802
        assert level == 1 and info[2] == "RAW"
        self._cur = {"h": h, "data": bytearray(), "pages": 0, "ended": False}
        self.docs.append(self._cur)
        return len(self.docs)

    def StartPagePrinter(self, h):  # noqa: ANN001, ANN201, N802
        self._cur["pages"] += 1

    def WritePrinter(self, h, data):  # noqa: ANN001, ANN201, N802
        self._cur["data"] += data
        return len(data)

    def EndPagePrinter(self, h):  # noqa: ANN001, ANN201, N802
        pass

    def EndDocPrinter(self, h):  # noqa: ANN001, ANN201, N802
        self._cur["ended"] = True

    def ClosePrinter(self, h):  # noqa: ANN001, ANN201, N802
        self.closed.append(h)


PRINTERS = [
    {"pPrinterName": "PT-260", "pPortName": "USB001", "pDriverName": "Generic / Text Only"},
    {"pPrinterName": "GEZHI Label", "pPortName": "COM5", "pDriverName": "x"},
    {"pPrinterName": "Microsoft Print to PDF", "pPortName": "PORTPROMPT:", "pDriverName": "PDF"},
    {"pPrinterName": "Fax", "pPortName": "SHRFAX:", "pDriverName": "Fax"},
    {"pPrinterName": "Oficina", "pPortName": "IP_10.0.0.5", "pDriverName": "PT260 driver"},
]


@pytest.fixture
def win32(monkeypatch):  # noqa: ANN001, ANN201
    fake = FakeWin32Print(PRINTERS)
    monkeypatch.setitem(sys.modules, "win32print", fake)
    return fake


def test_win_scan_filters(win32, monkeypatch) -> None:  # noqa: ANN001
    calls = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(usb, "scan_usb_printers", lambda *a: calls.append(a) or [])
    monkeypatch.setattr(usb, "scan_serial_ports", lambda: [])
    devs = ORIG_SCAN_USB_ALL()
    names = sorted(d.address for d in devs)
    assert names == ["winspool:GEZHI Label", "winspool:Oficina", "winspool:PT-260"]
    assert all(d.transport == "usb" for d in devs)
    assert calls == [(True,)]                      # pyusb solo para los que libusb abre


def test_win_scan_without_pywin32_does_not_break(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setitem(sys.modules, "win32print", None)     # ImportError
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(usb, "scan_usb_printers", lambda *a: [])
    monkeypatch.setattr(usb, "scan_serial_ports", lambda: [DeviceInfo("usb", "COM3", "COM3 (serie)")])
    assert [d.address for d in ORIG_SCAN_USB_ALL()] == ["COM3"]


def _service_with(monkeypatch, tmp_path, transport_factory):  # noqa: ANN001, ANN202
    monkeypatch.setattr(usb, "make_usb_transport", transport_factory)
    return PrinterService(config_path=tmp_path / "c.json", jobs_dir=tmp_path / "jobs")


def test_win_spooler_end_to_end_no_status(win32, monkeypatch, tmp_path) -> None:  # noqa: ANN001
    s = _service_with(monkeypatch, tmp_path, ORIG_MAKE_USB_TRANSPORT)
    try:
        dev = DeviceInfo("usb", "winspool:PT-260", "PT-260 (Windows, USB001)")
        s.connect(dev).result(5)
        assert s.status().state == ConnState.CONNECTED
        s.print_label(LabelDocument(name="w"), PrintOptions(copies=2, density=9)).result(10)
        s.print_batch([LabelDocument(), LabelDocument()], PrintOptions()).result(10)
        docs = win32.docs
        assert len(docs) == 3 and all(d["ended"] and d["pages"] == 1 for d in docs)
        assert all(b"\x1b!?" not in bytes(d["data"]) for d in docs)   # no consulta estado
        d0 = bytes(docs[0]["data"])
        assert d0.startswith(b"SIZE 50 mm,30 mm\r\nGAP 3 mm,0 mm\r\nDIRECTION 1,0\r\nDENSITY 9\r\nCLS\r\n")
        assert d0.endswith(b"PRINT 1,2\r\n")
        prefix = b"BITMAP 0,0,50,240,0,"
        i = d0.index(prefix) + len(prefix)
        assert d0[i:i + 12000] == s.render(LabelDocument()).tobytes()
        s.disconnect().result(5)
        assert win32.closed == ["H:PT-260"]
    finally:
        s.shutdown()


def test_win_spooler_open_unknown_printer(win32, monkeypatch, tmp_path) -> None:  # noqa: ANN001
    s = _service_with(monkeypatch, tmp_path, ORIG_MAKE_USB_TRANSPORT)
    try:
        with pytest.raises(PrinterError, match="Nada"):
            s.connect(DeviceInfo("usb", "winspool:Nada", "Nada")).result(5)
    finally:
        s.shutdown()


def test_win_spooler_short_write_is_error(win32, monkeypatch, tmp_path) -> None:  # noqa: ANN001
    win32.WritePrinter = lambda h, data: len(data) // 2
    s = _service_with(monkeypatch, tmp_path, ORIG_MAKE_USB_TRANSPORT)
    try:
        s.connect(DeviceInfo("usb", "winspool:PT-260", "PT-260")).result(5)
        with pytest.raises(PrinterError, match="spooler"):
            s.print_label(LabelDocument(), PrintOptions()).result(10)
        assert all(d["ended"] for d in win32.docs)             # el documento se cierra igual
    finally:
        s.shutdown()


def test_win_spooler_missing_pywin32_message(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setitem(sys.modules, "win32print", None)
    from app.backend.transports.win_spooler import WinSpoolerTransport
    t = WinSpoolerTransport(DeviceInfo("usb", "winspool:PT-260", "x"))
    with pytest.raises(TransportError, match="pywin32"):
        asyncio.run(t.open())


# ------------------------------------------------------------------- Linux
@pytest.fixture
def fake_lp(tmp_path, monkeypatch):  # noqa: ANN001, ANN201
    """/dev/usb/lp0 falso (pty en modo raw) + sysfs falso con ieee1284_id e ids USB."""
    if sys.platform == "win32":
        pytest.skip("pty/fcntl no existen en Windows")
    import tty
    import app.backend.transports.linux_lp as lp
    master, slave = os.openpty()
    tty.setraw(slave)
    slave_path = os.ttyname(slave)
    devdir = tmp_path / "dev" / "usb"
    devdir.mkdir(parents=True)
    node = devdir / "lp0"
    node.symlink_to(slave_path)
    sysfs = tmp_path / "sys" / "class" / "usbmisc"
    usbdev = tmp_path / "sys" / "devices" / "usb1" / "1-1"
    (usbdev / "1-1:1.0").mkdir(parents=True)
    (usbdev / "idVendor").write_text("0483\n", encoding="utf-8", newline="")
    (usbdev / "idProduct").write_text("5720\n", encoding="utf-8", newline="")
    (usbdev / "1-1:1.0" / "ieee1284_id").write_text("MFG:GEZHI;CMD:TSC/ESC/POS;MDL:PT260;\n", encoding="utf-8", newline="")
    (sysfs / "lp0").mkdir(parents=True)
    (sysfs / "lp0" / "device").symlink_to(usbdev / "1-1:1.0")
    monkeypatch.setattr(lp, "LP_GLOB", str(devdir / "lp*"))
    monkeypatch.setattr(lp, "SYS_USBMISC", sysfs)
    yield types.SimpleNamespace(master=master, slave=slave, node=str(node), lp=lp)
    for fd in (master, slave):
        try:
            os.close(fd)
        except OSError:
            pass


@unix_only
def test_linux_scan_names_and_dedupe(fake_lp, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(usb, "scan_usb_printers", lambda *a: [
        DeviceInfo("usb", "usb:0483:5720:1:5", "PT260 (USB)"),     # mismo VID/PID -> duplicado
        DeviceInfo("usb", "usb:1234:0001:1:6", "Otra (USB)")])
    monkeypatch.setattr(usb, "scan_serial_ports", lambda: [])
    devs = ORIG_SCAN_USB_ALL()
    assert [d.address for d in devs] == [fake_lp.node, "usb:1234:0001:1:6"]
    assert devs[0].name == "PT260 (USB)"
    assert fake_lp.lp.lp_vid_pids() == {(0x0483, 0x5720)}


@unix_only
def test_linux_scan_no_permission_flagged(fake_lp, tmp_path, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(os, "access", lambda p, m: False)
    devs = fake_lp.lp.scan_lp_devices()
    assert devs[0].name.endswith("— no permission")


@unix_only
def test_linux_lp_open_permission_error_mentions_udev(tmp_path) -> None:  # noqa: ANN001
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("como root chmod 0 no impide abrir el archivo")
    from app.backend.transports.linux_lp import LinuxLpTransport
    node = tmp_path / "lp9"
    node.write_bytes(b"")
    node.chmod(0)
    t = LinuxLpTransport(DeviceInfo("usb", str(node), "x"))
    try:
        with pytest.raises(TransportError) as ei:
            asyncio.run(t.open())
    finally:
        node.chmod(0o600)
    msg = str(ei.value)
    assert "No permission" in msg and "99-titulusprint.rules" in msg and "udev" in msg


@unix_only
def test_linux_lp_missing_node(tmp_path) -> None:  # noqa: ANN001
    from app.backend.transports.linux_lp import LinuxLpTransport
    t = LinuxLpTransport(DeviceInfo("usb", str(tmp_path / "nope"), "x"))
    with pytest.raises(TransportError, match="Could not open"):
        asyncio.run(t.open())


class _PrinterSim(threading.Thread):
    """Extremo 'impresora' del pty: acumula bytes y responde a ESC ! ?."""

    def __init__(self, fd: int, reply: bytes = b"\x00") -> None:
        super().__init__(daemon=True)
        self.fd, self.reply, self.buf, self.stop = fd, reply, bytearray(), threading.Event()
        self.queries = 0

    def run(self) -> None:
        import select
        while not self.stop.is_set():
            r, _, _ = select.select([self.fd], [], [], 0.05)
            if not r:
                continue
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                return
            self.buf += data
            while b"\x1b!?" in self.buf:
                i = self.buf.index(b"\x1b!?")
                del self.buf[i:i + 3]
                self.queries += 1
                os.write(self.fd, self.reply)


def _lp_factory(node: str):  # noqa: ANN202
    from app.backend.transports.linux_lp import LinuxLpTransport

    def make(dev, baudrate=115200):  # noqa: ANN001, ANN202
        return LinuxLpTransport(DeviceInfo("usb", node, dev.name))
    return make


@unix_only
def test_linux_lp_end_to_end_with_status(fake_lp, monkeypatch, tmp_path) -> None:  # noqa: ANN001
    sim = _PrinterSim(fake_lp.master)
    sim.start()
    s = _service_with(monkeypatch, tmp_path, _lp_factory(fake_lp.node))
    try:
        s.connect(DeviceInfo("usb", "/dev/usb/lp0", "PT260 (USB)")).result(5)
        doc = LabelDocument(name="lp")
        s.print_label(doc, PrintOptions(copies=3)).result(10)
        wait_until(lambda: sim.buf.endswith(b"PRINT 1,3\r\n"), 5, qt=False)
        data = bytes(sim.buf)
        assert data.startswith(b"SIZE 50 mm,30 mm\r\nGAP 3 mm,0 mm\r\nDIRECTION 1,0\r\n")
        prefix = b"BITMAP 0,0,50,240,0,"
        i = data.index(prefix) + len(prefix)
        assert data[i:i + 12000] == s.render(doc).tobytes()
        assert sim.queries >= 1
        # tapa abierta: el estado llega por select() y bloquea
        sim.reply = b"\x01"
        with pytest.raises(PrinterError, match="Cover open"):
            s.print_label(doc, PrintOptions()).result(10)
        s.disconnect().result(5)
    finally:
        sim.stop.set()
        s.shutdown()


@unix_only
def test_linux_lp_no_reply_does_not_hang(fake_lp, monkeypatch, tmp_path) -> None:  # noqa: ANN001
    """Si la impresora no contesta a ESC ! ?, se imprime igual (timeout de estado)."""
    got = bytearray()
    stop = threading.Event()

    def drain() -> None:
        import select
        while not stop.is_set():
            r, _, _ = select.select([fake_lp.master], [], [], 0.05)
            if r:
                got.extend(os.read(fake_lp.master, 65536))
    th = threading.Thread(target=drain, daemon=True)
    th.start()
    s = _service_with(monkeypatch, tmp_path, _lp_factory(fake_lp.node))
    try:
        s.connect(DeviceInfo("usb", "/dev/usb/lp0", "PT260 (USB)")).result(5)
        s.print_label(LabelDocument(), PrintOptions()).result(10)
        try:
            wait_until(lambda: b"PRINT 1,1\r\n" in got, 5, qt=False)
        except AssertionError:
            raise AssertionError(f"recibido {len(got)} bytes: {bytes(got[:60])!r} ... {bytes(got[-30:])!r}")
    finally:
        stop.set()
        s.shutdown()


def test_supports_status_default_true() -> None:
    from app.backend.transports.base import Transport
    from app.backend.transports.mock import MockTransport
    assert Transport.supports_status is True and MockTransport.supports_status is True
