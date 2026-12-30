"""Elementos gráficos del lienzo. Coordenadas de escena = milímetros."""
from __future__ import annotations

from app.i18n import tr

from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QImage, QPainter, QPainterPath, QPainterPathStroker, QPen, QFontMetricsF,
                           QTransform)
from PySide6.QtWidgets import (QGraphicsItem, QGraphicsSceneHoverEvent,
                               QGraphicsSceneMouseEvent, QStyleOptionGraphicsItem, QWidget)

from app.model.label import (BarcodeElement, Element, ImageElement, QRElement, ShapeElement,
                             TextElement)
from app.ui.codes import BarcodeError, barcode_modules, qr_matrix
from app.ui.document import geometry

if TYPE_CHECKING:
    from app.ui.canvas import LabelScene

PT_TO_MM = 25.4 / 72.0
HANDLE_PX = 8.0
MIN_SIZE_MM = 1.0
INK = QColor(20, 20, 20)
ACCENT = QColor(0, 122, 255)

_image_cache: dict[str, QImage] = {}


def load_image(path: str) -> QImage | None:
    """Carga (con caché) una imagen en escala de grises, componiendo la transparencia en blanco."""
    if not path:
        return None
    if path not in _image_cache:
        img = QImage(path)
        if img.isNull():
            return None
        flat = QImage(img.size(), QImage.Format.Format_RGB32)
        flat.fill(Qt.GlobalColor.white)
        p = QPainter(flat)
        p.drawImage(0, 0, img)
        p.end()
        _image_cache[path] = flat.convertToFormat(QImage.Format.Format_Grayscale8)
    return _image_cache[path]


def clear_image_cache(path: str | None = None) -> None:
    if path is None:
        _image_cache.clear()
    else:
        _image_cache.pop(path, None)


MIN_FONT_PT = 4.0


def _text_font(el: TextElement) -> QFont:
    font = QFont(el.font_family)
    font.setPixelSize(100)
    font.setBold(el.bold)
    font.setItalic(el.italic)
    font.setUnderline(el.underline)
    return font


def text_flags(el: TextElement) -> int:
    h = {"left": Qt.AlignmentFlag.AlignLeft, "center": Qt.AlignmentFlag.AlignHCenter,
         "right": Qt.AlignmentFlag.AlignRight}.get(el.align, Qt.AlignmentFlag.AlignLeft)
    v = {"top": Qt.AlignmentFlag.AlignTop, "middle": Qt.AlignmentFlag.AlignVCenter,
         "bottom": Qt.AlignmentFlag.AlignBottom}.get(getattr(el, "valign", "top"), Qt.AlignmentFlag.AlignTop)
    return int(h | v | Qt.TextFlag.TextWordWrap)


@dataclass(frozen=True)
class TextLayout:
    size_pt: float        # tamaño efectivo (reducido si fit == "shrink")
    overflow: bool        # el texto no cabe en la caja (solo posible con fit == "wrap")


def _fits(el: TextElement, size_pt: float, fm: QFontMetricsF) -> bool:
    k = max(size_pt * PT_TO_MM, 0.01) / 100.0
    box = QRectF(0, 0, el.width_mm / k, el.height_mm / k)
    need = fm.boundingRect(box, text_flags(el), el.text or " ")
    return need.height() <= box.height() + 0.5 and need.width() <= box.width() + 0.5


def text_layout(el: TextElement) -> TextLayout:
    """Calcula el tamaño de fuente efectivo y si el texto desborda la caja."""
    fm = QFontMetricsF(_text_font(el))
    size = el.font_size_pt
    if _fits(el, size, fm):
        return TextLayout(size, False)
    if getattr(el, "fit", "wrap") != "shrink":
        return TextLayout(size, True)
    lo, hi = MIN_FONT_PT, size
    if not _fits(el, lo, fm):
        return TextLayout(lo, True)
    for _ in range(12):                 # búsqueda binaria del mayor tamaño que cabe
        mid = (lo + hi) / 2
        if _fits(el, mid, fm):
            lo = mid
        else:
            hi = mid
    return TextLayout(lo, False)


