"""QA: renderizado (app/backend/render.py) contra la especificación."""
from __future__ import annotations

import math
from pathlib import Path

import pytest
import qrcode
from PIL import Image, ImageDraw

from app.backend.render import _box_px, doc_size_px, render_document, text_layout
from app.backend.service import PrinterService
from app.model.label import (PRESETS, BarcodeElement, ImageElement, LabelDocument, QRElement,
                             ShapeElement, TextElement)

DPI = 203


def ink(img: Image.Image) -> int:
    """Número de píxeles negros."""
    return img.convert("L").histogram()[0]


def ink_bbox(img: Image.Image) -> tuple[int, int, int, int] | None:
    return Image.eval(img.convert("L"), lambda v: 255 - v).getbbox()


def px(mm: float) -> int:
    return int(round(mm * DPI / 25.4))


def render(*els, **doc_kw) -> Image.Image:  # noqa: ANN002, ANN003
    return render_document(LabelDocument(elements=list(els), **doc_kw))


# ------------------------------------------------------------------ tamaños / modo
@pytest.mark.parametrize("w,h,size", [
    (50, 30, (400, 240)), (40, 30, (320, 240)), (15, 40, (120, 320)), (1, 1, (8, 8)),
    (30, 12, (240, 96)), (60, 15, (480, 120)),
])
def test_size_and_mode(w: float, h: float, size: tuple[int, int]) -> None:
    img = render(width_mm=w, height_mm=h)
    assert img.mode == "1" and img.size == size
    assert ink(img) == 0  # etiqueta vacía = toda blanca


def test_backend_render_is_render_document() -> None:
    s = PrinterService.__new__(PrinterService)  # render no necesita el hilo
    doc = LabelDocument(elements=[TextElement(text="X"), QRElement(x_mm=30)])
    assert PrinterService.render(s, doc).tobytes() == render_document(doc).tobytes()


@pytest.mark.parametrize("p", PRESETS, ids=[p.name for p in PRESETS])
def test_presets_render_width_multiple_of_8(p) -> None:  # noqa: ANN001
    img = render(width_mm=p.width_mm, height_mm=p.height_mm, gap_mm=p.gap_mm)
    assert img.width % 8 == 0
    assert img.width >= p.width_mm * DPI / 25.4 - 0.5
    assert img.height == round(p.height_mm * DPI / 25.4)


# Regresión de BUG-1 (corregido y verificado por QA)
def test_width_formula_matches_contract() -> None:
    for w in (50.05, 50.1, 50.4, 40.1):
        exp = math.ceil(math.ceil(w * DPI / 25.4) / 8) * 8
        assert doc_size_px(LabelDocument(width_mm=w))[0] == exp, w


# ------------------------------------------------------------------------- texto
def test_regression_app_printlabel_one_line() -> None:
    el = TextElement(text="App PrintLabel", font_size_pt=14, bold=True, width_mm=30,
                     height_mm=8, x_mm=0, y_mm=0)
    lay = text_layout(el, DPI)
    assert el.fit == "shrink"
    assert lay.lines == ["App PrintLabel"] and lay.fits
    img = render(el)
    bb = ink_bbox(img)
    assert bb is not None
    x0, y0, x1, y1 = bb
    box = _box_px(0, 0, 30, 8, DPI)
    assert x1 <= box[2] and y1 <= box[3]                 # dentro de la caja
    assert x1 - x0 > box[2] * 0.6                         # una sola línea ancha, no partida
    assert y1 - y0 < box[3]                               # cabe en alto
    # todo el texto queda en una banda de una sola línea
    assert y1 - y0 <= lay.line_h


def test_shrink_reduces_in_half_point_steps_and_is_maximal() -> None:
    el = TextElement(text="uno dos tres cuatro cinco seis siete ocho", width_mm=20,
                     height_mm=8, font_size_pt=12, x_mm=0, y_mm=0)
    lay = text_layout(el, DPI)
    assert lay.fits
    chosen_pt = None
    # buscar el tamaño de la serie 12, 11.5, ... que produce ese size_px
    for k in range(0, 17):
        pt = 12 - 0.5 * k
        if max(1, round(pt * DPI / 72)) == lay.size_px:
            chosen_pt = pt
            break
    assert chosen_pt is not None
    bigger = TextElement(**{**el.__dict__, "font_size_pt": chosen_pt + 0.5, "fit": "wrap"})
    from app.backend.render import _layout_text
    w, h = _box_px(0, 0, 20, 8, DPI)[2:]
    assert not _layout_text(bigger, chosen_pt + 0.5, DPI, w, h, break_words=False).fits


