"""Transportes USB: clase impresora vía pyusb/libusb (PT-260) y puertos serie (pyserial).

La PT-260 se presenta como USB Printer Class (7/1/2), VID 0x0483 PID 0x5720,
interfaz 0, Bulk OUT 0x01 / Bulk IN 0x81. No crea puerto serie en macOS.

Selección por plataforma (scan_usb_all / make_usb_transport):
- macOS:   pyusb + libusb (camino por defecto, verificado) + puertos serie.
- Windows: spooler de Windows en RAW (win_spooler.py; usbprint.sys reclama la clase
           impresora y pyusb no puede abrirla) + pyusb solo para dispositivos que
           libusb pueda abrir (driver WinUSB instalado con Zadig) + puertos COM.
- Linux:   /dev/usb/lp* del driver usblp (linux_lp.py) + pyusb para las impresoras
           que no tengan nodo lp (detach_kernel_driver) + puertos serie.

Direcciones (DeviceInfo.address):
- "usb:VVVV:PPPP:BUS:ADDR"  -> UsbPrinterTransport (pyusb)
- "winspool:<impresora>"    -> WinSpoolerTransport (Windows)
- "/dev/usb/lpN"            -> LinuxLpTransport (Linux)
- "/dev/cu.xxx" o "COM3"    -> SerialTransport (pyserial)

libusb (para pyusb) se busca en este orden (ver libusb_backend()):
1. paquete `libusb-package` (trae libusb-1.0 para mac/win/linux);
2. binario junto al ejecutable congelado (sys._MEIPASS);
3. ctypes.util.find_library("usb-1.0");
4. rutas típicas de Homebrew / distros.

PyInstaller: incluir el binario de libusb-package con
    --collect-binaries libusb_package      (o --collect-all libusb_package)
que coloca libusb_package/libusb-1.0.dylib | libusb-1.0.dll | libusb-1.0.so en el
bundle. Alternativa: copiar ese binario a la raíz del bundle (--add-binary
"<ruta>/libusb-1.0.dylib:."), que se encuentra vía sys._MEIPASS.
"""
from __future__ import annotations

import asyncio
import contextlib
import ctypes.util
import logging
import sys
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.i18n import tr
from app.backend.api import DeviceInfo
from app.backend.transports.base import Transport, TransportError

log = logging.getLogger(__name__)

PT260_VID, PT260_PID = 0x0483, 0x5720
KNOWN_PRINTERS = {(PT260_VID, PT260_PID): "PT260"}
USB_CLASS_PRINTER = 7
USB_CHUNK = 4096
SKIP_SERIAL = ("bluetooth-incoming-port", "debug-console", "wlan-debug")

_LIBUSB_NAMES = ("libusb-1.0.dylib", "libusb-1.0.dll", "libusb-1.0.so", "libusb-1.0.so.0")
_LIBUSB_CANDIDATES = (
    "/opt/homebrew/lib/libusb-1.0.dylib",
    "/usr/local/lib/libusb-1.0.dylib",
    "/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0",
    "/usr/lib/aarch64-linux-gnu/libusb-1.0.so.0",
)


def _frozen_libusb_paths() -> list[str]:
    """Binarios de libusb dentro de un ejecutable PyInstaller (sys._MEIPASS)."""
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return []
    out = []
    for sub in ("libusb_package", ""):
        for name in _LIBUSB_NAMES:
            p = Path(base) / sub / name
            if p.exists():
                out.append(str(p))
    return out


@lru_cache(maxsize=1)
def libusb_backend() -> Any | None:
    """Backend libusb1 de pyusb (None si no hay libusb). Orden en el docstring del módulo."""
    try:
        import usb.backend.libusb1 as libusb1
    except ImportError:
        return None
    try:
        import libusb_package
        be = libusb_package.get_libusb1_backend()
        if be is not None:
            log.debug("libusb desde libusb-package")
            return be
    except Exception as e:  # noqa: BLE001 - paquete ausente o binario no cargable
        log.debug("libusb-package no disponible: %s", e)
    paths = _frozen_libusb_paths()
    paths += [p for p in (ctypes.util.find_library("usb-1.0"),) if p]
    paths += [p for p in _LIBUSB_CANDIDATES if Path(p).exists()]
    for p in paths:
        be = libusb1.get_backend(find_library=lambda _n, p=p: p)
        if be is not None:
            log.debug("libusb desde %s", p)
            return be
    return libusb1.get_backend()


