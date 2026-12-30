"""Envoltorio observable (QObject) de `LabelDocument` + comandos de deshacer.

Toda modificación del documento desde la UI pasa por un QUndoCommand de este
módulo, que a su vez llama a los métodos de `DocumentModel`, que emiten señales
para que lienzo, capas y propiedades se actualicen.
"""
from __future__ import annotations

from app.i18n import tr

import copy
from dataclasses import fields as dc_fields
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QUndoCommand

from app.model.label import (BarcodeElement, Element, ImageElement, LabelDocument, QRElement,
                             ShapeElement, TextElement)

# Textos fuente en inglés; se traducen con tr() al mostrarlos (no al importar).
ELEMENT_NAMES: dict[str, str] = {
    "text": "Text", "image": "Image", "qr": "QR", "barcode": "Barcode", "shape": "Shape",
}
SHAPE_NAMES: dict[str, str] = {"rect": "Rectangle", "ellipse": "Ellipse", "line": "Line"}


def element_label(el: Element) -> str:
    """Nombre corto para la lista de capas."""
    if isinstance(el, TextElement):
        first = el.text.splitlines()[0] if el.text else ""
        return tr("Text: {s}", s=first[:24])
    if isinstance(el, ImageElement):
        name = el.path.replace("\\", "/").rsplit("/", 1)[-1] if el.path else tr("(no file)")
        return tr("Image: {s}", s=name)
    if isinstance(el, QRElement):
        return f"QR: {el.data[:24]}"
    if isinstance(el, BarcodeElement):
        return tr("Code: {s}", s=el.data[:24])
    if isinstance(el, ShapeElement):
        return tr("Shape: {s}", s=tr(SHAPE_NAMES.get(el.shape, el.shape)))
    return tr("Element")


def geometry(el: Element) -> tuple[float, float, float, float]:
    """(x, y, ancho, alto) en mm de cualquier elemento."""
    if isinstance(el, QRElement):
        return el.x_mm, el.y_mm, el.size_mm, el.size_mm
    return el.x_mm, el.y_mm, el.width_mm, el.height_mm  # type: ignore[union-attr]


def geometry_fields(el: Element, x: float, y: float, w: float, h: float) -> dict[str, float]:
    """Campos del dataclass que representan una geometría dada."""
    if isinstance(el, QRElement):
        return {"x_mm": x, "y_mm": y, "size_mm": max(w, h)}
    return {"x_mm": x, "y_mm": y, "width_mm": w, "height_mm": h}


def snapshot(el: Element, names: list[str] | None = None) -> dict[str, Any]:
    keys = names if names is not None else [f.name for f in dc_fields(el)]
    return {k: copy.deepcopy(getattr(el, k)) for k in keys}