def test_shrink_does_not_split_words() -> None:
    el = TextElement(text="Etiquetadora térmica portátil", width_mm=18, height_mm=10,
                     font_size_pt=16, x_mm=0, y_mm=0)
    lay = text_layout(el, DPI)
    assert lay.fits
    words = set(el.text.split())
    for line in lay.lines:
        assert set(line.split()) <= words


def test_shrink_never_below_min_when_it_fits() -> None:
    el = TextElement(text="Hola", width_mm=30, height_mm=10, font_size_pt=10, x_mm=0, y_mm=0)
    lay = text_layout(el, DPI)
    assert lay.size_px == round(10 * DPI / 72)  # cabe: no se reduce


def test_shrink_text_not_clipped() -> None:
    """Con shrink todo el texto debe estar dentro de la caja (nada recortado)."""
    el = TextElement(text="Uno dos tres cuatro cinco", width_mm=20, height_mm=6,
                     font_size_pt=20, x_mm=5, y_mm=5)
    img = render(el)
    x, y, w, h = _box_px(5, 5, 20, 6, DPI)
    x0, y0, x1, y1 = ink_bbox(img)
    assert x0 >= x and y0 >= y and x1 <= x + w and y1 <= y + h
    # la tinta no toca el borde inferior (indicaría recorte)
    row = img.crop((x, y + h - 1, x + w, y + h))
    assert ink(row) == 0


def test_wrap_clips_and_reports_not_fitting() -> None:
    el = TextElement(text="linea uno linea dos linea tres linea cuatro", fit="wrap",
                     width_mm=15, height_mm=5, font_size_pt=12, x_mm=0, y_mm=0)
    lay = text_layout(el, DPI)
    assert not lay.fits and len(lay.lines) > 1
    assert lay.size_px == round(12 * DPI / 72)    # wrap no reduce
    img = render(el)
    _, _, x1, y1 = ink_bbox(img)
    assert y1 <= px(5) and x1 <= px(15)            # recortado a la caja


def test_wrap_breaks_long_words_by_chars() -> None:
    el = TextElement(text="Supercalifragilisticoespialidoso", fit="wrap", width_mm=10,
                     height_mm=20, font_size_pt=10, x_mm=0, y_mm=0)
    lay = text_layout(el, DPI)
    assert len(lay.lines) >= 2 and "".join(lay.lines) == el.text


@pytest.mark.parametrize("valign", ["top", "middle", "bottom"])
def test_valign(valign: str) -> None:
    el = TextElement(text="Hi", valign=valign, x_mm=0, y_mm=0, width_mm=20, height_mm=20,
                     font_size_pt=10, fit="wrap")
    _, y0, _, y1 = ink_bbox(render(el))
    h = px(20)
    c = (y0 + y1) / 2
    if valign == "top":
        assert y0 < h * 0.15
    elif valign == "middle":
        assert abs(c - h / 2) < h * 0.08
    else:
        assert y1 > h * 0.85


@pytest.mark.parametrize("align", ["left", "center", "right"])
def test_align(align: str) -> None:
    el = TextElement(text="Hi", align=align, x_mm=0, y_mm=0, width_mm=40, height_mm=8,
                     font_size_pt=10, fit="wrap")
    x0, _, x1, _ = ink_bbox(render(el))
    w = px(40)
    if align == "left":
        assert x0 < w * 0.1
    elif align == "center":
        assert abs((x0 + x1) / 2 - w / 2) < w * 0.05
    else:
        assert x1 > w * 0.9


def test_invert_text_white_on_black() -> None:
    el = TextElement(text="AB", invert=True, x_mm=0, y_mm=0, width_mm=20, height_mm=8,
                     font_size_pt=14, fit="wrap")
    img = render(el)
    box = img.crop((0, 0, px(20), px(8)))
    total = box.width * box.height
    assert total * 0.5 < ink(box) < total     # mayormente negro, con huecos blancos (texto)
    assert ink(img) == ink(box)               # nada fuera de la caja


def test_rotated_text_90_is_vertical() -> None:
    el = TextElement(text="HORIZONTAL", rotation_deg=90, x_mm=15, y_mm=5, width_mm=20,
                     height_mm=5, font_size_pt=10, fit="wrap")
    x0, y0, x1, y1 = ink_bbox(render(el))
    assert (y1 - y0) > 2 * (x1 - x0)


