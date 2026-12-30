"""Encoder ESC/POS raster (GS v 0) — perfil alternativo.

La PT-260 anuncia "COMMAND SET:TSC/ESC/POS"; este encoder queda como alternativa.
Secuencia: ESC @ -> densidad (opcional) -> GS v 0 por bandas -> avance.
"""
from __future__ import annotations

import struct
from typing import Any, Literal

from PIL import Image

from app.backend.api import PrintOptions
from app.backend.protocols.base import (Encoder, LabelJob, StatusUpdate, pack_rows,
                                        parse_xon_xoff, resync_raster)

DensityCmd = Literal["none", "esc7", "esc_n"]
FeedMode = Literal["auto", "gap", "lines", "none"]


def gs_v0(wb: int, rows: int, data: bytes) -> bytes:
    """GS v 0 m=0: 1d 76 30 00 xL xH yL yH + datos (bit 1 = negro)."""
    return b"\x1dv0\x00" + struct.pack("<HH", wb, rows) + data


class EscPosRasterEncoder(Encoder):
    """ESC/POS raster por bandas.

    Parámetros: band_rows (filas por GS v 0, def. 128), density_cmd ("esc7" = ESC 7
    tiempos de calentamiento, "esc_n" = 1b 4e 04 n estilo Phomemo, "none"),
    feed ("auto": GS FF si hay gap, si no ESC d), feed_lines (def. 3).
    """

    name = "escpos_raster"

    def __init__(self, band_rows: int = 128, density_cmd: DensityCmd = "esc7",
                 feed: FeedMode = "auto", feed_lines: int = 3, **params: Any) -> None:
        super().__init__(**params)
        self.band_rows = max(1, band_rows)
        self.density_cmd = density_cmd
        self.feed = feed
        self.feed_lines = max(0, min(255, feed_lines))

    def job_header(self, options: PrintOptions) -> list[bytes]:
        out = [b"\x1b@"]
        d = max(1, min(15, int(options.density)))
        if self.density_cmd == "esc7":
            # ESC 7 n1 n2 n3: puntos máx. calentados, tiempo de calentamiento, intervalo
            heat_time = min(255, 40 + d * 12)
            out.append(bytes([0x1B, 0x37, 7, heat_time, 2]))
        elif self.density_cmd == "esc_n":
            out.append(bytes([0x1B, 0x4E, 0x04, d]))
        return out

    def encode_label(self, job: LabelJob, options: PrintOptions) -> list[bytes]:
        wb, rows, data = pack_rows(job.bitmap, black_is_one=True)
        packets = []
        for start in range(0, rows, self.band_rows):
            n = min(self.band_rows, rows - start)
            packets.append(gs_v0(wb, n, data[start * wb:(start + n) * wb]))
        mode = self.feed
        if mode == "auto":
            mode = "gap" if job.gap_mm > 0 else "lines"
        if mode == "gap":
            packets.append(b"\x1d\x0c")  # GS FF: avanzar hasta el inicio de la siguiente etiqueta
        elif mode == "lines" and self.feed_lines:
            packets.append(bytes([0x1B, 0x64, self.feed_lines]))  # ESC d n
        return packets

    def resync_bytes(self, packet: bytes, sent: int) -> bytes | None:
        """Completa el GS v 0 a medias con blanco y envía ESC @ (sin imprimir)."""
        return resync_raster(packet, sent)

    def status_request(self) -> bytes | None:
        return b"\x10\x04\x04"  # DLE EOT 4: sensor de papel (la PT-260 responde 0x12 = OK)

    def parse_status(self, data: bytes) -> StatusUpdate | None:
        flow = parse_xon_xoff(data)
        if flow:
            return StatusUpdate(flow=flow, raw=data)
        if len(data) == 1 and (data[0] & 0x93) == 0x12:
            return StatusUpdate(paper_out=bool(data[0] & 0x60), raw=data)
        return None


def decode_raster(data: bytes) -> list[Image.Image]:
    """Extrae los bloques GS v 0 de un flujo de bytes (diagnóstico/tests)."""
    imgs: list[Image.Image] = []
    i = 0
    while True:
        i = data.find(b"\x1dv0", i)
        if i < 0 or i + 8 > len(data):
            return imgs
        wb, rows = struct.unpack("<HH", data[i + 4:i + 8])
        raw = bytes(b ^ 0xFF for b in data[i + 8:i + 8 + wb * rows])
        imgs.append(Image.frombytes("1", (wb * 8, rows), raw))
        i += 8 + wb * rows