class DocumentModel(QObject):
    structureChanged = Signal()            # elementos añadidos/borrados/reordenados
    elementChanged = Signal(str)           # id del elemento modificado
    labelChanged = Signal()                # tamaño/separación/nombre de la etiqueta
    documentReset = Signal()               # documento sustituido por completo

    def __init__(self, doc: LabelDocument | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.doc = doc or LabelDocument()

    # --------------------------------------------------------------- consulta
    def element(self, el_id: str) -> Element | None:
        return next((e for e in self.doc.elements if e.id == el_id), None)

    def index_of(self, el_id: str) -> int:
        return next((i for i, e in enumerate(self.doc.elements) if e.id == el_id), -1)

    def ids(self) -> list[str]:
        return [e.id for e in self.doc.elements]

    # -------------------------------------------------------- modificación
    def set_document(self, doc: LabelDocument) -> None:
        self.doc = doc
        self.documentReset.emit()

    def insert(self, index: int, el: Element) -> None:
        self.doc.elements.insert(index, el)
        self.structureChanged.emit()

    def remove(self, el_id: str) -> tuple[int, Element]:
        i = self.index_of(el_id)
        el = self.doc.elements.pop(i)
        self.structureChanged.emit()
        return i, el

    def set_order(self, ids: list[str]) -> None:
        by_id = {e.id: e for e in self.doc.elements}
        self.doc.elements[:] = [by_id[i] for i in ids]
        self.structureChanged.emit()

    def update(self, el_id: str, values: dict[str, Any]) -> None:
        el = self.element(el_id)
        if el is None:
            return
        for k, v in values.items():
            setattr(el, k, copy.deepcopy(v))
        self.elementChanged.emit(el_id)

    def update_label(self, values: dict[str, Any]) -> None:
        for k, v in values.items():
            setattr(self.doc, k, v)
        self.labelChanged.emit()


# =================================================================== comandos
class AddElementsCommand(QUndoCommand):
    def __init__(self, model: DocumentModel, elements: list[Element], text: str = "Add") -> None:
        super().__init__(tr(text))
        self.model = model
        self.elements = elements
        self.indices: list[int] = []

    def redo(self) -> None:
        self.indices = []
        for el in self.elements:
            self.indices.append(len(self.model.doc.elements))
            self.model.insert(len(self.model.doc.elements), el)

    def undo(self) -> None:
        for el in reversed(self.elements):
            self.model.remove(el.id)


class RemoveElementsCommand(QUndoCommand):
    def __init__(self, model: DocumentModel, ids: list[str], text: str = "Delete") -> None:
        super().__init__(tr(text))
        self.model = model
        # Orden por índice para reinsertar en la posición original.
        self.ids = sorted(ids, key=model.index_of)
        self.removed: list[tuple[int, Element]] = []

    def redo(self) -> None:
        self.removed = [self.model.remove(i) for i in reversed(self.ids)]

    def undo(self) -> None:
        for index, el in reversed(self.removed):
            self.model.insert(index, el)


class ReorderCommand(QUndoCommand):
    def __init__(self, model: DocumentModel, new_ids: list[str], text: str = "Reorder layers") -> None:
        super().__init__(tr(text))
        self.model = model
        self.old_ids = model.ids()
        self.new_ids = new_ids

    def redo(self) -> None:
        self.model.set_order(self.new_ids)

    def undo(self) -> None:
        self.model.set_order(self.old_ids)


class ChangeElementsCommand(QUndoCommand):
    """Cambia campos de uno o varios elementos. Fusiona ediciones consecutivas
    con la misma `merge_key` (p. ej. teclear en un campo o mover con flechas)."""

    _ID = 1001

    def __init__(self, model: DocumentModel, changes: dict[str, dict[str, Any]],
                 text: str = "Change properties", merge_key: str | None = None) -> None:
        super().__init__(tr(text))
        self.model = model
        self.new = {i: dict(v) for i, v in changes.items()}
        self.old: dict[str, dict[str, Any]] = {}
        for el_id, vals in changes.items():
            el = model.element(el_id)
            if el is not None:
                self.old[el_id] = snapshot(el, list(vals))
        self.merge_key = merge_key

    def id(self) -> int:
        return self._ID if self.merge_key else -1

    def mergeWith(self, other: QUndoCommand) -> bool:  # noqa: N802 - API Qt
        if not isinstance(other, ChangeElementsCommand) or other.merge_key != self.merge_key:
            return False
        if set(other.new) != set(self.new):
            return False
        for el_id, vals in other.new.items():
            for k, v in vals.items():
                self.old[el_id].setdefault(k, other.old[el_id][k])
                self.new[el_id][k] = v
        return True

    def redo(self) -> None:
        for el_id, vals in self.new.items():
            self.model.update(el_id, vals)

    def undo(self) -> None:
        for el_id, vals in self.old.items():
            self.model.update(el_id, vals)


class ChangeLabelCommand(QUndoCommand):
    _ID = 1002

    def __init__(self, model: DocumentModel, values: dict[str, Any],
                 text: str = "Change label", merge: bool = False) -> None:
        super().__init__(tr(text))
        self.model = model
        self.new = dict(values)
        self.old = {k: getattr(model.doc, k) for k in values}
        self.merge = merge

    def id(self) -> int:
        return self._ID if self.merge else -1

    def mergeWith(self, other: QUndoCommand) -> bool:  # noqa: N802
        if not isinstance(other, ChangeLabelCommand) or not other.merge:
            return False
        for k, v in other.new.items():
            self.old.setdefault(k, other.old[k])
            self.new[k] = v
        return True

    def redo(self) -> None:
        self.model.update_label(self.new)

    def undo(self) -> None:
        self.model.update_label(self.old)
