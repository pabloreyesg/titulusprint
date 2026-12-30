"""Panel izquierdo «Etiqueta»: tamaño, orientación y lista de capas."""
from __future__ import annotations

from app.i18n import tr

from typing import Any

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDoubleSpinBox, QFormLayout,
                               QGroupBox, QHBoxLayout, QListWidget, QListWidgetItem, QPushButton,
                               QVBoxLayout, QWidget)

from app.model.label import PRESETS, LabelPreset
from app.ui.document import DocumentModel, element_label
from app.ui.icons import icon

CUSTOM = "Custom…"           # se traduce al mostrarlo


# Tamaños fuera de la PT-260 (otras impresoras TSPL genéricas): experimentales.
EXPERIMENTAL_PRESET_NAMES = {"4 × 6 in (shipping)", "100 × 150 mm", "4 × 3 in", "60 × 40 mm", "58 × 40 mm", "2 × 1 in"}


def is_experimental_preset(p: LabelPreset) -> bool:
    return p.name in EXPERIMENTAL_PRESET_NAMES or p.height_mm > 48 and p.width_mm > 48


def preset_label(name: str) -> str:
    """Nombre visible de un preset (los nombres del modelo no cambian)."""
    if name.startswith("Continuo "):
        return tr("Continuous {size}", size=name[len("Continuo "):])
    return tr(name)


def _spin(lo: float, hi: float, suffix: str = " mm", step: float = 0.5) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(1)
    s.setSingleStep(step)
    s.setSuffix(suffix)
    s.setKeyboardTracking(False)
    return s


