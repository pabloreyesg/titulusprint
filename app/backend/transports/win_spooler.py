"""Transporte Windows: trabajos RAW a través del spooler (pywin32 / win32print).

En Windows la clase USB Printer la reclama usbprint.sys y pyusb no puede abrirla
sin sustituir el driver por WinUSB (Zadig). Este transporte usa la impresora tal y
como la instala Windows (con cualquier driver, p.ej. "Generic / Text Only") y le
envía los bytes en RAW, sin pasar por el driver de renderizado.

Limitaciones: el spooler no ofrece canal de vuelta fiable -> supports_status=False,
no hay respuesta a ESC ! ? (batería/papel/tapa desconocidos, no se bloquea la
impresión) y el progreso refleja lo entregado al spooler, no lo impreso.
Direcciones: "winspool:<nombre de la impresora>".
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.i18n import tr
from app.backend.api import DeviceInfo
from app.version import APP_NAME
from app.backend.transports.base import Transport, TransportError

log = logging.getLogger(__name__)

PREFIX = "winspool:"
KEYWORDS = ("pt260", "pt-260", "gezhi")   # impresoras verificadas
UNVERIFIED_SUFFIX = " — unverified"  # fuente en inglés; se traduce con tr()
DOC_NAME = APP_NAME


def _win32print() -> Any:
    try:
        import win32print  # type: ignore[import-not-found]
    except ImportError as e:
        raise TransportError(tr("pywin32 is missing (pip install pywin32)")) from e
    return win32print


def matches(name: str, port: str, driver: str = "") -> bool:
    """¿Parece la PT-260? (PT260/PT-260/GEZHI en nombre, puerto o driver; sin mayúsculas)."""
    hay = f"{name} {port} {driver}".lower()
    return any(k in hay for k in KEYWORDS)


def scan_win_printers(known: list[str] | None = None,
                      show_all: bool = False) -> list[DeviceInfo]:
    """Impresoras instaladas aptas para enviar TSPL en RAW.

    Devuelve las que coinciden con matches() y las listadas en `known` (config
    "win_printers"). Con show_all (config "show_all_printers") añade también las
    demás en puerto USB, con el nombre sufijado " — unverified" (traducido).
    """
    wp = _win32print()
    known_l = {k.lower() for k in (known or [])}
    flags = wp.PRINTER_ENUM_LOCAL | wp.PRINTER_ENUM_CONNECTIONS
    out: list[DeviceInfo] = []
    for info in wp.EnumPrinters(flags, None, 2):
        name = info.get("pPrinterName") or ""
        port = info.get("pPortName") or ""
        driver = info.get("pDriverName") or ""
        if not name:
            continue
        label = tr("{name} (Windows, {port})", name=name, port=port)
        if matches(name, port, driver) or name.lower() in known_l:
            out.append(DeviceInfo("usb", PREFIX + name, label))
        elif show_all and "usb" in port.lower():
            out.append(DeviceInfo("usb", PREFIX + name, label + tr(UNVERIFIED_SUFFIX)))
    return out


class WinSpoolerTransport(Transport):
    """Cada trabajo (begin_job..end_job) es un documento RAW del spooler.

    Las escrituras fuera de un trabajo (p.ej. send_raw) se envían cada una como un
    documento RAW propio.
    """

    kind = "usb"
    default_chunk_size = 65536
    supports_status = False

    def __init__(self, device: DeviceInfo) -> None:
        super().__init__(device)
        self.printer_name = device.address.removeprefix(PREFIX)
        self._h: Any = None
        self._in_doc = False

    @property
    def is_open(self) -> bool:
        return self._h is not None

    async def open(self) -> None:
        await super().open()
        wp = _win32print()
        try:
            self._h = await asyncio.to_thread(wp.OpenPrinter, self.printer_name)
        except Exception as e:  # noqa: BLE001
            raise TransportError(tr("Could not open printer “{name}”: {error}", name=self.printer_name, error=e)) from e

    def _start_doc(self) -> None:
        wp = _win32print()
        wp.StartDocPrinter(self._h, 1, (DOC_NAME, None, "RAW"))
        wp.StartPagePrinter(self._h)
        self._in_doc = True

    def _end_doc(self) -> None:
        wp = _win32print()
        try:
            wp.EndPagePrinter(self._h)
            wp.EndDocPrinter(self._h)
        finally:
            self._in_doc = False

    def _write_sync(self, chunk: bytes) -> None:
        wp = _win32print()
        standalone = not self._in_doc
        if standalone:
            self._start_doc()
        try:
            written = wp.WritePrinter(self._h, chunk)
            if written != len(chunk):
                raise TransportError(tr("The spooler accepted {written} of {total} bytes", written=written, total=len(chunk)))
        finally:
            if standalone:
                self._end_doc()

    async def _write_chunk(self, chunk: bytes) -> None:
        if self._h is None:
            raise TransportError(tr("Windows printer not open"))
        try:
            await asyncio.to_thread(self._write_sync, chunk)
        except TransportError:
            raise
        except Exception as e:  # noqa: BLE001
            raise TransportError(tr("Error sending to the Windows spooler: {error}", error=e)) from e

    async def begin_job(self, name: str) -> None:
        if self._h is not None and not self._in_doc:
            await asyncio.to_thread(self._start_doc)

    async def end_job(self, preview: Any = None) -> None:
        if self._h is not None and self._in_doc:
            await asyncio.to_thread(self._end_doc)

    async def close(self) -> None:
        h, self._h = self._h, None
        if h is None:
            return
        wp = _win32print()
        if self._in_doc:
            try:
                self._h = h
                await asyncio.to_thread(self._end_doc)
            except Exception:  # noqa: BLE001
                pass
            finally:
                self._h = None
        try:
            await asyncio.to_thread(wp.ClosePrinter, h)
        except Exception:  # noqa: BLE001
            pass
