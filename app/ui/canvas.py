"""Editor visual: escena (en mm) y vista con zoom, teclado, edición en línea y soltar imágenes."""
from __future__ import annotations

from app.i18n import tr

from pathlib import Path
from typing import Callable

from PIL import Image
from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QDragEnterEvent, QDragMoveEvent, QDropEvent, QFont, QImage,
                           QKeyEvent, QKeySequence, QPainter, QPainterPath, QPalette, QPen, QPixmap, QWheelEvent)
from PySide6.QtWidgets import (QApplication, QGraphicsPixmapItem, QGraphicsScene, QGraphicsSceneMouseEvent, QGraphicsView,
                               QPlainTextEdit, QWidget)

from app.model.label import LabelDocument, TextElement
from app.ui.canvas_items import PT_TO_MM, ElementItem, Handle
from app.ui.document import ChangeElementsCommand, DocumentModel, RemoveElementsCommand, geometry_fields
from PySide6.QtGui import QUndoStack

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
MARGIN_MM = 8.0


def pil_to_qimage(img: Image.Image) -> QImage:
    """Convierte una imagen PIL (cualquier modo) en QImage independiente."""
    rgb = img.convert("L")
    data = rgb.tobytes()
    q = QImage(data, rgb.width, rgb.height, rgb.width, QImage.Format.Format_Grayscale8)
    return q.copy()


