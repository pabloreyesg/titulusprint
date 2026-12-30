"""Iconos vectoriales dibujados con QPainter (sin archivos externos), adaptados al tema."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication

Draw = Callable[[QPainter, QColor], None]


def _fg() -> QColor:
    return QApplication.palette().color(QPalette.ColorRole.WindowText)


def _make(draw: Draw, size: int = 64, color: QColor | None = None) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 24.0, size / 24.0)
    draw(p, color or _fg())
    p.end()
    return QIcon(pm)


def _pen(c: QColor, w: float = 1.8) -> QPen:
    pen = QPen(c, w)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _text(p: QPainter, c: QColor) -> None:
    f = QFont()
    f.setPixelSize(18)
    f.setBold(True)
    p.setFont(f)
    p.setPen(c)
    p.drawText(QRectF(0, 0, 24, 24), int(Qt.AlignmentFlag.AlignCenter), "T")


def _image(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c))
    p.drawRoundedRect(QRectF(3, 5, 18, 14), 2, 2)
    path = QPainterPath(QPointF(5, 17))
    path.lineTo(10, 11)
    path.lineTo(14, 15)
    path.lineTo(16, 13)
    path.lineTo(19, 17)
    p.drawPath(path)
    p.setBrush(c)
    p.drawEllipse(QPointF(16, 9), 1.4, 1.4)


def _qr(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c, 1.6))
    for x, y in ((3, 3), (14, 3), (3, 14)):
        p.drawRect(QRectF(x, y, 7, 7))
    p.setBrush(c)
    p.setPen(Qt.PenStyle.NoPen)
    for x, y in ((5, 5), (16, 5), (5, 16), (14, 14), (18, 18), (18, 14), (14, 18)):
        p.drawRect(QRectF(x, y, 3 if x < 14 or y < 14 else 2.2, 3 if x < 14 or y < 14 else 2.2))


def _barcode(p: QPainter, c: QColor) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(c)
    x = 3.0
    for w in (1.2, 0.6, 2, 0.6, 1.2, 2, 0.6, 1.2, 0.6, 2):
        p.drawRect(QRectF(x, 5, w, 14))
        x += w + 0.8


def _shape(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c))
    p.drawRect(QRectF(3, 3, 11, 11))
    p.setBrush(QBrush(c))
    p.drawEllipse(QRectF(11, 11, 10, 10))


def _print(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c))
    p.drawRoundedRect(QRectF(3, 9, 18, 9), 2, 2)
    p.drawRect(QRectF(7, 3, 10, 6))
    p.drawRect(QRectF(7, 14, 10, 7))


def _connect(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c))
    path = QPainterPath(QPointF(7, 7))
    path.lineTo(17, 17)
    path.lineTo(12, 21)
    path.lineTo(12, 3)
    path.lineTo(17, 7)
    path.lineTo(7, 17)
    p.drawPath(path)


def _batch(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c, 1.5))
    for i in range(3):
        p.drawRoundedRect(QRectF(3 + i * 2.5, 3 + i * 3.5, 14, 9), 1.5, 1.5)


def _preview(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c))
    path = QPainterPath(QPointF(2, 12))
    path.quadTo(12, 2, 22, 12)
    path.quadTo(12, 22, 2, 12)
    p.drawPath(path)
    p.setBrush(c)
    p.drawEllipse(QPointF(12, 12), 3, 3)


def _grid(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c, 1.2))
    for v in (4, 9.3, 14.6, 20):
        p.drawLine(QPointF(v, 4), QPointF(v, 20))
        p.drawLine(QPointF(4, v), QPointF(20, v))


def _app(p: QPainter, c: QColor) -> None:
    p.setPen(QPen(QColor(0, 90, 200), 1.2))
    p.setBrush(QColor(0, 122, 255))
    p.drawRoundedRect(QRectF(1.5, 1.5, 21, 21), 5, 5)
    p.setBrush(Qt.GlobalColor.white)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(4.5, 7, 15, 10), 1.6, 1.6)
    p.setBrush(QColor(30, 30, 30))
    x = 6.0
    for w in (0.8, 0.4, 1.2, 0.4, 0.8, 1.2, 0.4):
        p.drawRect(QRectF(x, 9, w, 6))
        x += w + 0.6
    p.drawRect(QRectF(13.5, 9, 4, 1.2))
    p.drawRect(QRectF(13.5, 11.4, 3, 1.2))
    p.drawRect(QRectF(13.5, 13.8, 4, 1.2))


def _magnifier(sign: str) -> Draw:
    def draw(p: QPainter, c: QColor) -> None:
        p.setPen(_pen(c, 1.8))
        p.drawEllipse(QPointF(10, 10), 6.5, 6.5)
        p.drawLine(QPointF(15, 15), QPointF(21, 21))
        p.drawLine(QPointF(7, 10), QPointF(13, 10))
        if sign == "+":
            p.drawLine(QPointF(10, 7), QPointF(10, 13))
    return draw


def _fit(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c, 1.8))
    for x, y, dx, dy in ((3, 3, 1, 1), (21, 3, -1, 1), (3, 21, 1, -1), (21, 21, -1, -1)):
        p.drawLine(QPointF(x, y), QPointF(x + 5 * dx, y))
        p.drawLine(QPointF(x, y), QPointF(x, y + 5 * dy))
    p.drawRect(QRectF(8, 9, 8, 6))


def _arrow(direction: int) -> Draw:
    def draw(p: QPainter, c: QColor) -> None:
        p.setPen(_pen(c, 1.9))
        path = QPainterPath()
        if direction < 0:
            path.moveTo(8, 5)
            path.lineTo(4, 9)
            path.lineTo(8, 13)
            path.moveTo(4, 9)
            path.lineTo(14, 9)
            path.quadTo(20, 9, 20, 14.5)
            path.quadTo(20, 20, 14, 20)
            path.lineTo(10, 20)
        else:
            path.moveTo(16, 5)
            path.lineTo(20, 9)
            path.lineTo(16, 13)
            path.moveTo(20, 9)
            path.lineTo(10, 9)
            path.quadTo(4, 9, 4, 14.5)
            path.quadTo(4, 20, 10, 20)
            path.lineTo(14, 20)
        p.drawPath(path)
    return draw


_DRAWERS: dict[str, Draw] = {
    "zoom_in": _magnifier("+"), "zoom_out": _magnifier("-"), "fit": _fit,
    "undo": _arrow(-1), "redo": _arrow(1),
    "text": _text, "image": _image, "qr": _qr, "barcode": _barcode, "shape": _shape,
    "print": _print, "connect": _connect, "batch": _batch, "preview": _preview, "grid": _grid,
}


def icon(name: str) -> QIcon:
    return _make(_DRAWERS[name])


def app_icon() -> QIcon:
    ic = QIcon()
    for s in (16, 32, 64, 128, 256):
        ic.addPixmap(_make(_app, s).pixmap(s, s))
    return ic


def icon_colored(name: str, color: str) -> QIcon:
    return _make(_DRAWERS[name], color=QColor(color))
