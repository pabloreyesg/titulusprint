"""Backend simulado que implementa el Protocol `PrinterBackend`.

Se usa cuando el backend real no está disponible (ImportError) o cuando se
define la variable de entorno PRINTLABEL_FAKE=1. También lo usan los tests.
Respeta el contrato: los métodos lentos devuelven Futures y los callbacks de
estado se invocan desde un hilo distinto al de la UI.
"""
from __future__ import annotations

from app.i18n import tr

import os
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.backend.api import ConnState, DeviceInfo, PrinterStatus, PrintOptions, Transport
from app.model.label import (BarcodeElement, ImageElement, LabelDocument, QRElement,
                             ShapeElement, TextElement)
from app.ui.codes import BarcodeError, barcode_modules, qr_matrix

FAKE_FONTS = ["Arial", "Helvetica", "Courier New", "Times New Roman", "Verdana", "Georgia"]

_EXAMPLE_DEVICES = [
    DeviceInfo("ble", "5A1C2B3D-0000-4E2F-9A1B-PT260000001", "PT-260", -58),
    DeviceInfo("usb", "/dev/cu.usbserial-PT260" if sys.platform != "win32" else "COM3",
               "PT-260 (USB)", None),
    DeviceInfo("mock", "mock://simulada", "Simulated printer", None),   # nombre traducido en scan()
]


CANCELLED_MESSAGE = "Printing cancelled"   # tr() al emitirlo


class _Cancelled(Exception):
    """Señal interna de cancelación (no sale del backend)."""


class FakeBackend:
    """Implementación falsa y thread-safe del backend."""

    def __init__(self, delay_s: float = 0.6, fail_connect: bool = False) -> None:
        self._delay = delay_s
        self._fail_connect = fail_connect
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="fake-backend")
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[PrinterStatus], None]] = []
        self._status = PrinterStatus(ConnState.DISCONNECTED, message=tr("Disconnected"))
        self._cancel = threading.Event()
        self.printed: list[tuple[LabelDocument, PrintOptions]] = []   # para tests
        self._profile = "pt260_tspl"

    # ------------------------------------------- extras opcionales (perfiles)
    def list_profiles(self) -> list[str]:
        return ["pt260_tspl", "generico_esc"]

    def set_profile(self, name: str) -> None:
        if name not in self.list_profiles():
            raise ValueError(tr("Unknown profile: {name}", name=name))
        self._profile = name

    def get_profile(self) -> str:
        return self._profile

    # ------------------------------------------------------------- estado
    def status(self) -> PrinterStatus:
        with self._lock:
            return replace(self._status)

    def on_status(self, callback: Callable[[PrinterStatus], None]) -> None:
        with self._lock:
            self._callbacks.append(callback)

    def _set_status(self, **changes: object) -> None:
        with self._lock:
            self._status = replace(self._status, **changes)  # type: ignore[arg-type]
            st = replace(self._status)
            cbs = list(self._callbacks)
        for cb in cbs:
            try:
                cb(st)
            except Exception:  # un callback roto no debe tumbar el backend
                pass

    # ------------------------------------------------------- conexión
    def scan(self, transports: tuple[Transport, ...] = ("ble", "usb"),
             timeout_s: float = 6.0) -> Future[list[DeviceInfo]]:
        def job() -> list[DeviceInfo]:
            time.sleep(min(self._delay, timeout_s))
            return [replace(d, name=tr(d.name)) if d.transport == "mock" else d
                    for d in _EXAMPLE_DEVICES if d.transport in transports]
        return self._pool.submit(job)

    def connect(self, device: DeviceInfo) -> Future[None]:
        def job() -> None:
            self._set_status(state=ConnState.CONNECTING, device=device,
                             message=tr("Connecting to {name}…", name=device.name), progress=None)
            time.sleep(self._delay)
            if self._fail_connect:
                self._set_status(state=ConnState.ERROR, device=None,
                                 message=tr("Could not connect (simulated)"))
                raise ConnectionError(tr("Could not connect to {name}", name=device.name))
            self._set_status(state=ConnState.CONNECTED, battery_pct=87,
                             message=tr("Connected to {name}", name=device.name))
        return self._pool.submit(job)

    def disconnect(self) -> Future[None]:
        def job() -> None:
            time.sleep(self._delay / 4)
            self._set_status(state=ConnState.DISCONNECTED, device=None, battery_pct=None,
                             message=tr("Disconnected"), progress=None)
        return self._pool.submit(job)

    # ----------------------------------------------------- impresión
    def print_label(self, doc: LabelDocument, options: PrintOptions) -> Future[None]:
        return self.print_batch([doc], options)

    def print_batch(self, docs: list[LabelDocument], options: PrintOptions) -> Future[None]:
        self._cancel.clear()

        def job() -> None:
            if self.status().state not in (ConnState.CONNECTED,):
                raise RuntimeError(tr("The printer is not connected"))
            total = max(1, len(docs) * options.copies)
            done = 0
            self._set_status(state=ConnState.PRINTING, progress=0.0, message=tr("Printing…"))
            try:
                for doc in docs:
                    self.render(doc)
                    for _ in range(options.copies):
                        for _step in range(4):
                            if self._cancel.is_set():
                                raise _Cancelled()
                            time.sleep(self._delay / 8)
                        done += 1
                        self.printed.append((doc, options))
                        self._set_status(progress=done / total,
                                         message=tr("Printing {done}/{total}…", done=done, total=total))
            except _Cancelled:
                # Contrato (igual que el backend real): cancelar termina el Future con None.
                self._set_status(state=ConnState.CONNECTED, progress=None,
                                 message=tr(CANCELLED_MESSAGE))
                return
            self._set_status(state=ConnState.CONNECTED, progress=None,
                             message=tr("Print finished ({n} label(s))", n=total))
        return self._pool.submit(job)

    def cancel(self) -> None:
        self._cancel.set()

    # ----------------------------------------------------- render
    def list_fonts(self) -> list[str]:
        return list(FAKE_FONTS)

    def render(self, doc: LabelDocument) -> Image.Image:
        return render_document(doc)