class LabelScene(QGraphicsScene):
    editRequested = Signal(str)                                   # doble clic en un elemento
    geometryPreview = Signal(str, float, float, float, float)     # durante el arrastre

    def __init__(self, model: DocumentModel, undo: QUndoStack, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.model = model
        self.undo = undo
        self.items_by_id: dict[str, ElementItem] = {}
        self._resizing: ElementItem | None = None
        self.grid_visible = True
        self.snap_enabled = True
        self.grid_mm = 1.0
        self.preview_mode = False
        self.head_width_mm: float | None = None     # ancho del cabezal del perfil activo
        self.render_fn: Callable[[LabelDocument], Image.Image] | None = None
        self._preview_item = QGraphicsPixmapItem()
        self._preview_item.setZValue(10_000)
        self._preview_item.setTransformationMode(Qt.TransformationMode.FastTransformation)
        self._preview_item.setVisible(False)
        self.addItem(self._preview_item)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_timer.timeout.connect(self.refresh_preview)

        model.structureChanged.connect(self.rebuild)
        model.documentReset.connect(self.rebuild)
        model.elementChanged.connect(self._on_element_changed)
        model.labelChanged.connect(self._on_label_changed)
        self.rebuild()

    # ---------------------------------------------------------- sincronía
    def label_rect(self) -> QRectF:
        return QRectF(0, 0, self.model.doc.width_mm, self.model.doc.height_mm)

    def _update_scene_rect(self) -> None:
        self.setSceneRect(self.label_rect().adjusted(-MARGIN_MM, -MARGIN_MM, MARGIN_MM, MARGIN_MM))

    def rebuild(self) -> None:
        selected = set(self.selected_ids())
        self._resizing = None
        self.blockSignals(True)
        for item in self.items_by_id.values():
            self.removeItem(item)
        self.items_by_id.clear()
        for z, el in enumerate(self.model.doc.elements):
            item = ElementItem(el)
            item.setZValue(z)
            item.setVisible(not self.preview_mode)
            self.addItem(item)
            self.items_by_id[el.id] = item
            if el.id in selected:
                item.setSelected(True)
        self.blockSignals(False)
        self._update_scene_rect()
        self.selectionChanged.emit()
        self.schedule_preview()
        self.update()

    def _on_element_changed(self, el_id: str) -> None:
        item = self.items_by_id.get(el_id)
        if item is not None:
            item.sync()
        self.schedule_preview()

    def _on_label_changed(self) -> None:
        self._update_scene_rect()
        self.schedule_preview()
        self.update()

    # --------------------------------------------------------- selección
    def selected_ids(self) -> list[str]:
        ids = [i.el_id for i in self.selectedItems() if isinstance(i, ElementItem)]
        order = self.model.ids()
        return sorted(ids, key=lambda i: order.index(i) if i in order else 0)

    def select_ids(self, ids: list[str]) -> None:
        self.blockSignals(True)
        self.clearSelection()
        for i in ids:
            if i in self.items_by_id:
                self.items_by_id[i].setSelected(True)
        self.blockSignals(False)
        self.selectionChanged.emit()

    # --------------------------------------------------- tiradores de tamaño
    def handle_hit(self, scene_pos: QPointF) -> tuple[ElementItem, Handle] | None:
        for item in sorted((i for i in self.selectedItems() if isinstance(i, ElementItem)),
                           key=lambda i: -i.zValue()):
            h = item.handle_at(item.mapFromScene(scene_pos))
            if h != Handle.NONE:
                return item, h
        return None

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and not self.preview_mode:
            hit = self.handle_hit(event.scenePos())
            if hit is not None:
                self._resizing = hit[0]
                hit[0].begin_resize(hit[1], event.scenePos())
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:  # noqa: N802
        if self._resizing is not None:
            self._resizing.resize_to(event.scenePos(),
                                     bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:  # noqa: N802
        if self._resizing is not None:
            item, self._resizing = self._resizing, None
            item.end_resize()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # ------------------------------------------------------------- edición
    def snap(self, v: float) -> float:
        return round(v / self.grid_mm) * self.grid_mm if self.grid_mm > 0 else v

    def commit_moves(self) -> None:
        """Convierte el arrastre de los items en un comando de deshacer."""
        changes: dict[str, dict[str, float]] = {}
        for item in self.items_by_id.values():
            el = item.element
            x, y = round(item.pos().x(), 2), round(item.pos().y(), 2)
            if abs(x - el.x_mm) > 1e-6 or abs(y - el.y_mm) > 1e-6:
                changes[el.id] = {"x_mm": x, "y_mm": y}
        if changes:
            self.undo.push(ChangeElementsCommand(self.model, changes, "Move"))

    def commit_geometry(self, item: ElementItem, text: str) -> None:
        x, y, w, h = item.current_geometry()
        vals = geometry_fields(item.element, x, y, w, h)
        if any(abs(getattr(item.element, k) - v) > 1e-6 for k, v in vals.items()):
            self.undo.push(ChangeElementsCommand(self.model, {item.el_id: vals}, text))
        else:
            item.sync()

    def nudge(self, dx: float, dy: float) -> None:
        ids = self.selected_ids()
        if not ids:
            return
        changes = {}
        for i in ids:
            el = self.model.element(i)
            if el is not None:
                changes[i] = {"x_mm": round(el.x_mm + dx, 2), "y_mm": round(el.y_mm + dy, 2)}
        self.undo.push(ChangeElementsCommand(self.model, changes, "Move", merge_key="nudge"))

    def delete_selected(self) -> None:
        ids = self.selected_ids()
        if ids:
            self.undo.push(RemoveElementsCommand(self.model, ids))

    # ------------------------------------------------- vista previa 1-bit
    def set_preview_mode(self, on: bool) -> None:
        self.preview_mode = on
        for item in self.items_by_id.values():
            item.setVisible(not on)
        self._preview_item.setVisible(on)
        if on:
            self.refresh_preview()
        self.update()

    def schedule_preview(self) -> None:
        if self.preview_mode:
            self._preview_timer.start()

    def refresh_preview(self) -> None:
        if not self.preview_mode or self.render_fn is None:
            return
        try:
            img = self.render_fn(self.model.doc)
        except Exception as exc:  # el render no debe romper la edición
            self._preview_item.setPixmap(QPixmap())
            self._preview_item.setToolTip(f"Error al renderizar: {exc}")
            return
        pm = QPixmap.fromImage(pil_to_qimage(img))
        self._preview_item.setPixmap(pm)
        if pm.width() > 0:
            self._preview_item.setScale(self.model.doc.width_mm / pm.width())
        self._preview_item.setPos(0, 0)

    # -------------------------------------------------------------- fondo
    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        pal = QApplication.palette()
        bg = pal.color(QPalette.ColorRole.Window)
        painter.fillRect(rect, bg.darker(108) if bg.lightness() > 128 else bg.lighter(125))
        lr = self.label_rect()
        px = max(painter.worldTransform().m11(), 0.01)
        shadow = lr.translated(0.6, 0.6)
        painter.fillRect(shadow, QColor(0, 0, 0, 50))
        painter.fillRect(lr, Qt.GlobalColor.white)
        if self.grid_visible and not self.preview_mode and self.grid_mm * px >= 4:
            painter.setPen(QPen(QColor(0, 0, 0, 22), 0))
            step = self.grid_mm
            x = step
            while x < lr.width():
                major = abs((x / 5) - round(x / 5)) < 1e-6
                painter.setPen(QPen(QColor(0, 0, 0, 45 if major else 18), 0))
                painter.drawLine(QPointF(x, 0), QPointF(x, lr.height()))
                x += step
            y = step
            while y < lr.height():
                major = abs((y / 5) - round(y / 5)) < 1e-6
                painter.setPen(QPen(QColor(0, 0, 0, 45 if major else 18), 0))
                painter.drawLine(QPointF(0, y), QPointF(lr.width(), y))
                y += step

    def set_head_width(self, mm: float | None) -> None:
        self.head_width_mm = mm
        self.update()

    def exceeds_head(self) -> bool:
        """La etiqueta es más ancha que el cabezal (esa zona no se imprimirá)."""
        return bool(self.head_width_mm) and self.model.doc.width_mm > (self.head_width_mm or 0) + 0.05

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        lr = self.label_rect()
        if self.exceeds_head():
            # Zona fuera del cabezal: rayada en rojo y con un aviso.
            hw = float(self.head_width_mm or 0)
            zone = QRectF(hw, 0, lr.width() - hw, lr.height())
            painter.save()
            painter.fillRect(zone, QColor(217, 48, 37, 40))
            brush = QBrush(QColor(217, 48, 37, 140), Qt.BrushStyle.BDiagPattern)
            t = brush.transform()
            t.scale(1 / max(painter.worldTransform().m11(), 0.01), 1 / max(painter.worldTransform().m11(), 0.01))
            brush.setTransform(t)
            painter.fillRect(zone, brush)
            painter.setPen(QPen(QColor(217, 48, 37), 0, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(hw, -1), QPointF(hw, lr.height() + 1))
            font = QFont()
            font.setPixelSize(100)
            font.setBold(True)
            k = min(1.6, max(0.8, zone.width() / 6)) / 100
            painter.translate(zone.left() + 0.5, 0.5)
            painter.scale(k, k)
            painter.setFont(font)
            painter.setPen(QColor(190, 30, 20))
            painter.drawText(QRectF(0, 0, (zone.width() - 1) / k, (zone.height() - 1) / k),
                             int(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap),
                             tr("⚠ Outside the printhead ({w} mm)", w=f"{hw:g}"))
            painter.restore()
        # Lo que sobresale de la etiqueta no se imprime: se atenúa con el color de fondo.
        bg = QApplication.palette().color(QPalette.ColorRole.Window)
        veil = QColor(bg.darker(108) if bg.lightness() > 128 else bg.lighter(125))
        veil.setAlpha(190)
        outside = QPainterPath()
        outside.addRect(rect.united(lr.adjusted(-1, -1, 1, 1)))
        inner = QPainterPath()
        inner.addRect(lr)
        painter.fillPath(outside.subtracted(inner), veil)
        painter.setPen(QPen(QColor(120, 120, 120), 0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(lr)
        if self.preview_mode:
            font = QFont()
            font.setPixelSize(100)
            painter.save()
            k = 2.2 / 100
            painter.translate(lr.left(), lr.bottom() + 1)
            painter.scale(k, k)
            painter.setFont(font)
            painter.setPen(QColor(200, 60, 60))
            painter.drawText(QPointF(0, 90), tr("Print preview (1-bit)"))
            painter.restore()


class LabelView(QGraphicsView):
    zoomChanged = Signal(float)
    imagesDropped = Signal(list, float, float)        # rutas, x_mm, y_mm

    MIN_ZOOM, MAX_ZOOM = 0.5, 40.0

    def __init__(self, scene: LabelScene, parent: QWidget | None = None) -> None:
        super().__init__(scene, parent)
        self.label_scene = scene
        self._zoom = 1.0
        screen = QApplication.primaryScreen()
        dpi = screen.logicalDotsPerInch() if screen else 96.0
        self.px_per_mm_real = dpi / 25.4
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
                            | QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setAcceptDrops(True)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self._editor: QPlainTextEdit | None = None
        self._editing_id: str | None = None
        scene.editRequested.connect(self.start_text_edit)
        self.auto_fit = True     # modo «Ajustar»: se reajusta al cambiar el tamaño de la vista
        self.set_zoom(6.0, manual=False)

    # ---------------------------------------------------------------- zoom
    @property
    def zoom(self) -> float:
        return self._zoom

    def set_zoom(self, z: float, manual: bool = True) -> None:
        """`manual`: el usuario fijó el zoom (desactiva el reajuste automático al redimensionar)."""
        if manual:
            self.auto_fit = False
        z = max(self.MIN_ZOOM, min(self.MAX_ZOOM, z))
        self._zoom = z
        s = self.px_per_mm_real * z
        self.setTransform(self.transform().fromScale(s, s))
        self.zoomChanged.emit(z)

    def zoom_in(self) -> None:
        self.set_zoom(self._zoom * 1.25)

    def zoom_out(self) -> None:
        self.set_zoom(self._zoom / 1.25)

    def zoom_fit(self) -> None:
        r = self.label_scene.label_rect().adjusted(-3, -3, 3, 3)
        vw, vh = max(self.viewport().width(), 50), max(self.viewport().height(), 50)
        z = min(vw / (r.width() * self.px_per_mm_real), vh / (r.height() * self.px_per_mm_real))
        self.set_zoom(z, manual=False)
        self.auto_fit = True
        self.centerOn(self.label_scene.label_rect().center())

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        if self.auto_fit:
            self.zoom_fit()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
            self.zoom_in() if event.angleDelta().y() > 0 else self.zoom_out()
            event.accept()
            return
        super().wheelEvent(event)

    # ------------------------------------------------------------- teclado
    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        sc = self.label_scene
        step = 5.0 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else (
            sc.grid_mm if sc.snap_enabled else 0.5)
        moves = {Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0),
                 Qt.Key.Key_Up: (0, -step), Qt.Key.Key_Down: (0, step)}
        key = Qt.Key(event.key())
        if key in moves and sc.selected_ids():
            sc.nudge(*moves[key])
            event.accept()
            return
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and sc.selected_ids():
            sc.delete_selected()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.SelectAll):
            sc.select_ids(sc.model.ids())
            return
        super().keyPressEvent(event)

    # ------------------------------------------------ edición de texto en línea
    def start_text_edit(self, el_id: str) -> None:
        el = self.label_scene.model.element(el_id)
        item = self.label_scene.items_by_id.get(el_id)
        if not isinstance(el, TextElement) or item is None:
            return
        self.finish_text_edit(commit=True)
        rect = self.mapFromScene(item.sceneBoundingRect()).boundingRect()
        ed = QPlainTextEdit(self.viewport())
        ed.setPlainText(el.text)
        font = QFont(el.font_family)
        font.setPixelSize(max(8, int(el.font_size_pt * PT_TO_MM * self.transform().m11())))
        font.setBold(el.bold)
        font.setItalic(el.italic)
        ed.setFont(font)
        ed.setGeometry(rect.adjusted(0, 0, 0, max(0, 40 - rect.height())))
        ed.setStyleSheet("QPlainTextEdit { background: rgba(255,255,255,235); color: #111;"
                         " border: 2px solid #007aff; border-radius: 3px; }")
        ed.setToolTip(tr("Ctrl/⌘+Enter or click outside to apply · Esc to cancel"))
        ed.installEventFilter(self)
        ed.selectAll()
        ed.show()
        ed.setFocus()
        self._editor, self._editing_id = ed, el_id

    def finish_text_edit(self, commit: bool) -> None:
        ed, el_id = self._editor, self._editing_id
        if ed is None or el_id is None:
            return
        self._editor, self._editing_id = None, None
        text = ed.toPlainText()
        ed.removeEventFilter(self)
        ed.hide()
        ed.deleteLater()
        el = self.label_scene.model.element(el_id)
        if commit and isinstance(el, TextElement) and text != el.text:
            self.label_scene.undo.push(
                ChangeElementsCommand(self.label_scene.model, {el_id: {"text": text}}, tr("Edit text")))
        self.setFocus()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self._editor:
            if event.type() == QEvent.Type.KeyPress:
                ke: QKeyEvent = event  # type: ignore[assignment]
                if ke.key() == Qt.Key.Key_Escape:
                    self.finish_text_edit(commit=False)
                    return True
                if ke.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and ke.modifiers() & (
                        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
                    self.finish_text_edit(commit=True)
                    return True
            elif event.type() == QEvent.Type.FocusOut:
                QTimer.singleShot(0, lambda: self.finish_text_edit(commit=True))
        return super().eventFilter(obj, event)

    # -------------------------------------------------------- arrastrar y soltar
    @staticmethod
    def _image_paths(event: QDropEvent | QDragEnterEvent | QDragMoveEvent) -> list[str]:
        md = event.mimeData()
        if not md.hasUrls():
            return []
        return [u.toLocalFile() for u in md.urls()
                if u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in IMAGE_SUFFIXES]

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if self._image_paths(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # noqa: N802
        if self._image_paths(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        paths = self._image_paths(event)
        if not paths:
            event.ignore()
            return
        p = self.mapToScene(event.position().toPoint())
        self.imagesDropped.emit(paths, p.x(), p.y())
        event.acceptProposedAction()