class LabelPanel(QWidget):
    labelEdited = Signal(dict, bool)            # valores, fusionar con el anterior
    selectionRequested = Signal(list)           # ids
    reorderRequested = Signal(list)             # ids en orden de dibujo (fondo → frente)
    duplicateRequested = Signal()
    deleteRequested = Signal()

    def __init__(self, model: DocumentModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.model = model

        # --- tamaño
        self.preset = QComboBox()
        self._fill_presets()
        self.width = _spin(5, 200)
        self.height = _spin(5, 200)
        self.gap = _spin(0, 20, step=0.5)
        self.orientation = QComboBox()
        self.orientation.addItem(tr("Landscape"), "landscape")
        self.orientation.addItem(tr("Portrait"), "portrait")

        size_box = QGroupBox(tr("Size"))
        form = QFormLayout(size_box)
        form.addRow(tr("Format"), self.preset)
        form.addRow(tr("Width"), self.width)
        form.addRow(tr("Height"), self.height)
        form.addRow(tr("Gap"), self.gap)
        form.addRow(tr("Orientation"), self.orientation)

        # --- capas
        self.layers = QListWidget()
        self.layers.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.layers.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.layers.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.layers.setToolTip(tr("Drag to reorder. Top = front."))
        self.btn_up = QPushButton(tr("Up"))
        self.btn_down = QPushButton(tr("Down"))
        self.btn_dup = QPushButton(tr("Duplicate"))
        self.btn_del = QPushButton(tr("Delete"))
        btns = QHBoxLayout()
        for b in (self.btn_up, self.btn_down, self.btn_dup, self.btn_del):
            btns.addWidget(b)
        layers_box = QGroupBox(tr("Layers"))
        lv = QVBoxLayout(layers_box)
        lv.addWidget(self.layers)
        lv.addLayout(btns)

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.addWidget(size_box)
        root.addWidget(layers_box, 1)

        # --- conexiones
        self.preset.activated.connect(self._preset_chosen)
        self.width.valueChanged.connect(lambda v: self._emit_size({"width_mm": v}))
        self.height.valueChanged.connect(lambda v: self._emit_size({"height_mm": v}))
        self.gap.valueChanged.connect(lambda v: self.labelEdited.emit({"gap_mm": v}, True))
        self.orientation.activated.connect(self._orientation_chosen)
        self.layers.itemSelectionChanged.connect(self._layer_selection)
        self.layers.model().rowsMoved.connect(self._rows_moved)
        self.btn_up.clicked.connect(lambda: self._move_selected(+1))
        self.btn_down.clicked.connect(lambda: self._move_selected(-1))
        self.btn_dup.clicked.connect(self.duplicateRequested)
        self.btn_del.clicked.connect(self.deleteRequested)

        model.labelChanged.connect(self.refresh_label)
        model.documentReset.connect(self.refresh_all)
        model.structureChanged.connect(self.refresh_layers)
        model.elementChanged.connect(self._element_changed)
        for w, n in ((self, "labelPanel"), (self.preset, "presetCombo"), (self.width, "labelWidthSpin"),
                     (self.height, "labelHeightSpin"), (self.gap, "labelGapSpin"),
                     (self.orientation, "orientationCombo"), (self.layers, "layersList"),
                     (self.btn_up, "btnLayerUp"), (self.btn_down, "btnLayerDown"),
                     (self.btn_dup, "btnLayerDuplicate"), (self.btn_del, "btnLayerDelete")):
            w.setObjectName(n)
        self.refresh_all()

    # ------------------------------------------------------------ refresco
    def refresh_all(self) -> None:
        self.refresh_label()
        self.refresh_layers()

    def _add_header(self, text: str) -> None:
        """Cabecera de grupo no seleccionable dentro del combo."""
        self.preset.addItem(text, "header")
        item = self.preset.model().item(self.preset.count() - 1)  # type: ignore[attr-defined]
        if item is not None:
            item.setEnabled(False)
            f = item.font()
            f.setBold(True)
            item.setFont(f)

    def _fill_presets(self) -> None:
        """Grupos: «PT-260 (verified)» arriba y «Other sizes (experimental)» abajo."""
        verified = [p for p in PRESETS if not is_experimental_preset(p)]
        experimental = [p for p in PRESETS if is_experimental_preset(p)]
        self._add_header(tr("PT-260 (verified)"))
        for p in verified:
            self.preset.addItem("  " + preset_label(p.name), p)
        if experimental:
            self.preset.insertSeparator(self.preset.count())
            self._add_header(tr("Other sizes (experimental)"))
            for p in experimental:
                self.preset.addItem("  " + preset_label(p.name), p)
        self.preset.insertSeparator(self.preset.count())
        self.preset.addItem(tr(CUSTOM), None)

    def refresh_label(self) -> None:
        d = self.model.doc
        blockers = [QSignalBlocker(w) for w in (self.width, self.height, self.gap, self.preset,
                                                self.orientation)]
        self.width.setValue(d.width_mm)
        self.height.setValue(d.height_mm)
        self.gap.setValue(d.gap_mm)
        idx = self.preset.count() - 1          # «Custom…»
        for i in range(self.preset.count()):
            p = self.preset.itemData(i)
            if not isinstance(p, LabelPreset):
                continue
            dims = {(p.width_mm, p.height_mm), (p.height_mm, p.width_mm)}
            if (d.width_mm, d.height_mm) in dims and abs(p.gap_mm - d.gap_mm) < 1e-6:
                idx = i
                break
        self.preset.setCurrentIndex(idx)
        self.orientation.setCurrentIndex(0 if d.width_mm >= d.height_mm else 1)
        del blockers

    def refresh_layers(self) -> None:
        selected = set(self.selected_ids())
        with QSignalBlocker(self.layers):
            self.layers.clear()
            for el in reversed(self.model.doc.elements):
                it = QListWidgetItem(icon(el.type), element_label(el))
                it.setData(Qt.ItemDataRole.UserRole, el.id)
                self.layers.addItem(it)
                it.setSelected(el.id in selected)
        self._update_buttons()

    def _element_changed(self, el_id: str) -> None:
        for i in range(self.layers.count()):
            it = self.layers.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == el_id:
                el = self.model.element(el_id)
                if el is not None:
                    it.setText(element_label(el))

    def selected_ids(self) -> list[str]:
        return [it.data(Qt.ItemDataRole.UserRole) for it in self.layers.selectedItems()]

    def set_selected_ids(self, ids: list[str]) -> None:
        with QSignalBlocker(self.layers):
            for i in range(self.layers.count()):
                it = self.layers.item(i)
                it.setSelected(it.data(Qt.ItemDataRole.UserRole) in ids)
        self._update_buttons()

    def _update_buttons(self) -> None:
        has = bool(self.selected_ids())
        for b in (self.btn_up, self.btn_down, self.btn_dup, self.btn_del):
            b.setEnabled(has)

    # ------------------------------------------------------------- eventos
    def _emit_size(self, values: dict[str, Any]) -> None:
        self.labelEdited.emit(values, True)

    def _preset_chosen(self, index: int) -> None:
        p = self.preset.itemData(index)
        if not isinstance(p, LabelPreset):     # «Custom…», cabecera o separador
            self.width.setFocus()
            return
        w, h = p.width_mm, p.height_mm
        if self.orientation.currentData() == "portrait" and w > h:
            w, h = h, w
        self.labelEdited.emit({"width_mm": float(w), "height_mm": float(h), "gap_mm": float(p.gap_mm)}, False)

    def _orientation_chosen(self, index: int) -> None:
        d = self.model.doc
        want_portrait = self.orientation.itemData(index) == "portrait"
        if want_portrait != (d.height_mm > d.width_mm):
            self.labelEdited.emit({"width_mm": d.height_mm, "height_mm": d.width_mm}, False)

    def _layer_selection(self) -> None:
        self._update_buttons()
        self.selectionRequested.emit(self.selected_ids())

    def _display_ids(self) -> list[str]:
        return [self.layers.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.layers.count())]

    def _rows_moved(self, *_args: object) -> None:
        self.reorderRequested.emit(list(reversed(self._display_ids())))

    def _move_selected(self, direction: int) -> None:
        """direction=+1 sube (hacia delante), -1 baja."""
        order = self.model.ids()            # fondo → frente
        sel = set(self.selected_ids())
        if not sel:
            return
        rng = range(len(order) - 2, -1, -1) if direction > 0 else range(1, len(order))
        for i in rng:
            j = i + direction
            if order[i] in sel and order[j] not in sel:
                order[i], order[j] = order[j], order[i]
        if order != self.model.ids():
            self.reorderRequested.emit(order)