def parse_device_id(raw: bytes) -> dict[str, str]:
    """Parsea un IEEE 1284 Device ID ('KEY:VAL;...'), con o sin los 2 bytes de longitud."""
    if len(raw) >= 2 and int.from_bytes(raw[:2], "big") == len(raw):
        raw = raw[2:]
    elif len(raw) >= 2 and raw[0] < 0x20:
        raw = raw[2:]
    text = raw.decode("latin-1", "replace")
    out: dict[str, str] = {}
    for part in text.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().upper()] = v.strip()
    return out


def _is_printer(dev: Any) -> int | None:
    """Número de interfaz de clase impresora (o None)."""
    try:
        for cfg in dev:
            for intf in cfg:
                if intf.bInterfaceClass == USB_CLASS_PRINTER:
                    return int(intf.bInterfaceNumber)
    except Exception:  # noqa: BLE001
        pass
    if (dev.idVendor, dev.idProduct) in KNOWN_PRINTERS:
        return 0
    return None


def read_device_id(dev: Any, interface: int = 0) -> dict[str, str]:
    """GET_DEVICE_ID de la clase impresora (ctrl 0xA1, req 0)."""
    try:
        raw = bytes(dev.ctrl_transfer(0xA1, 0, 0, interface << 8, 1024, timeout=1000))
        return parse_device_id(raw)
    except Exception as e:  # noqa: BLE001
        log.debug("GET_DEVICE_ID failed: %s", e)
        return {}


def experimental_suffix(info: dict[str, str]) -> str:
    """" — experimental" si el Device ID apunta a un perfil no verificado."""
    from app.backend.protocols.registry import PROFILES, detect_profile
    name = detect_profile(info)
    if name and not PROFILES[name].verified:
        return tr(" — experimental")
    return ""


def _usb_name(dev: Any, interface: int) -> str:
    info = read_device_id(dev, interface)
    model = info.get("MODEL") or info.get("MDL")
    if model:
        return f"{model} (USB)" + experimental_suffix(info)
    if (dev.idVendor, dev.idProduct) in KNOWN_PRINTERS:
        return f"{KNOWN_PRINTERS[(dev.idVendor, dev.idProduct)]} (USB)"
    try:
        import usb.util
        prod = usb.util.get_string(dev, dev.iProduct)
        if prod:
            return f"{prod} (USB)"
    except Exception:  # noqa: BLE001
        pass
    return tr("USB printer {id}", id=f"{dev.idVendor:04x}:{dev.idProduct:04x}")


def usb_address(dev: Any) -> str:
    return f"usb:{dev.idVendor:04x}:{dev.idProduct:04x}:{dev.bus}:{dev.address}"


def scan_usb_printers(require_open: bool = False) -> list[DeviceInfo]:
    """Dispositivos USB clase impresora o VID/PID conocidos (síncrono).

    require_open=True: solo los que libusb puede abrir (GET_DEVICE_ID responde);
    en Windows descarta los que tiene usbprint.sys.
    """
    be = libusb_backend()
    if be is None:
        log.info("libusb unavailable: skipping direct USB printers")
        return []
    import usb.core
    out: list[DeviceInfo] = []
    try:
        devices = list(usb.core.find(find_all=True, backend=be))
    except Exception as e:  # noqa: BLE001
        log.warning("USB enumeration error: %s", e)
        return []
    for dev in devices:
        intf = _is_printer(dev)
        if intf is None:
            continue
        if require_open and not read_device_id(dev, intf):
            continue
        out.append(DeviceInfo("usb", usb_address(dev), _usb_name(dev, intf)))
    return out


