"""Presentación del estado de conexión: colores, nombre corto, icono por transporte, etiqueta clicable."""
from __future__ import annotations

from app.i18n import tr

import re

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QMouseEvent, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from app.backend.api import ConnState, DeviceInfo, PrinterStatus

# (claro/base, oscuro/texto legible sobre fondo oscuro)
_COLORS = {
    "red": ("#D93025", "#F28B82"),
    "green": ("#1E8E3E", "#81C995"),
    "amber": ("#E37400", "#FDD663"),
}
_STATE_COLOR = {
    ConnState.DISCONNECTED: "red", ConnState.ERROR: "red", ConnState.CONNECTED: "green",
    ConnState.CONNECTING: "amber", ConnState.PRINTING: "amber",
}
TRANSPORT_LABEL = {"usb": "USB", "ble": "Bluetooth", "mock": "Simulated"}   # se traduce al mostrar


def palette_is_dark() -> bool:
    return QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128


def state_color(state: ConnState, for_text: bool = False) -> QColor:
    """Color del estado. `for_text`: versión legible como texto sobre el fondo actual."""
    light, dark = _COLORS[_STATE_COLOR.get(state, "red")]
    return QColor(dark if (for_text and palette_is_dark()) else light)


def short_name(dev: DeviceInfo | None) -> str:
    """Nombre corto para el botón: «PT-260 (USB)» → «PT260»; la simulada → «Simulada»."""
    if dev is None:
        return ""
    if dev.transport == "mock":
        return tr("Simulated")
    name = re.sub(r"\s*\(.*?\)", "", dev.name).strip() or dev.address
    first = name.split()[0] if name.split() else name
    compact = first.replace("-", "").replace("_", "")
    return compact[:12]


def status_text(st: PrinterStatus) -> str:
    dev = st.device
    tr_name = tr(TRANSPORT_LABEL.get(dev.transport, dev.transport)) if dev else ""
    name = short_name(dev)
    label = (dev.name if dev.transport == "mock" else f"{name} ({tr_name})") if dev else ""
    if st.state == ConnState.CONNECTED:
        return tr("● Connected: {name}", name=label) if dev else tr("● Connected")
    if st.state == ConnState.PRINTING:
        return tr("● Printing: {name}", name=label) if dev else tr("● Printing…")
    if st.state == ConnState.CONNECTING:
        return tr("● Connecting to {name}…", name=name) if dev else tr("● Connecting…")
    if st.state == ConnState.ERROR:
        return tr("● Connection error")
    return tr("● Not connected")


def button_text(st: PrinterStatus) -> str:
    if st.state in (ConnState.CONNECTED, ConnState.PRINTING) and st.device:
        return short_name(st.device)
    if st.state == ConnState.CONNECTING:
        return tr("Connecting…")
    return tr("Connect")


# ------------------------------------------------------------------ iconos
def _pen(c: QColor, w: float = 1.8) -> QPen:
    pen = QPen(c, w)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _draw_ble(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c))
    path = QPainterPath(QPointF(7, 7))
    for x, y in ((17, 17), (12, 21), (12, 3), (17, 7), (7, 17)):
        path.lineTo(x, y)
    p.drawPath(path)


def _draw_usb(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c))
    p.drawLine(QPointF(12, 3), QPointF(12, 19))
    p.drawLine(QPointF(12, 14), QPointF(7, 10))
    p.drawLine(QPointF(7, 10), QPointF(7, 7.5))
    p.drawLine(QPointF(12, 12), QPointF(17, 9))
    p.drawLine(QPointF(17, 9), QPointF(17, 6.5))
    p.setBrush(c)
    p.drawEllipse(QPointF(12, 20), 1.8, 1.8)
    p.drawEllipse(QPointF(7, 6.5), 1.3, 1.3)
    p.drawRect(QRectF(15.8, 4.6, 2.4, 2.4))
    path = QPainterPath(QPointF(12, 1.5))
    path.lineTo(10, 4.5)
    path.lineTo(14, 4.5)
    path.closeSubpath()
    p.drawPath(path)


def _draw_printer(p: QPainter, c: QColor) -> None:
    p.setPen(_pen(c))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(3, 9, 18, 9), 2, 2)
    p.drawRect(QRectF(7, 3, 10, 6))
    p.drawRect(QRectF(7, 14, 10, 7))


_GLYPHS = {"ble": _draw_ble, "usb": _draw_usb, "mock": _draw_printer}


def transport_icon(transport: str | None, glyph: QColor, dot: QColor | None, size: int = 64) -> QIcon:
    """Icono del transporte (impresora si no hay dispositivo) con punto de estado opcional."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 24.0, size / 24.0)
    _GLYPHS.get(transport or "", _draw_printer)(p, glyph)
    if dot is not None:
        p.setPen(QPen(QColor(255, 255, 255), 1.4))
        p.setBrush(dot)
        p.drawEllipse(QPointF(19, 19), 4, 4)
    p.end()
    return QIcon(pm)


class ClickableLabel(QLabel):
    """QLabel que emite `clicked` al pulsarlo."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)
