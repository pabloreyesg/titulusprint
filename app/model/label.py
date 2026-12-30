"""Modelo de etiqueta compartido entre frontend y backend (CONTRATO — no cambiar sin acordar).

Todas las medidas de posición/tamaño están en milímetros, origen arriba-izquierda
de la etiqueta en su orientación de diseño. El backend convierte a puntos según `dpi`.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal, Union

Align = Literal["left", "center", "right"]


def _id() -> str:
    return uuid.uuid4().hex[:8]


@dataclass
class TextElement:
    text: str = "Texto"
    x_mm: float = 1.0
    y_mm: float = 1.0
    width_mm: float = 20.0          # caja de texto; el texto se ajusta (wrap) a este ancho
    height_mm: float = 8.0
    font_family: str = "Arial"      # nombre de familia; backend la resuelve con list_fonts()
    font_size_pt: float = 12.0
    bold: bool = False
    italic: bool = False
    underline: bool = False
    align: Align = "left"
    rotation_deg: float = 0.0       # rotación alrededor del centro de la caja
    invert: bool = False            # texto blanco sobre fondo negro
    valign: Literal["top", "middle", "bottom"] = "top"
    # "wrap": ajusta líneas al ancho y recorta lo que no cabe en alto.
    # "shrink": como wrap, pero reduce font_size_pt (mín. 4 pt) hasta que TODO quepa en la caja.
    fit: Literal["wrap", "shrink"] = "shrink"
    id: str = field(default_factory=_id)
    type: Literal["text"] = "text"


@dataclass
class ImageElement:
    path: str = ""                  # ruta absoluta al archivo de imagen
    x_mm: float = 1.0
    y_mm: float = 1.0
    width_mm: float = 10.0
    height_mm: float = 10.0
    keep_aspect: bool = True
    dither: bool = True             # True: Floyd-Steinberg (fotos); False: umbral (logos)
    threshold: int = 128            # 0-255, usado cuando dither=False
    rotation_deg: float = 0.0
    id: str = field(default_factory=_id)
    type: Literal["image"] = "image"


@dataclass
class QRElement:
    data: str = "https://example.com"
    x_mm: float = 1.0
    y_mm: float = 1.0
    size_mm: float = 10.0           # cuadrado
    id: str = field(default_factory=_id)
    type: Literal["qr"] = "qr"


@dataclass
class BarcodeElement:
    data: str = "123456789012"
    symbology: str = "code128"      # code128 | ean13 | ean8 | code39 | upca
    x_mm: float = 1.0
    y_mm: float = 1.0
    width_mm: float = 30.0
    height_mm: float = 8.0
    show_text: bool = True
    id: str = field(default_factory=_id)
    type: Literal["barcode"] = "barcode"


@dataclass
class ShapeElement:
    shape: Literal["rect", "line", "ellipse"] = "rect"
    x_mm: float = 0.0
    y_mm: float = 0.0
    width_mm: float = 10.0
    height_mm: float = 5.0
    stroke_mm: float = 0.3
    filled: bool = False
    id: str = field(default_factory=_id)
    type: Literal["shape"] = "shape"


Element = Union[TextElement, ImageElement, QRElement, BarcodeElement, ShapeElement]
_TYPES = {"text": TextElement, "image": ImageElement, "qr": QRElement,
          "barcode": BarcodeElement, "shape": ShapeElement}


@dataclass
class LabelDocument:
    width_mm: float = 50.0          # ancho de la etiqueta (TSPL SIZE ancho; a lo ancho del cabezal)
    height_mm: float = 30.0         # alto de la etiqueta (TSPL SIZE alto; dirección de avance)
    dpi: int = 203
    gap_mm: float = 3.0             # separación entre etiquetas (0 = papel continuo)
    elements: list[Element] = field(default_factory=list)
    name: str = "Sin título"

    # --- serialización (formato de plantilla .plabel = JSON) ---
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "LabelDocument":
        els = [_TYPES[e["type"]](**e) for e in d.get("elements", [])]
        rest = {k: v for k, v in d.items() if k != "elements"}
        return cls(elements=els, **rest)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), "utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "LabelDocument":
        return cls.from_dict(json.loads(Path(path).read_text("utf-8")))


@dataclass
class LabelPreset:
    name: str
    width_mm: float
    height_mm: float
    gap_mm: float = 3.0


PRESETS = [
    LabelPreset("50 × 30 mm (PT-260)", 50, 30),
    # Tamaños comunes en otras impresoras TSPL genéricas (experimental)
    LabelPreset("4 × 6 in (shipping)", 101.6, 152.4),
    LabelPreset("100 × 150 mm", 100, 150),
    LabelPreset("4 × 3 in", 101.6, 76.2),
    LabelPreset("60 × 40 mm", 60, 40),
    LabelPreset("58 × 40 mm", 58, 40),
    LabelPreset("2 × 1 in", 50.8, 25.4),
    LabelPreset("40 × 30 mm", 40, 30),
    LabelPreset("50 × 25 mm", 50, 25),
    LabelPreset("40 × 20 mm", 40, 20),
    LabelPreset("12 × 30 mm", 30, 12),
    LabelPreset("12 × 40 mm", 40, 12),
    LabelPreset("15 × 30 mm", 30, 15),
    LabelPreset("15 × 40 mm", 40, 15),
    LabelPreset("15 × 50 mm", 50, 15),
    LabelPreset("Continuo 15 mm", 60, 15, gap_mm=0),
]
