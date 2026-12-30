"""Encoder estilo Phomemo (D30/M02/M110) — **POR VERIFICAR** con la PT-260.

Basado en lo publicado por proyectos open source de ingeniería inversa
(vivier/phomemo-tools para M02/M110, polskafan/phomemo_d30). Ninguno de estos
bytes se ha comprobado con la PT-260 (que responde a TSPL); se ofrece como
perfil experimental para impresoras parecidas por BLE.
"""
from __future__ import annotations

from typing import Any, Literal

from app.backend.api import PrintOptions
from app.backend.protocols.base import (Encoder, LabelJob, StatusUpdate, pack_rows,
                                        parse_xon_xoff, resync_raster)
from app.backend.protocols.escpos_raster import gs_v0

Variant = Literal["d30", "m110"]


class PhomemoLikeEncoder(Encoder):
    """Variante "d30": por etiqueta 1f 11 24 00 + ESC @ + GS v 0 + ESC d 0.
    Variante "m110": ESC @, 1b 4e 0d velocidad, 1b 4e 04 densidad, 1f 11 tipo de papel,
    GS v 0 y pie 1f f0 05 00 1f f0 03 00. (Todo por verificar.)
    """

    name = "phomemo_like"

    def __init__(self, variant: Variant = "d30", band_rows: int = 255, **params: Any) -> None:
        super().__init__(**params)
        self.variant = variant
        self.band_rows = max(1, min(255, band_rows))

    def job_header(self, options: PrintOptions) -> list[bytes]:
        if self.variant != "m110":
            return []
        d = max(1, min(15, int(options.density)))
        out = [b"\x1b@"]
        if options.speed is not None:
            out.append(bytes([0x1B, 0x4E, 0x0D, max(1, min(5, options.speed))]))
        out.append(bytes([0x1B, 0x4E, 0x04, d]))
        return out

    def encode_label(self, job: LabelJob, options: PrintOptions) -> list[bytes]:
        wb, rows, data = pack_rows(job.bitmap, black_is_one=True)
        bands = [gs_v0(wb, min(self.band_rows, rows - s),
                       data[s * wb:(s + min(self.band_rows, rows - s)) * wb])
                 for s in range(0, rows, self.band_rows)]
        if self.variant == "m110":
            media = 0x0A if job.gap_mm > 0 else 0x0B  # 0a = etiqueta con gap, 0b = continuo
            return [bytes([0x1F, 0x11, media]), *bands]
        return [b"\x1f\x11\x24\x00\x1b@", *bands, b"\x1bd\x00"]

    def job_footer(self, options: PrintOptions) -> list[bytes]:
        if self.variant == "m110":
            return [b"\x1f\xf0\x05\x00", b"\x1f\xf0\x03\x00"]
        return []

    def resync_bytes(self, packet: bytes, sent: int) -> bytes | None:
        return resync_raster(packet, sent)

    def status_request(self) -> bytes | None:
        return b"\x1f\x11\x08"  # por verificar (consulta de batería en M02)

    def parse_status(self, data: bytes) -> StatusUpdate | None:
        """Respuestas 1a xx yy (por verificar): 04 batería, 05 tapa, 06 papel, 03 temperatura."""
        flow = parse_xon_xoff(data)
        if flow:
            return StatusUpdate(flow=flow, raw=data)
        if len(data) >= 3 and data[0] == 0x1A:
            kind, val = data[1], data[2]
            if kind == 0x04:
                return StatusUpdate(battery_pct=max(0, min(100, val)), raw=data)
            if kind == 0x05:
                return StatusUpdate(cover_open=val == 0x88, raw=data)
            if kind == 0x06:
                return StatusUpdate(paper_out=val == 0x88, raw=data)
            if kind == 0x03:
                return StatusUpdate(overheated=val == 0xA9, raw=data)
        return None