class Handle(IntEnum):
    NONE = 0
    TL = 1
    T = 2
    TR = 3
    R = 4
    BR = 5
    B = 6
    BL = 7
    L = 8


_CURSORS = {
    Handle.TL: Qt.CursorShape.SizeFDiagCursor, Handle.BR: Qt.CursorShape.SizeFDiagCursor,
    Handle.TR: Qt.CursorShape.SizeBDiagCursor, Handle.BL: Qt.CursorShape.SizeBDiagCursor,
    Handle.T: Qt.CursorShape.SizeVerCursor, Handle.B: Qt.CursorShape.SizeVerCursor,
    Handle.L: Qt.CursorShape.SizeHorCursor, Handle.R: Qt.CursorShape.SizeHorCursor,
}


class ElementItem(QGraphicsItem):
    """Representación editable de un elemento del modelo."""

    def __init__(self, element: Element) -> None:
        super().__init__()
        self.element = element
        self._w = 1.0
        self._h = 1.0
        self._handle = Handle.NONE
        self.overflow = False
        self._press_geom: tuple[float, float, float, float] | None = None
        self._press_scene = QPointF()
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
                      | QGraphicsItem.GraphicsItemFlag.ItemIsFocusable)
        self.setAcceptHoverEvents(True)
        self.sync()

    # ----------------------------------------------------------- utilidades
    @property
    def el_id(self) -> str:
        return self.element.id

    def label_scene(self) -> LabelScene | None:
        from app.ui.canvas import LabelScene
        sc = self.scene()
        return sc if isinstance(sc, LabelScene) else None

    def rotation_deg(self) -> float:
        return float(getattr(self.element, "rotation_deg", 0.0))

    def sync(self) -> None:
        """Copia geometría del modelo al item."""
        x, y, w, h = geometry(self.element)
        self.prepareGeometryChange()
        self._w, self._h = max(w, 0.0), max(h, 0.0)   # una línea puede tener alto/ancho 0
        self.setPos(x, y)
        self.setTransformOriginPoint(self._w / 2, self._h / 2)
        self.setRotation(self.rotation_deg())
        self.update()

    def rect(self) -> QRectF:
        return QRectF(0, 0, self._w, self._h)

    def _px_per_mm(self) -> float:
        sc = self.scene()
        if sc and sc.views():
            return max(sc.views()[0].transform().m11(), 0.01)
        return 4.0

    def _handle_size(self) -> float:
        return HANDLE_PX / self._px_per_mm()

    def boundingRect(self) -> QRectF:  # noqa: N802
        m = self._handle_size()
        return self.rect().adjusted(-m, -m, m, m)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        r = self.rect()
        el = self.element
        if isinstance(el, ShapeElement) and not el.filled:
            # Sin relleno: solo el contorno es «clicable», para poder seleccionar lo que hay dentro.
            tol = max(el.stroke_mm, 4.0 / self._px_per_mm())
            outline = QPainterPath()
            if el.shape == "line":
                outline.moveTo(r.topLeft())
                outline.lineTo(r.bottomRight())
            elif el.shape == "ellipse":
                outline.addEllipse(r)
            else:
                outline.addRect(r)
            stroker = QPainterPathStroker()
            stroker.setWidth(tol * 2)
            path = stroker.createStroke(outline)
        else:
            path.addRect(r)
        if self.isSelected():
            for hr in self._handle_rects().values():
                path.addRect(hr)
        return path

    def _handle_rects(self) -> dict[Handle, QRectF]:
        s = self._handle_size()
        r = self.rect()
        cx, cy = r.center().x(), r.center().y()
        pts = {
            Handle.TL: (r.left(), r.top()), Handle.T: (cx, r.top()), Handle.TR: (r.right(), r.top()),
            Handle.R: (r.right(), cy), Handle.BR: (r.right(), r.bottom()), Handle.B: (cx, r.bottom()),
            Handle.BL: (r.left(), r.bottom()), Handle.L: (r.left(), cy),
        }
        if isinstance(self.element, QRElement):
            pts = {k: v for k, v in pts.items() if k in (Handle.TL, Handle.TR, Handle.BR, Handle.BL)}
        return {k: QRectF(x - s / 2, y - s / 2, s, s) for k, (x, y) in pts.items()}

    def handle_at(self, pos: QPointF) -> Handle:
        if not self.isSelected():
            return Handle.NONE
        for h, r in self._handle_rects().items():
            if r.adjusted(-r.width() / 3, -r.height() / 3, r.width() / 3, r.height() / 3).contains(pos):
                return h
        return Handle.NONE

    # ------------------------------------------------------------- pintado
    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem,
              widget: QWidget | None = None) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        el = self.element
        if isinstance(el, TextElement):
            self._paint_text(painter, el)
        elif isinstance(el, ImageElement):
            self._paint_image(painter, el)
        elif isinstance(el, QRElement):
            self._paint_qr(painter, el)
        elif isinstance(el, BarcodeElement):
            self._paint_barcode(painter, el)
        elif isinstance(el, ShapeElement):
            self._paint_shape(painter, el)
        painter.restore()
        self._paint_selection(painter)

    def _paint_selection(self, painter: QPainter) -> None:
        px = self._px_per_mm()
        if self.isSelected():
            pen = QPen(ACCENT, 1.2 / px, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.rect())
            painter.setPen(QPen(ACCENT, 1.0 / px))
            painter.setBrush(QBrush(Qt.GlobalColor.white))
            for r in self._handle_rects().values():
                painter.drawRect(r)
        elif self.isUnderMouse():
            painter.setPen(QPen(QColor(0, 122, 255, 110), 1.0 / px))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.rect())

    def _paint_text(self, painter: QPainter, el: TextElement) -> None:
        r = self.rect()
        fg = INK
        if el.invert:
            painter.fillRect(r, INK)
            fg = QColor(Qt.GlobalColor.white)
        layout = text_layout(el)
        self.overflow = layout.overflow
        # Truco de escala: fuente de 100 px y painter escalado para que la altura
        # tipográfica corresponda exactamente al tamaño en milímetros.
        k = max(layout.size_pt * PT_TO_MM, 0.1) / 100.0
        painter.save()
        painter.setClipRect(r)
        painter.scale(k, k)
        painter.setFont(_text_font(el))
        painter.setPen(fg)
        painter.drawText(QRectF(0, 0, r.width() / k, r.height() / k), text_flags(el), el.text)
        painter.restore()
        if layout.overflow:
            px = self._px_per_mm()
            painter.setPen(QPen(QColor(220, 40, 40), 1.6 / px, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(r)
            s = 14 / px
            badge = QRectF(r.right() - s, r.top() - s * 0.5, s, s)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(220, 40, 40))
            painter.drawEllipse(badge)
            f = QFont()
            f.setPixelSize(100)
            f.setBold(True)
            painter.save()
            kk = s / 100
            painter.translate(badge.topLeft())
            painter.scale(kk, kk)
            painter.setFont(f)
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(QRectF(0, 0, 100, 100), int(Qt.AlignmentFlag.AlignCenter), "!")
            painter.restore()

    def _paint_image(self, painter: QPainter, el: ImageElement) -> None:
        r = self.rect()
        img = load_image(el.path)
        if img is None:
            self._paint_placeholder(painter, r, tr("Image"))
            return
        target = r
        if el.keep_aspect and img.width() and img.height():
            s = min(r.width() / img.width(), r.height() / img.height())
            tw, th = img.width() * s, img.height() * s
            target = QRectF(r.x() + (r.width() - tw) / 2, r.y() + (r.height() - th) / 2, tw, th)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(target, img)

    def _paint_qr(self, painter: QPainter, el: QRElement) -> None:
        m = qr_matrix(el.data)
        n = len(m)
        cell = self._w / n
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        path = QPainterPath()
        for row_i, row in enumerate(m):
            for col_i, v in enumerate(row):
                if v:
                    path.addRect(col_i * cell, row_i * cell, cell * 1.001, cell * 1.001)
        painter.fillPath(path, INK)

    def _paint_barcode(self, painter: QPainter, el: BarcodeElement) -> None:
        r = self.rect()
        try:
            mods = barcode_modules(el.data, el.symbology)
        except BarcodeError:
            self._paint_placeholder(painter, r, tr("Invalid code"))
            return
        text_h = r.height() * 0.28 if el.show_text else 0.0
        bar_h = r.height() - text_h
        n = len(mods.bars)
        mw = r.width() / n
        path = QPainterPath()
        for i, b in enumerate(mods.bars):
            if b != "0":
                path.addRect(i * mw, 0, mw * 1.001, bar_h)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillPath(path, INK)
        if el.show_text and text_h > 0:
            k = text_h / 100.0
            font = QFont("Helvetica")
            font.setPixelSize(90)
            painter.save()
            painter.translate(0, bar_h)
            painter.scale(k, k)
            painter.setFont(font)
            painter.setPen(INK)
            painter.drawText(QRectF(0, 0, r.width() / k, 100), int(Qt.AlignmentFlag.AlignCenter), mods.text)
            painter.restore()

    def _paint_shape(self, painter: QPainter, el: ShapeElement) -> None:
        r = self.rect()
        pen = QPen(INK, max(el.stroke_mm, 0.05))
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(pen)
        painter.setBrush(QBrush(INK) if el.filled else Qt.BrushStyle.NoBrush)
        half = el.stroke_mm / 2
        inner = r.adjusted(half, half, -half, -half)
        if el.shape == "line":
            painter.drawLine(r.topLeft(), r.bottomRight())
        elif el.shape == "ellipse":
            painter.drawEllipse(inner)
        else:
            painter.drawRect(inner)

    def _paint_placeholder(self, painter: QPainter, r: QRectF, text: str) -> None:
        px = self._px_per_mm()
        painter.setPen(QPen(QColor(150, 150, 150), 1 / px, Qt.PenStyle.DashLine))
        painter.setBrush(QColor(235, 235, 235))
        painter.drawRect(r)
        painter.drawLine(r.topLeft(), r.bottomRight())
        painter.drawLine(r.topRight(), r.bottomLeft())
        font = QFont()
        font.setPixelSize(100)
        k = min(r.height() * 0.3, 2.5) / 100
        painter.scale(k, k)
        painter.setFont(font)
        painter.setPen(QColor(90, 90, 90))
        painter.drawText(QRectF(0, 0, r.width() / k, r.height() / k), int(Qt.AlignmentFlag.AlignCenter), text)

    # ------------------------------------------------------------ interacción
    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value: Any) -> Any:  # noqa: N802
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self._handle == Handle.NONE:
            sc = self.label_scene()
            if sc is not None and sc.snap_enabled and self.isSelected():
                return QPointF(sc.snap(value.x()), sc.snap(value.y()))
        if change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            self.prepareGeometryChange()
        return super().itemChange(change, value)

    def hoverMoveEvent(self, event: QGraphicsSceneHoverEvent) -> None:  # noqa: N802
        h = self.handle_at(event.pos())
        if h != Handle.NONE:
            self.setCursor(_CURSORS[h])
        else:
            self.setCursor(Qt.CursorShape.SizeAllCursor if self.isSelected() else Qt.CursorShape.ArrowCursor)
        super().hoverMoveEvent(event)

    # La escena detecta el clic en un tirador (aunque haya otro item encima)
    # y delega en estos tres métodos.
    def begin_resize(self, handle: Handle, scene_pos: QPointF) -> None:
        self._handle = handle
        self._press_geom = (self.pos().x(), self.pos().y(), self._w, self._h)
        self._press_scene = scene_pos

    def is_resizing(self) -> bool:
        return self._handle != Handle.NONE

    def resize_to(self, scene_pos: QPointF, force_aspect: bool) -> None:
        if self._press_geom is None:
            return
        x, y, w, h = self._resized_geometry(scene_pos, force_aspect)
        self.prepareGeometryChange()
        self._w, self._h = w, h
        self.setPos(x, y)
        self.setTransformOriginPoint(w / 2, h / 2)
        self.update()
        sc = self.label_scene()
        if sc is not None:
            sc.geometryPreview.emit(self.el_id, x, y, w, h)

    def end_resize(self) -> None:
        self._handle = Handle.NONE
        self._press_geom = None
        sc = self.label_scene()
        if sc is not None:
            sc.commit_geometry(self, "Resize")

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        sc = self.label_scene()
        if sc is not None:
            sc.commit_moves()

    def mouseDoubleClickEvent(self, event: QGraphicsSceneMouseEvent) -> None:  # noqa: N802
        sc = self.label_scene()
        if sc is not None:
            sc.editRequested.emit(self.el_id)
        event.accept()

    def _resized_geometry(self, scene_pos: QPointF, force_aspect: bool) -> tuple[float, float, float, float]:
        assert self._press_geom is not None
        x0, y0, w0, h0 = self._press_geom
        # Delta en coordenadas locales (tiene en cuenta la rotación del item).
        inv = QTransform().rotate(-self.rotation_deg())
        d = inv.map(scene_pos - self._press_scene)
        dx, dy = d.x(), d.y()
        left, top, right, bottom = 0.0, 0.0, w0, h0
        hd = self._handle
        if hd in (Handle.TL, Handle.L, Handle.BL):
            left += dx
        if hd in (Handle.TR, Handle.R, Handle.BR):
            right += dx
        if hd in (Handle.TL, Handle.T, Handle.TR):
            top += dy
        if hd in (Handle.BL, Handle.B, Handle.BR):
            bottom += dy
        sc = self.label_scene()
        if sc is not None and sc.snap_enabled:
            left = sc.snap(x0 + left) - x0
            right = sc.snap(x0 + right) - x0
            top = sc.snap(y0 + top) - y0
            bottom = sc.snap(y0 + bottom) - y0
        is_line = isinstance(self.element, ShapeElement) and self.element.shape == "line"
        if is_line:
            # Línea: ancho o alto pueden ser 0 (no ambos). Mayús la fuerza horizontal/vertical.
            w, h = max(0.0, right - left), max(0.0, bottom - top)
            if force_aspect:
                if w >= h:
                    h = 0.0
                else:
                    w = 0.0
            if w < MIN_SIZE_MM and h < MIN_SIZE_MM:
                if w >= h:
                    w = MIN_SIZE_MM
                else:
                    h = MIN_SIZE_MM
            if hd in (Handle.TL, Handle.L, Handle.BL):
                left = w0 - w
            if hd in (Handle.TL, Handle.T, Handle.TR):
                top = h0 - h
            return round(x0 + left, 2), round(y0 + top, 2), round(w, 2), round(h, 2)
        w = max(MIN_SIZE_MM, right - left)
        h = max(MIN_SIZE_MM, bottom - top)
        keep = isinstance(self.element, QRElement) or force_aspect or (
            isinstance(self.element, ImageElement) and self.element.keep_aspect
            and hd in (Handle.TL, Handle.TR, Handle.BL, Handle.BR))
        if keep and w0 > 0 and h0 > 0:
            s = max(w / w0, h / h0)
            w, h = w0 * s, h0 * s
        if hd in (Handle.TL, Handle.L, Handle.BL):
            left = w0 - w
        if hd in (Handle.TL, Handle.T, Handle.TR):
            top = h0 - h
        return round(x0 + left, 2), round(y0 + top, 2), round(w, 2), round(h, 2)

    def current_geometry(self) -> tuple[float, float, float, float]:
        return round(self.pos().x(), 2), round(self.pos().y(), 2), round(self._w, 2), round(self._h, 2)
