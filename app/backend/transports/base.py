"""Interfaz común de transportes (BLE, USB, serie, simulado)."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from abc import ABC, abstractmethod
from typing import Callable

from PIL import Image

from app.i18n import tr
from app.backend.api import DeviceInfo

log = logging.getLogger(__name__)

ProgressCb = Callable[[int], None]


class TransportError(RuntimeError):
    """Error de comunicación con la impresora (mensaje traducido con tr())."""


class Transport(ABC):
    """Canal de bytes hacia la impresora.

    - Todos los métodos async se ejecutan en el event loop del backend.
    - Las notificaciones recibidas se entregan a `on_notify` (en el loop) y además se
      encolan para `read()`.
    - `pause()`/`resume()` implementan control de flujo: `write()` espera mientras
      esté en pausa.
    """

    kind: str = "base"
    default_chunk_size: int = 1024
    #: False si el canal no tiene vuelta fiable (spooler de Windows): el servicio no
    #: envía consultas de estado y el estado queda "desconocido" (no bloquea).
    supports_status: bool = True

    def __init__(self, device: DeviceInfo) -> None:
        self.device = device
        self.on_notify: Callable[[bytes], None] | None = None
        self.on_disconnect: Callable[[], None] | None = None
        self.chunk_size: int | None = None      # None = default del transporte
        self.delay_s: float = 0.0
        self.flow_timeout_s: float = 15.0
        self._queue: asyncio.Queue[bytes] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._can_send: asyncio.Event | None = None

    # ------------------------------------------------------------ ciclo de vida
    async def open(self) -> None:
        """Abre la conexión (subclases llaman a super().open() primero)."""
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=256)
        self._can_send = asyncio.Event()
        self._can_send.set()

    @abstractmethod
    async def close(self) -> None:
        """Cierra la conexión (idempotente)."""

    @property
    @abstractmethod
    def is_open(self) -> bool: ...

    # ------------------------------------------------------------ envío
    @abstractmethod
    async def _write_chunk(self, chunk: bytes) -> None:
        """Escribe un trozo ya dimensionado."""

    def effective_chunk_size(self) -> int:
        return max(1, self.chunk_size or self.default_chunk_size)

    async def write(self, data: bytes, on_progress: ProgressCb | None = None) -> None:
        """Envía `data` en trozos; on_progress(bytes_enviados) tras cada trozo.

        on_progress puede lanzar una excepción para abortar (cancelación).
        """
        if not self.is_open:
            raise TransportError(tr("The connection to the printer is not open"))
        size = self.effective_chunk_size()
        for i in range(0, len(data), size):
            await self._wait_flow()
            chunk = data[i:i + size]
            await self._write_chunk(chunk)
            if on_progress:
                on_progress(len(chunk))
            if self.delay_s > 0:
                await asyncio.sleep(self.delay_s)

    async def _wait_flow(self) -> None:
        if self._can_send is None or self._can_send.is_set():
            return
        try:
            await asyncio.wait_for(self._can_send.wait(), self.flow_timeout_s)
        except TimeoutError:
            log.warning("Printer did not resume sending; continuing")
            self._can_send.set()

    def pause(self) -> None:
        """Control de flujo: detener el envío hasta resume()."""
        if self._can_send:
            self._can_send.clear()

    def resume(self) -> None:
        if self._can_send:
            self._can_send.set()

    # ------------------------------------------------------------ recepción
    def _deliver(self, data: bytes) -> None:
        """Entrega una notificación (llamar desde el hilo del loop)."""
        if self._queue is not None:
            if self._queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    self._queue.get_nowait()
            self._queue.put_nowait(bytes(data))
        if self.on_notify:
            try:
                self.on_notify(bytes(data))
            except Exception:  # noqa: BLE001
                log.exception("Error in notification handler")

    def _deliver_threadsafe(self, data: bytes) -> None:
        """Entrega una notificación desde otro hilo (lectores USB/serie)."""
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._deliver, bytes(data))

    def _disconnected_threadsafe(self) -> None:
        if self._loop and not self._loop.is_closed() and self.on_disconnect:
            self._loop.call_soon_threadsafe(self.on_disconnect)

    async def read(self, timeout: float | None = None) -> bytes | None:
        """Siguiente notificación recibida (None si vence el timeout)."""
        if self._queue is None:
            return None
        try:
            return await asyncio.wait_for(self._queue.get(), timeout)
        except TimeoutError:
            return None

    def drain(self) -> list[bytes]:
        """Vacía y devuelve las notificaciones pendientes."""
        out: list[bytes] = []
        while self._queue is not None and not self._queue.empty():
            out.append(self._queue.get_nowait())
        return out

    def device_id(self) -> dict[str, str]:
        """IEEE 1284 Device ID de la impresora conectada ({} si el canal no lo ofrece).

        Síncrono (puede hacer E/S): llamar con asyncio.to_thread.
        """
        return {}

    # ------------------------------------------------------------ trabajos
    async def begin_job(self, name: str) -> None:
        """Marca el inicio de un trabajo (útil para el transporte simulado)."""

    async def end_job(self, preview: Image.Image | None = None) -> None:
        """Marca el fin de un trabajo."""
