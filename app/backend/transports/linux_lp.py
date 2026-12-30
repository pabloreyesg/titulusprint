"""Transporte Linux: nodos /dev/usb/lp* del driver del kernel usblp.

En Linux usblp se adueña de la clase USB Printer y crea /dev/usb/lpN. Se escribe
directamente en el nodo y se leen las respuestas (p.ej. a ESC ! ?) con select()
y timeout, así no hace falta desconectar el driver del kernel.

Permisos: por defecto el nodo es root:lp 0660. Instalar
packaging/linux/99-titulusprint.rules en /etc/udev/rules.d/ (o añadir el usuario al
grupo "lp"). Si no hay nodo lp, scan_usb_all() recurre a pyusb (detach_kernel_driver).
Direcciones: "/dev/usb/lpN".
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
import fcntl
import glob
import logging
import os
import select
import threading
from pathlib import Path

from app.i18n import tr
from app.backend.api import DeviceInfo
from app.backend.transports.base import Transport, TransportError

log = logging.getLogger(__name__)

LP_GLOB = "/dev/usb/lp*"
SYS_USBMISC = Path("/sys/class/usbmisc")
UDEV_HINT = "install packaging/linux/99-titulusprint.rules in /etc/udev/rules.d/ or add your user to the lp group"


def _lpioc_get_device_id(length: int) -> int:
    """LPIOC_GET_DEVICE_ID(len) = _IOC(_IOC_READ, 'P', 1, len)."""
    return (2 << 30) | (length << 16) | (ord("P") << 8) | 1


def _sysfs_dir(node: str) -> Path:
    return SYS_USBMISC / Path(node).name / "device"


def read_ieee1284_id(node: str) -> dict[str, str]:
    """Device ID IEEE 1284: primero sysfs (sin abrir el nodo), después ioctl."""
    from app.backend.transports.usb import parse_device_id
    sys_id = _sysfs_dir(node) / "ieee1284_id"
    with contextlib.suppress(OSError):
        txt = sys_id.read_bytes().strip()
        if txt:
            return parse_device_id(txt)
    try:
        fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return {}
    try:
        buf = bytearray(1024)
        fcntl.ioctl(fd, _lpioc_get_device_id(len(buf)), buf, True)
        n = int.from_bytes(buf[:2], "big")
        return parse_device_id(bytes(buf[:max(2, min(n, len(buf)))]))
    except OSError:
        return {}
    finally:
        os.close(fd)


def _usb_ids(node: str) -> tuple[int, int] | None:
    """(idVendor, idProduct) del dispositivo USB padre del nodo lp (vía sysfs)."""
    d = _sysfs_dir(node)
    with contextlib.suppress(OSError):
        real = d.resolve()
        for cand in (real, real.parent):
            v, p = cand / "idVendor", cand / "idProduct"
            if v.exists() and p.exists():
                return int(v.read_text().strip(), 16), int(p.read_text().strip(), 16)
    return None


def _usb_bus_addr(node: str) -> tuple[int, int] | None:
    """(bus, dirección) del dispositivo USB padre del nodo lp (busnum/devnum en sysfs)."""
    d = _sysfs_dir(node)
    with contextlib.suppress(OSError, ValueError):
        real = d.resolve()
        for cand in (real, real.parent):
            b, a = cand / "busnum", cand / "devnum"
            if b.exists() and a.exists():
                return int(b.read_text().strip()), int(a.read_text().strip())
    return None


def lp_vid_pids() -> set[tuple[int, int]]:
    """VID/PID de las impresoras que ya tienen nodo /dev/usb/lp*."""
    return {ids for n in glob.glob(LP_GLOB) if (ids := _usb_ids(n))}


def lp_bus_addrs() -> set[tuple[int, int]]:
    """(bus, dirección) USB de los nodos /dev/usb/lp* (para deduplicar con pyusb)."""
    return {ba for n in glob.glob(LP_GLOB) if (ba := _usb_bus_addr(n))}


def lp_node_count_by_ids() -> dict[tuple[int, int], int]:
    """Número de nodos lp por VID/PID."""
    out: dict[tuple[int, int], int] = {}
    for n in glob.glob(LP_GLOB):
        if ids := _usb_ids(n):
            out[ids] = out.get(ids, 0) + 1
    return out


def scan_lp_devices() -> list[DeviceInfo]:
    """Nodos /dev/usb/lp*, nombrados con MODEL del IEEE 1284 Device ID."""
    out: list[DeviceInfo] = []
    for node in sorted(glob.glob(LP_GLOB)):
        info = read_ieee1284_id(node)
        model = info.get("MODEL") or info.get("MDL")
        from app.backend.transports.usb import experimental_suffix
        name = (f"{model} (USB)" + experimental_suffix(info) if model
                else tr("USB printer ({node})", node=Path(node).name))
        if not os.access(node, os.R_OK | os.W_OK):
            name += tr(" — no permission")
        out.append(DeviceInfo("usb", node, name))
    return out


class LinuxLpTransport(Transport):
    """Lectura/escritura sobre /dev/usb/lpN con un hilo lector basado en select()."""

    kind = "usb"
    default_chunk_size = 4096

    def __init__(self, device: DeviceInfo, write_timeout_s: float = 10.0) -> None:
        super().__init__(device)
        self.node = device.address
        self.write_timeout_s = write_timeout_s
        self._fd: int | None = None
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None

    @property
    def is_open(self) -> bool:
        return self._fd is not None

    async def open(self) -> None:
        await super().open()
        try:
            self._fd = os.open(self.node, os.O_RDWR | os.O_NONBLOCK)
        except PermissionError as e:
            raise TransportError(tr("No permission to open {node}: {hint}", node=self.node, hint=tr(UDEV_HINT))) from e
        except OSError as e:
            raise TransportError(tr("Could not open {node}: {error}", node=self.node, error=e)) from e
        self._stop.clear()
        self._reader = threading.Thread(target=self._read_loop, name="lp-reader", daemon=True)
        self._reader.start()

    def device_id(self) -> dict[str, str]:
        return read_ieee1284_id(self.node)

    def _read_loop(self) -> None:
        fd = self._fd
        while fd is not None and not self._stop.is_set():
            try:
                r, _, _ = select.select([fd], [], [], 0.2)
                if not r:
                    continue
                data = os.read(fd, 64)
            except BlockingIOError:
                continue
            except OSError as e:
                if self._stop.is_set():
                    return
                if e.errno in (errno.EAGAIN, errno.EINTR):
                    continue
                log.warning("Read from %s interrupted: %s", self.node, e)
                self._disconnected_threadsafe()
                return
            if data:
                self._deliver_threadsafe(data)
            else:
                self._stop.wait(0.05)  # usblp devuelve 0 si no hay datos

    def _write_all(self, chunk: bytes) -> None:
        fd = self._fd
        if fd is None:
            raise TransportError(tr("Connection closed"))
        view = memoryview(chunk)
        while view:
            _, w, _ = select.select([], [fd], [], self.write_timeout_s)
            if not w:
                raise TransportError(tr("The printer is not accepting data (timed out)"))
            try:
                n = os.write(fd, view)
            except BlockingIOError:
                continue
            view = view[n:]

    async def _write_chunk(self, chunk: bytes) -> None:
        try:
            await asyncio.to_thread(self._write_all, chunk)
        except TransportError:
            raise
        except OSError as e:
            raise TransportError(tr("Error writing to {node}: {error}", node=self.node, error=e)) from e

    async def close(self) -> None:
        self._stop.set()
        if self._reader:
            await asyncio.to_thread(self._reader.join, 1.0)
            self._reader = None
        fd, self._fd = self._fd, None
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
