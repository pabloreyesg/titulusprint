"""Interfaz de los encoders de protocolo (bitmap 1-bit -> bytes)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

from PIL import Image

from app.backend.api import PrintOptions

Flow = Literal["pause", "resume"]


@dataclass
class LabelJob:
    """Una etiqueta ya orientada para el cabezal, lista para codificar."""
    bitmap: Image.Image          # modo '1', blanco=1/255, negro=0; fila 0 se imprime primero
    width_mm: float              # tamaño físico de la etiqueta (para TSPL SIZE)
    height_mm: float
    gap_mm: float
    copies: int = 1              # solo se usa si el encoder declara handles_copies


@dataclass
class StatusUpdate:
    """Información extraída de una respuesta/notificación de la impresora.

    None = el mensaje no informa de ese campo.
    """
    battery_pct: int | None = None
    paper_out: bool | None = None
    cover_open: bool | None = None
    overheated: bool | None = None
    busy: bool | None = None
    error: str | None = None     # texto en español si la impresora reporta otro error
    flow: Flow | None = None     # control de flujo (pausar/reanudar el envío)
    raw: bytes = b""


@dataclass
class EncodedJob:
    """Paquetes lógicos a enviar en orden (el transporte los trocea si hace falta)."""
    packets: list[bytes] = field(default_factory=list)

    @property
    def total_bytes(self) -> int:
        return sum(len(p) for p in self.packets)


def pack_rows(bitmap: Image.Image, black_is_one: bool = True) -> tuple[int, int, bytes]:
    """Empaqueta un bitmap '1' fila a fila, MSB a la izquierda.

    Devuelve (bytes_por_fila, filas, datos). Si el ancho no es múltiplo de 8 se
    rellena con blanco. black_is_one=True -> bit 1 = punto negro (ESC/POS).
    """
    img = bitmap.convert("1")
    w, h = img.size
    wb = (w + 7) // 8
    if wb * 8 != w:
        padded = Image.new("1", (wb * 8, h), 1)
        padded.paste(img, (0, 0))
        img = padded
    data = img.tobytes()  # PIL '1': bit 1 = blanco, MSB primero, filas alineadas a byte
    if black_is_one:
        data = bytes(b ^ 0xFF for b in data)
    return wb, h, data


GS_V0 = b"\x1dv0"


def resync_raster(packet: bytes, sent: int, reset: bytes = b"\x1b@") -> bytes | None:
    """Resincronización para GS v 0 (ESC/POS): completa cabecera y datos con 0x00
    (blanco en ESC/POS) y envía `reset` (ESC @). None si el paquete no estaba a medias."""
    if sent <= 0 or sent >= len(packet):
        return None
    i = packet.find(GS_V0)
    if i < 0 or sent <= i:
        return reset
    hdr_end = i + 8
    if len(packet) < hdr_end:
        return reset
    wb = int.from_bytes(packet[i + 4:i + 6], "little")
    rows = int.from_bytes(packet[i + 6:i + 8], "little")
    data_end = hdr_end + wb * rows
    out = b""
    if sent < hdr_end:
        out += packet[sent:hdr_end]
        sent = hdr_end
    if sent < data_end:
        out += b"\x00" * (data_end - sent)
    return out + reset


def parse_xon_xoff(data: bytes) -> Flow | None:
    """Control de flujo genérico de un byte (XOFF=0x13 pausa, XON=0x11 reanuda)."""
    if data == b"\x13":
        return "pause"
    if data == b"\x11":
        return "resume"
    return None


class Encoder(ABC):
    """Convierte etiquetas en bytes para un lenguaje de impresora concreto."""

    name: str = "base"
    #: True si el propio protocolo imprime N copias (p.ej. TSPL PRINT 1,N).
    handles_copies: bool = False

    def __init__(self, **params: Any) -> None:
        self.params = params

    def job_header(self, options: PrintOptions) -> list[bytes]:
        """Bytes al inicio de un trabajo (una vez por print_label/print_batch)."""
        return []

    @abstractmethod
    def encode_label(self, job: LabelJob, options: PrintOptions) -> list[bytes]:
        """Bytes de una etiqueta (una copia, o job.copies si handles_copies)."""

    def job_footer(self, options: PrintOptions) -> list[bytes]:
        """Bytes al final del trabajo."""
        return []

    def resync_bytes(self, packet: bytes, sent: int) -> bytes | None:
        """Bytes para resincronizar si el envío de `packet` se cortó tras `sent` bytes.

        Si se aborta (cancelación o error) a mitad de un bloque de imagen, la impresora
        se queda esperando datos y se "come" el siguiente trabajo. Se completa el bloque
        con blanco y se reinicia el búfer SIN imprimir. None = no hace falta.
        """
        return None

    def status_request(self) -> bytes | None:
        """Consulta de estado a enviar (None si el protocolo no tiene)."""
        return None

    def parse_status(self, data: bytes) -> StatusUpdate | None:
        """Interpreta una notificación/respuesta; None si no se reconoce."""
        flow = parse_xon_xoff(data)
        return StatusUpdate(flow=flow, raw=data) if flow else None

    def encode(self, jobs: list[LabelJob], options: PrintOptions) -> EncodedJob:
        """Trabajo completo: cabecera + etiquetas (con copias) + pie."""
        out = EncodedJob(list(self.job_header(options)))
        for job in jobs:
            if self.handles_copies:
                out.packets += self.encode_label(job, options)
            else:
                for _ in range(max(1, job.copies)):
                    out.packets += self.encode_label(job, options)
        out.packets += self.job_footer(options)
        return out