def test_bold_is_heavier_than_regular() -> None:
    a = render(TextElement(text="Negrita", fit="wrap", width_mm=40, font_size_pt=12))
    b = render(TextElement(text="Negrita", fit="wrap", width_mm=40, font_size_pt=12, bold=True))
    assert ink(b) > ink(a) * 1.15


def test_unknown_font_falls_back_to_default_and_renders() -> None:
    a = render(TextElement(text="Fallback", font_family="NoExisteXYZ-QA", fit="wrap",
                           width_mm=40))
    assert ink(a) > 50


def test_multiline_newlines_respected() -> None:
    el = TextElement(text="A\nB\nC", fit="wrap", width_mm=30, height_mm=20, font_size_pt=10)
    assert text_layout(el, DPI).lines == ["A", "B", "C"]


# ------------------------------------------------------------------------ imagen
@pytest.fixture
def gradient(tmp_path: Path) -> str:
    p = tmp_path / "grad.png"
    Image.linear_gradient("L").resize((80, 80)).save(p)
    return str(p)


@pytest.fixture
def wide_logo(tmp_path: Path) -> str:
    """Logo 200x50 totalmente negro."""
    p = tmp_path / "wide.png"
    Image.new("L", (200, 50), 0).save(p)
    return str(p)


def test_image_dither_vs_threshold(gradient: str) -> None:
    d = render(ImageElement(path=gradient, x_mm=0, y_mm=0, width_mm=20, height_mm=20, dither=True))
    t = render(ImageElement(path=gradient, x_mm=0, y_mm=0, width_mm=20, height_mm=20,
                            dither=False, threshold=128))
    # umbral: corte limpio (filas superiores negras, inferiores blancas)
    s = px(20)
    assert ink(t.crop((0, 0, s, s // 4))) == s * (s // 4)
    assert ink(t.crop((0, 3 * s // 4 + 2, s, s))) == 0
    # tramado: en la franja media hay mezcla
    band = d.crop((0, s // 2 - 5, s, s // 2 + 5))
    assert 0.2 < ink(band) / (band.width * band.height) < 0.8


def test_image_threshold_value_matters(gradient: str) -> None:
    lo = render(ImageElement(path=gradient, x_mm=0, y_mm=0, width_mm=20, height_mm=20,
                             dither=False, threshold=40))
    hi = render(ImageElement(path=gradient, x_mm=0, y_mm=0, width_mm=20, height_mm=20,
                             dither=False, threshold=220))
    assert ink(hi) > ink(lo) * 2


def test_image_transparency_is_white(tmp_path: Path) -> None:
    p = tmp_path / "alpha.png"
    im = Image.new("RGBA", (40, 40), (0, 0, 0, 0))          # negro TRANSPARENTE
    ImageDraw.Draw(im).rectangle([10, 10, 29, 29], fill=(0, 0, 0, 255))
    im.save(p)
    img = render(ImageElement(path=str(p), x_mm=0, y_mm=0, width_mm=10, height_mm=10,
                              dither=False))
    s = px(10)
    total = s * s
    assert 0.15 * total < ink(img) < 0.35 * total            # solo el cuadrado central


def test_image_palette_transparency_is_white(tmp_path: Path) -> None:
    p = tmp_path / "pal.png"
    im = Image.new("P", (20, 20), 0)
    im.putpalette([0, 0, 0, 255, 255, 255] + [0] * 762)
    im.info["transparency"] = 0
    im.save(p, transparency=0)
    img = render(ImageElement(path=str(p), x_mm=0, y_mm=0, width_mm=10, height_mm=10,
                              dither=False))
    assert ink(img) == 0


def test_image_keep_aspect(wide_logo: str) -> None:
    keep = render(ImageElement(path=wide_logo, x_mm=0, y_mm=0, width_mm=20, height_mm=20,
                               dither=False, keep_aspect=True))
    x0, y0, x1, y1 = ink_bbox(keep)
    assert abs((x1 - x0) / (y1 - y0) - 4.0) < 0.1            # proporción 4:1 conservada
    assert abs((y0 + y1) / 2 - px(20) / 2) <= 1               # centrada verticalmente
    stretch = render(ImageElement(path=wide_logo, x_mm=0, y_mm=0, width_mm=20, height_mm=20,
                                  dither=False, keep_aspect=False))
    assert ink(stretch) == px(20) * px(20)


def test_image_exif_rotation(tmp_path: Path) -> None:
    p = tmp_path / "exif.jpg"
    im = Image.new("L", (100, 20), 0)
    exif = im.getexif()
    exif[0x0112] = 6        # rotar 90° al mostrar -> 20x100
    im.save(p, exif=exif)
    img = render(ImageElement(path=str(p), x_mm=0, y_mm=0, width_mm=20, height_mm=20,
                              dither=False))
    x0, y0, x1, y1 = ink_bbox(img)
    assert (y1 - y0) > 3 * (x1 - x0)


# ---------------------------------------------------------------------------- QR
def test_qr_matches_matrix_pixel_by_pixel() -> None:
    data = "https://example.com/qa?x=1"
    el = QRElement(data=data, x_mm=3, y_mm=2, size_mm=20)
    img = render(el)
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
    qr.add_data(data)
    qr.make(fit=True)
    m = qr.get_matrix()
    n = len(m)
    x, y, s, _ = _box_px(3, 2, 20, 20, DPI)
    mod = s // n
    off = (s - mod * n) // 2
    assert mod >= 2
    for r in range(n):
        for c in range(n):
            cx = x + off + c * mod + mod // 2
            cy = y + off + r * mod + mod // 2
            assert (img.getpixel((cx, cy)) == 0) == bool(m[r][c]), (r, c)


def test_qr_too_much_data_draws_placeholder() -> None:
    img = render(QRElement(data="x" * 5000, x_mm=0, y_mm=0, size_mm=10))
    s = px(10)
    assert img.getpixel((0, 0)) == 0 and img.getpixel((s // 2, s // 2)) == 0  # X
    assert img.getpixel((s // 2, 3)) != 0                                       # no relleno


# ------------------------------------------------------------- código de barras
def _bar_widths(img: Image.Image, y: int, x0: int, x1: int) -> list[int]:
    runs, cur, n = [], None, 0
    for x in range(x0, x1):
        v = img.getpixel((x, y)) == 0
        if v == cur:
            n += 1
        else:
            if cur is not None:
                runs.append((cur, n))
            cur, n = v, 1
    runs.append((cur, n))
    return runs


@pytest.mark.parametrize("sym,data", [
    ("code128", "ABC-123"), ("ean13", "590123412345"), ("ean8", "9638507"),
    ("code39", "HELLO"), ("upca", "03600029145"),
])
def test_barcode_bars_match_modules(sym: str, data: str) -> None:
    import barcode
    cls = barcode.get_barcode_class(sym)
    bc = cls(data) if sym != "code39" else cls(data, add_checksum=False)
    modules = "".join(bc.build())
    el = BarcodeElement(data=data, symbology=sym, x_mm=0, y_mm=0, width_mm=45, height_mm=10,
                        show_text=False)
    img = render(el)
    w = px(45)
    mod = w // len(modules)
    assert mod >= 1
    off = (w - mod * len(modules)) // 2
    y = px(10) // 2
    got = "".join("1" if img.getpixel((off + i * mod + mod // 2, y)) == 0 else "0"
                  for i in range(len(modules)))
    assert got == modules
    # barras de anchura entera (todas las corridas múltiplo del módulo)
    for _black, n in _bar_widths(img, y, off, off + mod * len(modules)):
        assert n % mod == 0


def test_barcode_show_text_adds_human_readable() -> None:
    a = render(BarcodeElement(data="590123412345", symbology="ean13", show_text=False,
                              x_mm=0, y_mm=0, width_mm=40, height_mm=12))
    b = render(BarcodeElement(data="590123412345", symbology="ean13", show_text=True,
                              x_mm=0, y_mm=0, width_mm=40, height_mm=12))
    h = px(12)
    bottom = (0, int(h * 0.8), px(40), h)
    assert ink(a.crop(bottom)) > ink(b.crop(bottom)) or ink(b.crop(bottom)) != ink(a.crop(bottom))
    _, _, _, yb = ink_bbox(b)
    assert yb <= h


@pytest.mark.parametrize("el", [
    BarcodeElement(data="letras", symbology="ean13"),
    BarcodeElement(data="12", symbology="ean8"),
    BarcodeElement(data="ABC", symbology="inventada"),
    BarcodeElement(data="", symbology="code128"),
    BarcodeElement(data="ñandú", symbology="code128"),
    ImageElement(path="/no/existe/qa.png"),
    ImageElement(path=""),
], ids=lambda e: f"{type(e).__name__}:{getattr(e, 'symbology', '')}:{getattr(e, 'data', getattr(e, 'path', ''))}")
def test_invalid_elements_draw_x_box(el) -> None:  # noqa: ANN001
    el.x_mm, el.y_mm = 2, 2
    img = render(el, TextElement(text="sigue", x_mm=30, y_mm=20, fit="wrap"))  # no aborta
    x, y, w, h = _box_px(2, 2, el.width_mm, el.height_mm, DPI)
    for p in [(x, y), (x + w - 1, y), (x, y + h - 1), (x + w - 1, y + h - 1),
              (x + w // 2, y + h // 2)]:
        assert img.getpixel(p) == 0, p
    assert ink(img.crop((px(30), px(20), 400, 240))) > 0      # el texto siguiente se dibujó


# Regresión de BUG-2 (corregido y verificado por QA)
@pytest.mark.parametrize("sym,data", [("ean13", "5901234123450"), ("ean8", "96385070"),
                                      ("upca", "036000291450")])
def test_wrong_check_digit_is_invalid(sym: str, data: str) -> None:
    el = BarcodeElement(data=data, symbology=sym, x_mm=2, y_mm=2, width_mm=40, height_mm=10)
    img = render(el)
    x, y, w, h = _box_px(2, 2, 40, 10, DPI)
    # recuadro con X: esquinas y centro negros, y punto medio del borde superior negro
    corners = [(x, y), (x + w - 1, y), (x, y + h - 1), (x + w - 1, y + h - 1)]
    assert all(img.getpixel(p) == 0 for p in corners)
    assert ink(img) < w * h * 0.2


# ------------------------------------------------------------------------- formas
def test_rect_outline_stroke_inside_box() -> None:
    el = ShapeElement(shape="rect", x_mm=5, y_mm=5, width_mm=20, height_mm=10, stroke_mm=0.5)
    img = render(el)
    x, y, w, h = _box_px(5, 5, 20, 10, DPI)
    assert ink_bbox(img) == (x, y, x + w, y + h)
    st = round(0.5 * DPI / 25.4)
    assert img.getpixel((x + w // 2, y + st - 1)) == 0
    assert img.getpixel((x + w // 2, y + st + 1)) != 0
    assert img.getpixel((x + w // 2, y + h // 2)) != 0


def test_filled_rect_and_ellipse() -> None:
    r = render(ShapeElement(shape="rect", filled=True, x_mm=0, y_mm=0, width_mm=10, height_mm=10))
    assert ink(r) == px(10) * px(10)
    e = render(ShapeElement(shape="ellipse", filled=True, x_mm=0, y_mm=0, width_mm=10,
                            height_mm=10))
    assert abs(ink(e) / (px(10) ** 2) - math.pi / 4) < 0.03


def test_lines_horizontal_vertical_diagonal() -> None:
    hl = render(ShapeElement(shape="line", x_mm=0, y_mm=10, width_mm=30, height_mm=0,
                             stroke_mm=0.5))
    x0, y0, x1, y1 = ink_bbox(hl)
    assert (x1 - x0, y1 - y0) == (px(30), round(0.5 * DPI / 25.4))
    vl = render(ShapeElement(shape="line", x_mm=10, y_mm=0, width_mm=0, height_mm=20,
                             stroke_mm=0.5))
    x0, y0, x1, y1 = ink_bbox(vl)
    assert (x1 - x0, y1 - y0) == (round(0.5 * DPI / 25.4), px(20))
    dl = render(ShapeElement(shape="line", x_mm=0, y_mm=0, width_mm=20, height_mm=20))
    assert dl.getpixel((px(10), px(10))) == 0


# -------------------------------------------------------------- composición
def test_elements_outside_label_are_clipped_not_crash() -> None:
    img = render(TextElement(text="fuera", x_mm=48, y_mm=28, fit="wrap"),
                 QRElement(x_mm=-5, y_mm=-5, size_mm=10),
                 ShapeElement(x_mm=45, y_mm=25, width_mm=20, height_mm=20, filled=True))
    assert img.size == (400, 240) and ink(img) > 0


def test_render_is_deterministic() -> None:
    doc = LabelDocument(elements=[TextElement(text="Det"), QRElement(x_mm=30),
                                  BarcodeElement(y_mm=20)])
    assert render_document(doc).tobytes() == render_document(doc).tobytes()


def test_z_order_later_elements_on_top() -> None:
    black = ShapeElement(shape="rect", filled=True, x_mm=0, y_mm=0, width_mm=20, height_mm=10)
    inv = TextElement(text="", invert=False, x_mm=0, y_mm=0, width_mm=20, height_mm=10)
    white_text = TextElement(text="", invert=True, x_mm=0, y_mm=0, width_mm=20, height_mm=10)
    assert ink(render(black, inv)) == px(20) * px(10)       # texto vacío no borra
    assert ink(render(white_text, black)) == px(20) * px(10)
