"""Renderizado de LabelDocument a bitmap 1-bit (lo que se imprime exactamente).

Convenciones:
- 1 mm = dpi/25.4 puntos; 1 pt tipográfico = dpi/72 puntos.
- width_mm = ancho TSPL (a lo ancho del cabezal); height_mm = dirección de avance.
- Ancho = ceil(width_mm*dpi/25.4) redondeado ARRIBA a múltiplo de 8 (bytes por fila
  enteros: 50 mm -> 400 px, 50,1 mm -> 408 px); alto = round(height_mm*dpi/25.4).
- Cada elemento se dibuja en escala de grises con antialias y se binariza al
  pegarlo: texto/formas/QR/códigos por umbral (128), imágenes según su opción.
- rotation_deg es en sentido horario (como en Qt), alrededor del centro de la caja.
- Texto: valign (top/middle/bottom) coloca el bloque de líneas en la caja; fit="wrap"
  ajusta líneas al ancho (cortando palabras demasiado largas por caracteres) y recorta
  lo que no cabe en alto; fit="shrink" (por defecto) reduce el tamaño en pasos de
  0,5 pt (mínimo 4 pt) hasta que el texto completo quepa en ancho y alto sin partir
  palabras; si ni a 4 pt cabe, usa 4 pt con el comportamiento de "wrap".
- Un elemento que falla (imagen inexistente, datos de código inválidos...) se
  dibuja como un recuadro con una X y no interrumpe el resto.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Callable

import barcode
import qrcode
from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.backend.fonts import REGISTRY
from app.model.label import (BarcodeElement, Element, ImageElement, LabelDocument,
                             QRElement, ShapeElement, TextElement)

log = logging.getLogger(__name__)

THRESHOLD = 128
Binarize = Callable[[Image.Image], Image.Image]


# --------------------------------------------------------------------------- utilidades

def mm_to_px(mm: float, dpi: int) -> float:
    """Milímetros a puntos (sin redondear)."""
    return mm * dpi / 25.4


def doc_size_px(doc: LabelDocument) -> tuple[int, int]:
    """Tamaño (ancho, alto) en puntos del bitmap de la etiqueta."""
    w_px = math.ceil(mm_to_px(doc.width_mm, doc.dpi) - 1e-9)  # tolera error de coma flotante
    w = max(8, math.ceil(w_px / 8) * 8)
    h = max(1, round(mm_to_px(doc.height_mm, doc.dpi)))
    return w, h


def list_fonts() -> list[str]:
    """Familias de fuentes instaladas (vacío si no hay ninguna; se usará la de Pillow)."""
    return REGISTRY.list_families()


def _threshold(img: Image.Image, level: int = THRESHOLD) -> Image.Image:
    return img.convert("L").point(lambda v: 255 if v >= level else 0, mode="1")


def _dither(img: Image.Image) -> Image.Image:
    return img.convert("L").convert("1", dither=Image.Dither.FLOYDSTEINBERG)


def _paste(canvas: Image.Image, ink: Image.Image, alpha: Image.Image, cx: float, cy: float,
           angle_deg: float, binarize: Binarize) -> None:
    """Rota ink/alpha alrededor de su centro, binariza y pega centrado en (cx, cy)."""
    if angle_deg % 360:
        ink = ink.rotate(-angle_deg, Image.Resampling.BICUBIC, expand=True, fillcolor=255)
        alpha = alpha.rotate(-angle_deg, Image.Resampling.BICUBIC, expand=True, fillcolor=0)
    x = int(round(cx - ink.width / 2))
    y = int(round(cy - ink.height / 2))
    canvas.paste(binarize(ink), (x, y), _threshold(alpha))


def _box_px(x_mm: float, y_mm: float, w_mm: float, h_mm: float,
            dpi: int) -> tuple[int, int, int, int]:
    """Caja en puntos (x, y, ancho, alto), ancho/alto al menos 1."""
    x = int(round(mm_to_px(x_mm, dpi)))
    y = int(round(mm_to_px(y_mm, dpi)))
    w = max(1, int(round(mm_to_px(w_mm, dpi))))
    h = max(1, int(round(mm_to_px(h_mm, dpi))))
    return x, y, w, h


def _placeholder(canvas: Image.Image, box: tuple[int, int, int, int]) -> None:
    x, y, w, h = box
    d = ImageDraw.Draw(canvas)
    d.rectangle([x, y, x + w - 1, y + h - 1], outline=0)
    d.line([x, y, x + w - 1, y + h - 1], fill=0)
    d.line([x, y + h - 1, x + w - 1, y], fill=0)


# --------------------------------------------------------------------------- texto

def _text_width(font: ImageFont.FreeTypeFont | ImageFont.ImageFont, s: str) -> float:
    return font.getlength(s) if s else 0.0


def wrap_text(text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
              max_w: float, break_words: bool = True) -> list[str]:
    """Divide en líneas que caben en max_w (respeta \\n).

    break_words=True corta por caracteres las palabras más anchas que max_w;
    con False quedan enteras (la línea puede exceder max_w).
    """
    lines: list[str] = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split(" "):
            cand = word if not cur else f"{cur} {word}"
            if _text_width(font, cand) <= max_w:
                cur = cand
                continue
            if cur:
                lines.append(cur)
                cur = ""
            # palabra sola demasiado larga: cortar por caracteres
            while break_words and word and _text_width(font, word) > max_w:
                n = 1
                while n < len(word) and _text_width(font, word[:n + 1]) <= max_w:
                    n += 1
                lines.append(word[:n])
                word = word[n:]
            cur = word
        lines.append(cur)
    return lines


def _font_metrics(font: ImageFont.FreeTypeFont | ImageFont.ImageFont) -> tuple[int, int]:
    try:
        asc, desc = font.getmetrics()  # type: ignore[union-attr]
        return int(asc), int(desc)
    except AttributeError:
        bbox = font.getbbox("Ág")
        return int(bbox[3]), 0


@dataclass
class _TextLayout:
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont
    size_px: int
    lines: list[str]
    asc: int
    desc: int
    line_h: int
    stroke: int
    fake_italic: bool
    fits: bool


def _layout_text(el: TextElement, size_pt: float, dpi: int, w: int, h: int,
                 break_words: bool, min_px: int = 1) -> _TextLayout:
    """Carga la fuente a size_pt (al menos min_px), envuelve y mide si cabe en w x h."""
    size_px = max(min_px, round(size_pt * dpi / 72.0))
    font, fake_bold, fake_italic = REGISTRY.load(el.font_family, size_px, el.bold, el.italic)
    asc, desc = _font_metrics(font)
    line_h = max(1, asc + desc)
    stroke = max(1, round(size_px / 25)) if fake_bold else 0
    avail = max(1, w - 2 * stroke)
    lines = wrap_text(el.text, font, avail, break_words=break_words)
    fits = (len(lines) * line_h <= h
            and all(_text_width(font, ln) <= avail for ln in lines))
    return _TextLayout(font, size_px, lines, asc, desc, line_h, stroke, fake_italic, fits)


MIN_SHRINK_PT = 4.0


def text_layout(el: TextElement, dpi: int) -> _TextLayout:
    """Disposición final del texto según el modo fit (ver docstring del módulo)."""
    _, _, w, h = _box_px(el.x_mm, el.y_mm, el.width_mm, el.height_mm, dpi)
    if getattr(el, "fit", "wrap") == "shrink":
        size = float(el.font_size_pt)
        min_px = math.ceil(MIN_SHRINK_PT * dpi / 72.0)  # 4 pt reales (12 px a 203 dpi)
        while True:
            lay = _layout_text(el, size, dpi, w, h, break_words=False, min_px=min_px)
            if lay.fits:
                return lay
            if size <= MIN_SHRINK_PT:
                break
            size = max(MIN_SHRINK_PT, size - 0.5)
        return _layout_text(el, MIN_SHRINK_PT, dpi, w, h, break_words=True, min_px=min_px)
    return _layout_text(el, el.font_size_pt, dpi, w, h, break_words=True)


def _render_text(canvas: Image.Image, el: TextElement, dpi: int) -> None:
    x, y, w, h = _box_px(el.x_mm, el.y_mm, el.width_mm, el.height_mm, dpi)
    lay = text_layout(el, dpi)
    font, lines, asc, desc = lay.font, lay.lines, lay.asc, lay.desc
    line_h, stroke, size_px, fake_italic = lay.line_h, lay.stroke, lay.size_px, lay.fake_italic
    block_h = len(lines) * line_h
    valign = getattr(el, "valign", "top")
    if valign == "middle":
        y0 = (h - block_h) / 2
    elif valign == "bottom":
        y0 = h - block_h
    else:
        y0 = 0.0
    if block_h > h:  # no cabe (wrap o mínimo de shrink): mostrar desde la primera línea
        y0 = 0.0

    coverage = Image.new("L", (w, h), 0)  # 255 = tinta del texto
    d = ImageDraw.Draw(coverage)
    lines = wrap_text(el.text, font, max(1, w - 2 * stroke))
    for i, line in enumerate(lines):
        top = y0 + i * line_h
        if top >= h:
            break
        lw = _text_width(font, line) + 2 * stroke
        if el.align == "center":
            lx = (w - lw) / 2
        elif el.align == "right":
            lx = w - lw
        else:
            lx = 0.0
        if line:
            d.text((lx + stroke, top), line, font=font, fill=255,
                   stroke_width=stroke, stroke_fill=255)
        if el.underline and lw > 0:
            thick = max(1, round(size_px / 16))
            uy = top + asc + max(1, round(desc * 0.4))
            d.rectangle([lx, uy, lx + lw - 1, uy + thick - 1], fill=255)

    if fake_italic:
        k = 0.2
        coverage = coverage.transform(coverage.size, Image.Transform.AFFINE,
                                      (1, k, -k * h, 0, 1, 0),
                                      resample=Image.Resampling.BICUBIC, fillcolor=0)

    full = Image.new("L", (w, h), 255)
    if el.invert:
        ink, alpha = coverage, full                     # fondo negro, texto blanco
    else:
        ink, alpha = Image.new("L", (w, h), 0), coverage  # tinta negra donde hay texto
    _paste(canvas, ink, alpha, x + w / 2, y + h / 2, el.rotation_deg, _threshold)


# --------------------------------------------------------------------------- imagen

def _load_gray(path: str) -> Image.Image:
    with Image.open(path) as src:
        img = ImageOps.exif_transpose(src)
        img.load()
    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, rgba)
    return img.convert("L")


def _render_image(canvas: Image.Image, el: ImageElement, dpi: int) -> None:
    x, y, w, h = _box_px(el.x_mm, el.y_mm, el.width_mm, el.height_mm, dpi)
    src = _load_gray(el.path)
    if el.keep_aspect:
        scale = min(w / src.width, h / src.height)
        iw, ih = max(1, round(src.width * scale)), max(1, round(src.height * scale))
    else:
        iw, ih = w, h
    pic = src.resize((iw, ih), Image.Resampling.LANCZOS)
    ink = Image.new("L", (w, h), 255)
    alpha = Image.new("L", (w, h), 0)
    ox, oy = (w - iw) // 2, (h - ih) // 2
    ink.paste(pic, (ox, oy))
    alpha.paste(255, (ox, oy, ox + iw, oy + ih))
    level = max(0, min(255, int(el.threshold)))
    binarize: Binarize = _dither if el.dither else (lambda im: _threshold(im, level))
    _paste(canvas, ink, alpha, x + w / 2, y + h / 2, el.rotation_deg, binarize)


# --------------------------------------------------------------------------- QR

def _render_qr(canvas: Image.Image, el: QRElement, dpi: int) -> None:
    x, y, s, _ = _box_px(el.x_mm, el.y_mm, el.size_mm, el.size_mm, dpi)
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
    qr.add_data(el.data)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    n = len(matrix)
    mod = s // n
    ink = Image.new("L", (s, s), 255)
    if mod >= 1:  # módulos enteros en píxeles: nítido y legible
        side = mod * n
        off = (s - side) // 2
        d = ImageDraw.Draw(ink)
        for r, row in enumerate(matrix):
            for c, v in enumerate(row):
                if v:
                    d.rectangle([off + c * mod, off + r * mod,
                                 off + (c + 1) * mod - 1, off + (r + 1) * mod - 1], fill=0)
    else:  # no cabe: escalar (probablemente ilegible, pero no falla)
        small = Image.new("L", (n, n), 255)
        small.putdata([0 if v else 255 for row in matrix for v in row])
        ink = small.resize((s, s), Image.Resampling.NEAREST)
    canvas.paste(_threshold(ink), (x, y))


# --------------------------------------------------------------------------- código de barras

_SYMBOLOGIES = {"code128": "code128", "ean13": "ean13", "ean8": "ean8",
                "code39": "code39", "upca": "upca", "upc": "upca"}


# Longitud del código completo (con dígito de control) por simbología.
_FULL_LEN = {"ean13": 13, "ean8": 8, "upca": 12}


def _check_digit(sym: str, data: str) -> None:
    """EAN-13/EAN-8/UPC-A: con la longitud sin dígito de control (12/7/11) se calcula y
    añade; si se da el código completo (13/8/12) su dígito de control debe ser correcto,
    si no -> ValueError (el elemento se dibuja como inválido)."""
    n = _FULL_LEN.get(sym)
    if n is None:
        return
    d = data.strip()
    if not d.isdigit() or len(d) not in (n - 1, n):
        raise ValueError(f"{sym.upper()} needs {n - 1} or {n} digits: {data!r}")
    if len(d) == n:
        body = [int(c) for c in d[:-1]]
        # pesos 3/1 empezando por 3 en el dígito más cercano al de control
        total = sum(v * (3 if i % 2 == 0 else 1) for i, v in enumerate(reversed(body)))
        expected = (10 - total % 10) % 10
        if expected != int(d[-1]):
            raise ValueError(f"Wrong check digit in {data!r} (should be {expected})")


def _render_barcode(canvas: Image.Image, el: BarcodeElement, dpi: int) -> None:
    """Dibuja las barras con módulos de ancho entero en píxeles (python-barcode build())."""
    x, y, w, h = _box_px(el.x_mm, el.y_mm, el.width_mm, el.height_mm, dpi)
    sym = _SYMBOLOGIES.get(el.symbology.lower())
    if sym is None:
        raise ValueError(f"Unsupported symbology: {el.symbology}")
    cls = barcode.get_barcode_class(sym)
    _check_digit(sym, el.data)
    bc = cls(el.data) if sym != "code39" else cls(el.data, add_checksum=False)
    modules = "".join(bc.build())
    human = str(bc.get_fullcode()) if el.show_text else ""

    text_h = 0
    font = None
    if human:
        size = max(6, min(round(h * 0.28), round(2.2 * dpi / 25.4)))
        font = REGISTRY.load("Arial", size)[0]
        asc, desc = _font_metrics(font)
        text_h = asc + desc
    bars_h = max(1, h - text_h)

    ink = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(ink)
    n = len(modules)
    mod = w // n
    if mod >= 1:
        off = (w - mod * n) // 2
        i = 0
        while i < n:
            if modules[i] == "1":
                j = i
                while j < n and modules[j] == "1":
                    j += 1
                d.rectangle([off + i * mod, 0, off + j * mod - 1, bars_h - 1], fill=0)
                i = j
            else:
                i += 1
    else:
        strip = Image.new("L", (n, 1), 255)
        strip.putdata([0 if c == "1" else 255 for c in modules])
        ink.paste(strip.resize((w, bars_h), Image.Resampling.NEAREST), (0, 0))
    if human and font is not None:
        tw = _text_width(font, human)
        d.text(((w - tw) / 2, bars_h), human, font=font, fill=0)
    canvas.paste(_threshold(ink), (x, y))


# --------------------------------------------------------------------------- formas

def _render_shape(canvas: Image.Image, el: ShapeElement, dpi: int) -> None:
    """rect/ellipse: trazo hacia dentro de la caja. line: de (x,y) a (x+ancho, y+alto)."""
    stroke = max(1, round(mm_to_px(el.stroke_mm, dpi)))
    d = ImageDraw.Draw(canvas)
    if el.shape == "line":
        x0, y0 = mm_to_px(el.x_mm, dpi), mm_to_px(el.y_mm, dpi)
        x1 = mm_to_px(el.x_mm + el.width_mm, dpi)
        y1 = mm_to_px(el.y_mm + el.height_mm, dpi)
        if abs(y1 - y0) < 0.5:  # horizontal: el trazo crece hacia abajo
            d.rectangle([round(x0), round(y0), max(round(x0), round(x1) - 1),
                         round(y0) + stroke - 1], fill=0)
        elif abs(x1 - x0) < 0.5:  # vertical
            d.rectangle([round(x0), round(y0), round(x0) + stroke - 1,
                         max(round(y0), round(y1) - 1)], fill=0)
        else:
            d.line([x0, y0, x1, y1], fill=0, width=stroke)
        return
    x, y, w, h = _box_px(el.x_mm, el.y_mm, el.width_mm, el.height_mm, dpi)
    rect = [x, y, x + w - 1, y + h - 1]
    if el.shape == "ellipse":
        if el.filled:
            d.ellipse(rect, fill=0)
        else:
            d.ellipse(rect, outline=0, width=stroke)
    else:
        if el.filled:
            d.rectangle(rect, fill=0)
        else:
            d.rectangle(rect, outline=0, width=stroke)


# --------------------------------------------------------------------------- API

_RENDERERS: dict[type, Callable[[Image.Image, Element, int], None]] = {
    TextElement: _render_text,      # type: ignore[dict-item]
    ImageElement: _render_image,    # type: ignore[dict-item]
    QRElement: _render_qr,          # type: ignore[dict-item]
    BarcodeElement: _render_barcode,  # type: ignore[dict-item]
    ShapeElement: _render_shape,    # type: ignore[dict-item]
}


def _element_box(el: Element, dpi: int) -> tuple[int, int, int, int]:
    if isinstance(el, QRElement):
        return _box_px(el.x_mm, el.y_mm, el.size_mm, el.size_mm, dpi)
    return _box_px(el.x_mm, el.y_mm, el.width_mm, el.height_mm, dpi)


def render_document(doc: LabelDocument) -> Image.Image:
    """Renderiza la etiqueta a imagen modo '1' (blanco=1, negro=0) de doc_size_px(doc)."""
    canvas = Image.new("1", doc_size_px(doc), 1)
    for el in doc.elements:
        fn = _RENDERERS.get(type(el))
        if fn is None:
            log.warning("Unknown element: %r", el)
            continue
        try:
            fn(canvas, el, doc.dpi)
        except Exception as e:  # noqa: BLE001 - un elemento roto no tumba la etiqueta
            log.warning("Could not render %s (%s): %s", type(el).__name__,
                        getattr(el, "id", "?"), e)
            _placeholder(canvas, _element_box(el, doc.dpi))
    return canvas


def prepare_for_head(img: Image.Image, rotation_deg: int = 0, head_dots: int | None = None,
                     offset_dots: int = 0) -> Image.Image:
    """Orienta el bitmap para el cabezal.

    rotation_deg: 0/90/180/270 en sentido horario. head_dots: si se indica, el ancho
    resultante se ajusta exactamente a ese valor centrando (relleno blanco o recorte);
    offset_dots desplaza el contenido a la derecha (+) o izquierda (-).
    """
    rot = rotation_deg % 360
    out = img.convert("1")
    if rot == 90:
        out = out.transpose(Image.Transpose.ROTATE_270)
    elif rot == 180:
        out = out.transpose(Image.Transpose.ROTATE_180)
    elif rot == 270:
        out = out.transpose(Image.Transpose.ROTATE_90)
    elif rot != 0:
        raise ValueError("rotation_deg must be a multiple of 90")
    if head_dots and out.width != head_dots:
        fitted = Image.new("1", (head_dots, out.height), 1)
        x = (head_dots - out.width) // 2 + offset_dots
        fitted.paste(out, (x, 0))
        out = fitted
    elif offset_dots:
        shifted = Image.new("1", out.size, 1)
        shifted.paste(out, (offset_dots, 0))
        out = shifted
    return out


__all__ = ["render_document", "list_fonts", "doc_size_px", "mm_to_px", "prepare_for_head",
           "wrap_text"]
