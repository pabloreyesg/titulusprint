"""Tests del renderizado de etiquetas."""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from app.backend.render import (doc_size_px, list_fonts, prepare_for_head, render_document,
                                wrap_text)
from app.backend.fonts import default_font
from app.model.label import (BarcodeElement, ImageElement, LabelDocument, QRElement,
                             ShapeElement, TextElement)


def black_count(img: Image.Image) -> int:
    return img.convert("L").histogram()[0]


@pytest.mark.parametrize("w,h,expected", [
    (50, 30, (400, 240)),   # PT-260: 50 bytes/fila
    (40, 30, (320, 240)),
    (15, 40, (120, 320)),
    (12, 30, (96, 240)),
    (1, 1, (8, 8)),
])
def test_doc_size(w: float, h: float, expected: tuple[int, int]) -> None:
    doc = LabelDocument(width_mm=w, height_mm=h)
    assert doc_size_px(doc) == expected
    img = render_document(doc)
    assert img.mode == "1" and img.size == expected
    assert img.width % 8 == 0
    assert black_count(img) == 0


@pytest.fixture
def photo(tmp_path: Path) -> str:
    img = Image.linear_gradient("L").resize((64, 32)).convert("RGBA")
    p = tmp_path / "foto.png"
    img.save(p)
    return str(p)


def test_every_element_type_renders(photo: str, caplog: pytest.LogCaptureFixture) -> None:
    # QA: antes solo comprobaba "hay tinta", lo que también cumple el recuadro con X de un
    # elemento roto; ahora además exige que no se registre ningún fallo de renderizado.
    els = [
        TextElement(text="Hola mundo con texto largo que se parte", bold=True, italic=True,
                    underline=True, align="center", width_mm=30, height_mm=12),
        TextElement(text="Inv", invert=True, rotation_deg=45, x_mm=30, y_mm=15),
        ImageElement(path=photo, x_mm=2, y_mm=15, width_mm=12, height_mm=12, dither=True),
        ImageElement(path=photo, x_mm=15, y_mm=15, width_mm=12, height_mm=12, dither=False,
                     keep_aspect=False, rotation_deg=90),
        QRElement(data="https://example.com", x_mm=35, y_mm=1, size_mm=12),
        *[BarcodeElement(data=d, symbology=s, x_mm=1, y_mm=1, width_mm=30, height_mm=8)
          for s, d in [("code128", "ABC-123"), ("ean13", "590123412345"), ("ean8", "9638507"),
                       ("code39", "HELLO"), ("upca", "03600029145")]],
        ShapeElement(shape="rect"), ShapeElement(shape="ellipse", filled=True),
        ShapeElement(shape="line", height_mm=0), ShapeElement(shape="line", width_mm=0),
        ShapeElement(shape="line", x_mm=5, y_mm=5, width_mm=10, height_mm=10),
    ]
    for el in els:
        caplog.clear()
        with caplog.at_level("WARNING", logger="app.backend.render"):
            img = render_document(LabelDocument(elements=[el]))
        assert img.size == (400, 240)
        assert black_count(img) > 0, el
        assert not caplog.records, (el, [r.getMessage() for r in caplog.records])


def test_unknown_font_falls_back() -> None:
    doc = LabelDocument(elements=[TextElement(text="Fallback", font_family="NoExisteXYZ")])
    assert black_count(render_document(doc)) > 0


# QA: test_broken_elements_draw_placeholder eliminado (solo comprobaba "hay tinta");
# sustituido por tests/qa/test_qa_render.py::test_invalid_elements_draw_x_box.


def test_invert_fills_box() -> None:
    doc = LabelDocument(elements=[TextElement(text="", invert=True, x_mm=0, y_mm=0,
                                              width_mm=10, height_mm=5)])
    img = render_document(doc)
    assert img.getpixel((5, 5)) == 0 and img.getpixel((200, 200)) != 0


def test_qr_is_square_and_crisp() -> None:
    img = render_document(LabelDocument(elements=[QRElement(x_mm=0, y_mm=0, size_mm=20)]))
    x0, y0, x1, y1 = Image.eval(img.convert("L"), lambda v: 255 - v).getbbox()
    assert x1 - x0 == y1 - y0 and x1 <= 160 and y1 <= 160  # cuadrado, dentro de 20 mm
    assert img.getpixel((x0, y0)) == 0  # esquina del patrón de posición (sin borde)


def test_wrap_text() -> None:
    f = default_font(20)
    lines = wrap_text("uno dos tres cuatro\nsupercalifragilistico", f, 60)
    assert len(lines) >= 4
    assert all(f.getlength(line) <= 60 for line in lines)


def test_list_fonts() -> None:
    fonts = list_fonts()
    assert isinstance(fonts, list)
    assert all(isinstance(f, str) and not f.startswith(".") for f in fonts)


def test_prepare_for_head() -> None:
    img = Image.new("1", (16, 8), 1)
    img.putpixel((0, 0), 0)
    assert prepare_for_head(img).size == (16, 8)
    rot = prepare_for_head(img, 90)                 # horario: (0,0) -> esquina sup. derecha
    assert rot.size == (8, 16) and rot.getpixel((7, 0)) == 0
    padded = prepare_for_head(img, 0, head_dots=32)
    assert padded.size == (32, 8) and padded.getpixel((8, 0)) == 0
    cropped = prepare_for_head(img, 0, head_dots=8)
    assert cropped.size == (8, 8)
