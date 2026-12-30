"""Interfaz pública del backend (CONTRATO — el frontend solo importa desde aquí).

Reglas:
- Todos los métodos son SÍNCRONOS para el llamador y thread-safe. Internamente el
  backend corre su propio event loop asyncio en un hilo (para bleak).
- Los métodos que pueden tardar devuelven `concurrent.futures.Future`. El frontend
  los envuelve en señales Qt; nunca debe bloquear el hilo de la UI con .result().
- Los cambios de estado se notifican con callbacks registrados vía `on_status`.
  Los callbacks se invocan desde el hilo del backend: el frontend debe re-emitirlos
  como señales Qt (QueuedConnection).
"""
from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Literal, Protocol

from PIL import Image

from app.model.label import LabelDocument

Transport = Literal["ble", "usb", "mock"]


@dataclass
class DeviceInfo:
    transport: Transport
    address: str                    # UUID BLE (macOS), ruta /dev/cu.* o id mock
    name: str
    rssi: int | None = None


class ConnState(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    PRINTING = "printing"
    ERROR = "error"


@dataclass
class PrinterStatus:
    state: ConnState
    device: DeviceInfo | None = None
    battery_pct: int | None = None
    paper_out: bool = False
    cover_open: bool = False
    overheated: bool = False
    message: str = ""               # texto legible para mostrar al usuario (español)
    progress: float | None = None   # 0.0–1.0 durante la impresión


@dataclass
class PrintOptions:
    copies: int = 1
    density: int = 8                # 0 (claro) – 15 (oscuro), TSPL DENSITY
    speed: int | None = None        # None = por defecto de la impresora


class PrinterBackend(Protocol):
    # --- descubrimiento / conexión ---
    def scan(self, transports: tuple[Transport, ...] = ("ble", "usb"),
             timeout_s: float = 6.0) -> Future[list[DeviceInfo]]: ...
    def connect(self, device: DeviceInfo) -> Future[None]: ...
    def disconnect(self) -> Future[None]: ...
    def status(self) -> PrinterStatus: ...
    def on_status(self, callback: Callable[[PrinterStatus], None]) -> None: ...

    # --- renderizado (usado también para la vista previa exacta) ---
    def render(self, doc: LabelDocument) -> Image.Image:
        """Imagen modo '1' exactamente como se imprimirá (sin rotar).
        Ancho = ceil(width_mm*dpi/25.4) redondeado ARRIBA a múltiplo de 8;
        alto = round(height_mm*dpi/25.4). 50×30 mm @203 dpi -> 400×240 px."""
        ...

    def list_fonts(self) -> list[str]:
        """Familias de fuente disponibles para TextElement.font_family."""
        ...

    # --- impresión ---
    def print_label(self, doc: LabelDocument, options: PrintOptions) -> Future[None]: ...
    def print_batch(self, docs: list[LabelDocument], options: PrintOptions) -> Future[None]: ...
    def cancel(self) -> None: ...


def create_backend() -> PrinterBackend:
    """Fábrica que usa el frontend. Implementada en app/backend/service.py."""
    from app.backend.service import PrinterService
    return PrinterService()
