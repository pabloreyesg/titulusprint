"""Generación de QR y códigos de barras como matrices de módulos (sin dependencias de Qt).

Lo usan tanto el lienzo (dibujo con QPainter) como el backend simulado (Pillow).
"""
from __future__ import annotations

from app.i18n import tr

from dataclasses import dataclass
from functools import lru_cache

import barcode
import qrcode

SYMBOLOGIES: dict[str, str] = {
    "code128": "Code 128",
    "ean13": "EAN-13",
    "ean8": "EAN-8",
    "code39": "Code 39",
    "upca": "UPC-A",
}


@lru_cache(maxsize=256)
def qr_matrix(data: str) -> tuple[tuple[bool, ...], ...]:
    """Matriz de módulos del QR (sin zona de silencio)."""
    qr = qrcode.QRCode(border=0, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(data or " ")
    qr.make(fit=True)
    return tuple(tuple(bool(v) for v in row) for row in qr.get_matrix())


@dataclass(frozen=True)
class BarcodeModules:
    bars: str        # cadena de '1'/'0', un carácter por módulo
    text: str        # texto legible (con dígito de control si aplica)


class BarcodeError(ValueError):
    """Datos no válidos para la simbología elegida."""


@lru_cache(maxsize=256)
def barcode_modules(data: str, symbology: str) -> BarcodeModules:
    try:
        cls = barcode.get_barcode_class(symbology)
        kwargs = {"add_checksum": False} if symbology == "code39" else {}
        code = cls(data, **kwargs)
        bars = "".join(code.build())
        text = code.get_fullcode()
    except Exception as exc:  # python-barcode lanza varios tipos
        raise BarcodeError(tr("Invalid data for {sym}: {error}", sym=SYMBOLOGIES.get(symbology, symbology), error=exc)) from exc
    return BarcodeModules(bars=bars, text=str(text))