def scan_serial_ports() -> list[DeviceInfo]:
    """Puertos serie (excluye los internos de macOS)."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    out: list[DeviceInfo] = []
    for p in list_ports.comports():
        if any(s in p.device.lower() for s in SKIP_SERIAL):
            continue
        if sys.platform == "darwin" and p.device.startswith("/dev/tty."):
            continue  # en macOS se usa /dev/cu.*
        desc = p.product or (p.description if p.description != "n/a" else "") or p.device
        out.append(DeviceInfo("usb", p.device, tr("{name} (serial)", name=desc)))
    return out


def _safe_scan(fn: Any, *args: Any) -> list[DeviceInfo]:
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001 - un método de escaneo no tumba los demás
        log.warning("Scan %s failed: %s", getattr(fn, "__name__", fn), e)
        return []


def _dedupe_against_lp(direct: list[DeviceInfo]) -> list[DeviceInfo]:
    """Quita de pyusb lo que ya tiene nodo /dev/usb/lp*.

    Por (bus, dirección) cuando sysfs lo da; si no, por VID/PID solo si no hay más
    dispositivos pyusb con ese VID/PID que nodos lp (si hay más, se conservan todos).
    """
    from app.backend.transports.linux_lp import lp_bus_addrs, lp_node_count_by_ids
    taken_ba = lp_bus_addrs()
    lp_counts = lp_node_count_by_ids()

    def parts(d: DeviceInfo) -> tuple[tuple[int, int], tuple[int, int]]:
        _, v, p, b, a = d.address.split(":")
        return (int(v, 16), int(p, 16)), (int(b), int(a))

    if taken_ba:
        return [d for d in direct if parts(d)[1] not in taken_ba]
    direct_counts: dict[tuple[int, int], int] = {}
    for d in direct:
        direct_counts[parts(d)[0]] = direct_counts.get(parts(d)[0], 0) + 1
    return [d for d in direct
            if not (parts(d)[0] in lp_counts
                    and direct_counts[parts(d)[0]] <= lp_counts[parts(d)[0]])]


def scan_usb_all(win_printers: list[str] | None = None,
                 show_all_printers: bool = False) -> list[DeviceInfo]:
    """Impresoras USB según la plataforma + puertos serie (ver docstring del módulo).

    win_printers / show_all_printers: config de Windows (ver scan_win_printers).
    """
    if sys.platform == "win32":
        from app.backend.transports.win_spooler import scan_win_printers
        return (_safe_scan(scan_win_printers, win_printers, show_all_printers)
                + _safe_scan(scan_usb_printers, True) + _safe_scan(scan_serial_ports))
    if sys.platform.startswith("linux"):
        from app.backend.transports.linux_lp import scan_lp_devices
        lp = _safe_scan(scan_lp_devices)
        direct = _safe_scan(scan_usb_printers)
        try:
            direct = _dedupe_against_lp(direct)
        except Exception as e:  # noqa: BLE001
            log.warning("USB/lp dedupe failed: %s", e)
        return lp + direct + _safe_scan(scan_serial_ports)
    return _safe_scan(scan_usb_printers) + _safe_scan(scan_serial_ports)


def make_usb_transport(device: DeviceInfo, baudrate: int = 115200) -> Transport:
    """Crea el transporte adecuado según el formato de la dirección."""
    addr = device.address
    if addr.startswith("usb:"):
        return UsbPrinterTransport(device)
    if addr.startswith("winspool:"):
        from app.backend.transports.win_spooler import WinSpoolerTransport
        return WinSpoolerTransport(device)
    if addr.startswith("/dev/usb/lp"):
        from app.backend.transports.linux_lp import LinuxLpTransport
        return LinuxLpTransport(device)
    return SerialTransport(device, baudrate=baudrate)


class _ReaderThread(threading.Thread):
    """Hilo que llama a read_fn() en bucle y entrega lo leído al transporte."""

    def __init__(self, transport: Transport, read_fn: Any, name: str) -> None:
        super().__init__(name=name, daemon=True)
        self.transport = transport
        self.read_fn = read_fn
        self.stop = threading.Event()

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                data = self.read_fn()
            except Exception as e:  # noqa: BLE001
                if not self.stop.is_set():
                    log.warning("Read interrupted: %s", e)
                    self.transport._disconnected_threadsafe()
                return
            if data:
                self.transport._deliver_threadsafe(bytes(data))


class UsbPrinterTransport(Transport):
    """USB Printer Class con pyusb: bulk OUT para datos, bulk IN para respuestas."""

    kind = "usb"
    default_chunk_size = USB_CHUNK

    def __init__(self, device: DeviceInfo, write_timeout_ms: int = 10000) -> None:
        super().__init__(device)
        self.write_timeout_ms = write_timeout_ms
        self._dev: Any = None
        self._ep_out: Any = None
        self._ep_in: Any = None
        self._intf = 0
        self._reader: _ReaderThread | None = None

    @property
    def is_open(self) -> bool:
        return self._dev is not None

    def _find(self) -> Any:
        import usb.core
        be = libusb_backend()
        if be is None:
            raise TransportError(tr("libusb is not available (install the libusb-package Python package)"))
        try:
            _, vid, pid, bus, addr = self.device.address.split(":")
            vid_i, pid_i = int(vid, 16), int(pid, 16)
        except ValueError as e:
            raise TransportError(tr("Invalid USB address: {address}", address=self.device.address)) from e
        devs = list(usb.core.find(find_all=True, idVendor=vid_i, idProduct=pid_i, backend=be))
        for d in devs:
            if str(d.bus) == bus and str(d.address) == addr:
                return d
        if devs:  # la dirección cambia al reconectar el cable
            return devs[0]
        raise TransportError(tr("USB printer not found (is it connected and switched on?)"))

    @staticmethod
    def _access_hint() -> str:
        if sys.platform.startswith("linux"):
            return " " + tr("(install packaging/linux/99-titulusprint.rules in /etc/udev/rules.d/)")
        if sys.platform == "win32":
            return " " + tr("(on Windows use the installed printer or install WinUSB with Zadig)")
        return ""

    def _open_sync(self) -> None:
        import usb.core
        import usb.util
        dev = self._find()
        self._intf = _is_printer(dev) or 0
        try:
            self._claim(dev)
        except usb.core.USBError as e:
            raise TransportError(tr("No access to the USB printer: {error}", error=e) + self._access_hint()) from e

    def _claim(self, dev: Any) -> None:
        import usb.core
        import usb.util
        with contextlib.suppress(NotImplementedError, usb.core.USBError):
            if dev.is_kernel_driver_active(self._intf):
                dev.detach_kernel_driver(self._intf)
        try:
            cfg = dev.get_active_configuration()
        except usb.core.USBError:
            dev.set_configuration()
            cfg = dev.get_active_configuration()
        intf = cfg[(self._intf, 0)]
        try:
            usb.util.claim_interface(dev, self._intf)
        except usb.core.USBError as e:
            raise TransportError(tr("Could not claim the USB interface (is another program using it?): {error}", error=e)) from e
        d = usb.util.ENDPOINT_OUT
        self._ep_out = usb.util.find_descriptor(
            intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == d
            and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK)
        self._ep_in = usb.util.find_descriptor(
            intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress)
            == usb.util.ENDPOINT_IN
            and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK)
        if self._ep_out is None:
            usb.util.release_interface(dev, self._intf)
            raise TransportError(tr("The USB printer has no output endpoint"))
        self._dev = dev

    def device_id(self) -> dict[str, str]:
        return read_device_id(self._dev, self._intf) if self._dev is not None else {}

    def _read_once(self) -> bytes:
        import usb.core
        try:
            return bytes(self._ep_in.read(self._ep_in.wMaxPacketSize or 64, timeout=200))
        except usb.core.USBTimeoutError:
            return b""
        except usb.core.USBError as e:
            if getattr(e, "errno", None) in (60, 110) or "timed out" in str(e).lower():
                return b""
            raise

    async def open(self) -> None:
        await super().open()
        await asyncio.to_thread(self._open_sync)
        if self._ep_in is not None:
            self._reader = _ReaderThread(self, self._read_once, "usb-reader")
            self._reader.start()

    async def _write_chunk(self, chunk: bytes) -> None:
        dev, ep = self._dev, self._ep_out
        if dev is None:
            raise TransportError(tr("USB connection closed"))
        try:
            await asyncio.to_thread(ep.write, chunk, self.write_timeout_ms)
        except Exception as e:  # noqa: BLE001
            raise TransportError(tr("Error sending via USB: {error}", error=e)) from e

    async def close(self) -> None:
        dev, self._dev = self._dev, None
        if self._reader:
            self._reader.stop.set()
            await asyncio.to_thread(self._reader.join, 1.0)
            self._reader = None
        if dev is None:
            return
        import usb.util
        with contextlib.suppress(Exception):
            usb.util.release_interface(dev, self._intf)
        with contextlib.suppress(Exception):
            usb.util.dispose_resources(dev)


class SerialTransport(Transport):
    """Puerto serie (USB-CDC o SPP) con pyserial."""

    kind = "usb"
    default_chunk_size = 1024

    def __init__(self, device: DeviceInfo, baudrate: int = 115200) -> None:
        super().__init__(device)
        self.baudrate = baudrate
        self._ser: Any = None
        self._reader: _ReaderThread | None = None

    @property
    def is_open(self) -> bool:
        return bool(self._ser and self._ser.is_open)

    async def open(self) -> None:
        import serial
        await super().open()
        try:
            self._ser = await asyncio.to_thread(
                serial.Serial, self.device.address, self.baudrate, timeout=0.2, write_timeout=10)
        except Exception as e:  # noqa: BLE001
            raise TransportError(tr("Could not open port {port}: {error}", port=self.device.address, error=e)) from e
        ser = self._ser
        self._reader = _ReaderThread(self, lambda: ser.read(ser.in_waiting or 1), "serial-reader")
        self._reader.start()

    async def _write_chunk(self, chunk: bytes) -> None:
        try:
            await asyncio.to_thread(self._ser.write, chunk)
        except Exception as e:  # noqa: BLE001
            raise TransportError(tr("Error sending via serial port: {error}", error=e)) from e

    async def close(self) -> None:
        ser, self._ser = self._ser, None
        if self._reader:
            self._reader.stop.set()
        if ser is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(ser.close)
        if self._reader:
            await asyncio.to_thread(self._reader.join, 1.0)
            self._reader = None
