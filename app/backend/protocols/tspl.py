"""Encoder TSPL (TSC Printer Language) — protocolo principal de la PT-260.

Verificado con la impresora real (USB): SIZE/GAP/DIRECTION/DENSITY/CLS/PRINT y la
consulta de estado ESC ! ? (1 byte). El comando BITMAP sigue la especificación TSPL
estándar (bit 1 = BLANCO, 0 = negro; modo 0 = OVERWRITE).
"""
from __future__ import annotations

import re
from typing import Any

from app.i18n import tr
from app.backend.api import PrintOptions
from app.backend.protocols.base import Encoder, LabelJob, StatusUpdate, pack_rows

STATUS_QUERY = b"\x1b!?"

# Bits del byte de estado TSPL (respuesta a ESC ! ?)
ST_COVER_OPEN = 0x01
ST_PAPER_JAM = 0x02
ST_PAPER_OUT = 0x04
ST_RIBBON_OUT = 0x08
ST_PAUSE = 0x10
ST_PRINTING = 0x20
ST_OTHER = 0x80


def _num(v: float) -> str:
    """Número compacto para TSPL (sin ceros sobrantes)."""
    return f"{round(v, 2):g}"


class TSPLEncoder(Encoder):
    """Genera SIZE..CLS..BITMAP..PRINT por etiqueta.

    Parámetros (vía perfil): direction (0/1, por defecto 1), mirror (0/1),
    extra_setup (lista de comandos TSPL adicionales tras DENSITY, p.ej. "REFERENCE 0,0").
    """

    name = "tspl"
    handles_copies = True

    def __init__(self, direction: int = 1, mirror: int = 0,
                 extra_setup: list[str] | None = None, x_offset_dots: int = 0,
                 y_offset_dots: int = 0, default_speed: int | None = None,
                 **params: Any) -> None:
        super().__init__(**params)
        self.direction = direction
        self.mirror = mirror
        self.extra_setup = list(extra_setup or [])
        self.x_offset_dots = int(x_offset_dots)
        self.y_offset_dots = int(y_offset_dots)
        self.default_speed = default_speed

    def encode_label(self, job: LabelJob, options: PrintOptions) -> list[bytes]:
        bmp = job.bitmap
        # Offsets: positivos -> coordenadas de BITMAP; negativos -> recortar el borde.
        cx, cy = max(0, -self.x_offset_dots), max(0, -self.y_offset_dots)
        if cx or cy:
            bmp = bmp.crop((min(cx, bmp.width - 1), min(cy, bmp.height - 1),
                            bmp.width, bmp.height))
        bx, by = max(0, self.x_offset_dots), max(0, self.y_offset_dots)
        wb, rows, data = pack_rows(bmp, black_is_one=False)  # TSPL: 1 = blanco
        density = max(0, min(15, int(options.density)))
        lines = [
            f"SIZE {_num(job.width_mm)} mm,{_num(job.height_mm)} mm",
            f"GAP {_num(job.gap_mm)} mm,0 mm" if job.gap_mm > 0 else "GAP 0 mm,0 mm",
            f"DIRECTION {self.direction},{self.mirror}",
            f"DENSITY {density}",
        ]
        speed = options.speed if options.speed is not None else self.default_speed
        if speed is not None:
            lines.append(f"SPEED {int(speed)}")
        lines += self.extra_setup
        lines.append("CLS")
        setup = ("\r\n".join(lines) + "\r\n").encode("ascii")
        bitmap = f"BITMAP {bx},{by},{wb},{rows},0,".encode("ascii") + data + b"\r\n"
        printing = f"PRINT 1,{max(1, int(job.copies))}\r\n".encode("ascii")
        return [setup, bitmap, printing]

    def status_request(self) -> bytes | None:
        return STATUS_QUERY

    _BITMAP_HDR = re.compile(rb"^BITMAP (\d+),(\d+),(\d+),(\d+),(\d+),")

    def resync_bytes(self, packet: bytes, sent: int) -> bytes | None:
        """Envío cortado tras `sent` bytes de `packet`.

        BITMAP a medias: se completa la cabecera con sus propios bytes y los datos que
        faltan con 0xFF (blanco en TSPL), y después "\\r\\nCLS\\r\\n" para vaciar el búfer
        SIN imprimir (no se envía PRINT). Cualquier otro comando a medias: "\\r\\nCLS\\r\\n".
        """
        if sent <= 0 or sent >= len(packet):
            return None
        tail = b"\r\nCLS\r\n"
        m = self._BITMAP_HDR.match(packet)
        if not m:
            return tail
        wb, rows = int(m.group(3)), int(m.group(4))
        data_start = m.end()
        data_end = data_start + wb * rows
        out = b""
        if sent < data_start:
            out += packet[sent:data_start]
            sent = data_start
        if sent < data_end:
            out += b"\xff" * (data_end - sent)
        return out + tail

    @staticmethod
    def calibrate_command() -> bytes:
        """GAPDETECT: autodetección del gap (experimental; no verificado en la PT-260)."""
        return b"GAPDETECT\r\n"

    def parse_status(self, data: bytes) -> StatusUpdate | None:
        """Respuesta de 1 byte a ESC ! ?. (Sin XON/XOFF: 0x11/0x13 son estados válidos.)"""
        if len(data) != 1:
            return None
        b = data[0]
        errors = []
        if b & ST_PAPER_JAM:
            errors.append(tr("Paper jam"))
        if b & ST_RIBBON_OUT:
            errors.append(tr("Ribbon out"))
        if b & ST_OTHER:
            errors.append(tr("Printer error"))
        return StatusUpdate(
            cover_open=bool(b & ST_COVER_OPEN),
            paper_out=bool(b & ST_PAPER_OUT),
            busy=bool(b & (ST_PRINTING | ST_PAUSE)),
            error=", ".join(errors) or None,
            raw=data,
        )