# =================================================================== render
def _mm(v: float, dpi: int) -> int:
    return int(round(v * dpi / 25.4))


def render_document(doc: LabelDocument) -> Image.Image:
    """Renderizado sencillo con Pillow (aproximación del backend real)."""
    dpi = doc.dpi
    w, h = max(1, _mm(doc.width_mm, dpi)), max(1, _mm(doc.height_mm, dpi))
    canvas = Image.new("L", (w, h), 255)
    for el in doc.elements:
        try:
            if isinstance(el, TextElement):
                _paste_rotated(canvas, _render_text(el, dpi), el, dpi)
            elif isinstance(el, ImageElement):
                tile = _render_image(el, dpi)
                if tile is not None:
                    _paste_rotated(canvas, tile, el, dpi)
            elif isinstance(el, QRElement):
                _draw_qr(canvas, el, dpi)
            elif isinstance(el, BarcodeElement):
                _draw_barcode(canvas, el, dpi)
            elif isinstance(el, ShapeElement):
                _draw_shape(canvas, el, dpi)
        except Exception:
            continue  # un elemento defectuoso no impide el resto
    return canvas.point(lambda p: 255 if p >= 128 else 0).convert("1", dither=Image.Dither.NONE)


def _paste_rotated(canvas: Image.Image, tile: Image.Image, el: TextElement | ImageElement,
                   dpi: int) -> None:
    """Pega `tile` (L, tinta=0) con su centro en el centro de la caja del elemento."""
    ink = ImageOps.invert(tile)  # máscara: 255 = tinta
    if el.rotation_deg:
        ink = ink.rotate(-el.rotation_deg, expand=True, resample=Image.Resampling.BICUBIC)
    cx = _mm(el.x_mm + el.width_mm / 2, dpi)
    cy = _mm(el.y_mm + el.height_mm / 2, dpi)
    canvas.paste(0, (cx - ink.width // 2, cy - ink.height // 2), ink)


@lru_cache(maxsize=1)
def _font_index() -> dict[str, Path]:
    dirs = [Path("/System/Library/Fonts/Supplemental"), Path("/System/Library/Fonts"),
            Path("/Library/Fonts"), Path.home() / "Library/Fonts",
            Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
            Path("/usr/share/fonts"), Path.home() / ".fonts"]
    index: dict[str, Path] = {}
    for d in dirs:
        if d.is_dir():
            for p in d.rglob("*"):
                if p.suffix.lower() in (".ttf", ".otf", ".ttc"):
                    index.setdefault(p.stem.replace(" ", "").lower(), p)
    return index


@lru_cache(maxsize=64)
def _font_file(family: str, bold: bool, italic: bool) -> str | None:
    by_name = _font_index()
    base = family.replace(" ", "").lower()
    style = ("bolditalic" if bold and italic else "bold" if bold else "italic" if italic else "")
    for key in (base + style, base):
        if key in by_name:
            return str(by_name[key])
    for stem, p in by_name.items():
        if stem.startswith(base):
            return str(p)
    return None


def _load_font(el: TextElement, dpi: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    size_px = max(4, int(round(el.font_size_pt * dpi / 72)))
    path = _font_file(el.font_family, el.bold, el.italic)
    if path:
        try:
            return ImageFont.truetype(path, size_px)
        except OSError:
            pass
    return ImageFont.load_default(size=size_px)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont | ImageFont.FreeTypeFont,
          max_w: int) -> list[str]:
    lines: list[str] = []
    for para in text.split("\n"):
        words, cur = para.split(" "), ""
        for word in words:
            trial = f"{cur} {word}" if cur else word
            if cur and draw.textlength(trial, font=font) > max_w:
                lines.append(cur)
                cur = word
            else:
                cur = trial
        lines.append(cur)
    return lines


def _render_text(el: TextElement, dpi: int) -> Image.Image:
    w, h = max(1, _mm(el.width_mm, dpi)), max(1, _mm(el.height_mm, dpi))
    bg, fg = (0, 255) if el.invert else (255, 0)
    img = Image.new("L", (w, h), bg)
    draw = ImageDraw.Draw(img)
    size = el.font_size_pt
    while True:
        font = _load_font(replace(el, font_size_pt=size), dpi)
        ascent, descent = font.getmetrics() if hasattr(font, "getmetrics") else (font.size, 0)
        line_h = ascent + descent
        lines = _wrap(draw, el.text, font, w)
        too_big = line_h * len(lines) > h or any(draw.textlength(ln, font=font) > w for ln in lines)
        if not too_big or getattr(el, "fit", "wrap") != "shrink" or size <= 4:
            break
        size = max(4.0, size - 0.5)
    total = line_h * len(lines)
    valign = getattr(el, "valign", "top")
    y = 0 if valign == "top" else (h - total) // 2 if valign == "middle" else h - total
    for line in lines:
        lw = draw.textlength(line, font=font)
        x = {"left": 0, "center": (w - lw) / 2, "right": w - lw}[el.align]
        draw.text((x, y), line, fill=fg, font=font)
        if el.underline:
            uy = y + ascent + max(1, descent // 3)
            draw.line([(x, uy), (x + lw, uy)], fill=fg, width=max(1, line_h // 14))
        y += line_h
    return img


def _render_image(el: ImageElement, dpi: int) -> Image.Image | None:
    if not el.path or not Path(el.path).is_file():
        return None
    w, h = max(1, _mm(el.width_mm, dpi)), max(1, _mm(el.height_mm, dpi))
    src = Image.open(el.path)
    if src.mode in ("RGBA", "LA", "P"):
        src = src.convert("RGBA")
        white = Image.new("RGBA", src.size, (255, 255, 255, 255))
        src = Image.alpha_composite(white, src)
    src = src.convert("L")
    out = Image.new("L", (w, h), 255)
    if el.keep_aspect:
        scale = min(w / src.width, h / src.height)
        src = src.resize((max(1, int(src.width * scale)), max(1, int(src.height * scale))),
                         Image.Resampling.LANCZOS)
    else:
        src = src.resize((w, h), Image.Resampling.LANCZOS)
    if el.dither:
        bw = src.convert("1").convert("L")
    else:
        bw = src.point(lambda p: 255 if p >= el.threshold else 0)
    out.paste(bw, ((w - bw.width) // 2, (h - bw.height) // 2))
    return out


def _draw_qr(canvas: Image.Image, el: QRElement, dpi: int) -> None:
    m = qr_matrix(el.data)
    n = len(m)
    size = _mm(el.size_mm, dpi)
    x0, y0 = _mm(el.x_mm, dpi), _mm(el.y_mm, dpi)
    draw = ImageDraw.Draw(canvas)
    for r, row in enumerate(m):
        for c, v in enumerate(row):
            if v:
                draw.rectangle([x0 + c * size // n, y0 + r * size // n,
                                x0 + (c + 1) * size // n - 1, y0 + (r + 1) * size // n - 1], fill=0)


def _draw_barcode(canvas: Image.Image, el: BarcodeElement, dpi: int) -> None:
    draw = ImageDraw.Draw(canvas)
    x0, y0 = _mm(el.x_mm, dpi), _mm(el.y_mm, dpi)
    w, h = _mm(el.width_mm, dpi), _mm(el.height_mm, dpi)
    try:
        mods = barcode_modules(el.data, el.symbology)
    except BarcodeError:
        draw.rectangle([x0, y0, x0 + w, y0 + h], outline=0)
        draw.line([x0, y0, x0 + w, y0 + h], fill=0)
        return
    text_h = int(h * 0.28) if el.show_text else 0
    bar_h = h - text_h
    n = len(mods.bars)
    for i, b in enumerate(mods.bars):
        if b != "0":
            draw.rectangle([x0 + i * w // n, y0, x0 + (i + 1) * w // n - 1, y0 + bar_h], fill=0)
    if el.show_text and text_h > 2:
        font = ImageFont.load_default(size=max(6, int(text_h * 0.9)))
        tw = draw.textlength(mods.text, font=font)
        draw.text((x0 + (w - tw) / 2, y0 + bar_h), mods.text, fill=0, font=font)


def _draw_shape(canvas: Image.Image, el: ShapeElement, dpi: int) -> None:
    draw = ImageDraw.Draw(canvas)
    box = [_mm(el.x_mm, dpi), _mm(el.y_mm, dpi),
           _mm(el.x_mm + el.width_mm, dpi) - 1, _mm(el.y_mm + el.height_mm, dpi) - 1]
    sw = max(1, _mm(el.stroke_mm, dpi))
    if el.shape == "line":
        draw.line(box, fill=0, width=sw)
    elif el.shape == "ellipse":
        draw.ellipse(box, fill=0 if el.filled else None, outline=0, width=sw)
    else:
        draw.rectangle(box, fill=0 if el.filled else None, outline=0, width=sw)
