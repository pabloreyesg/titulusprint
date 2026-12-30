"""Panel derecho «Propiedades»: editor contextual del elemento seleccionado."""
from __future__ import annotations

from app.i18n import tr

from typing import Any, Callable

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QSlider, QSpinBox, QStackedWidget,
                               QToolButton, QVBoxLayout, QWidget)

from app.model.label import (BarcodeElement, Element, ImageElement, QRElement, ShapeElement,
                             TextElement)
from app.ui.canvas_items import text_layout
from app.ui.codes import SYMBOLOGIES
from app.ui.document import ELEMENT_NAMES, SHAPE_NAMES, DocumentModel, geometry, geometry_fields

IMAGE_FILTER = "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.webp)"   # tr() al usarlo


def _dspin(lo: float, hi: float, suffix: str = " mm", decimals: int = 1, step: float = 0.5) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(decimals)
    s.setSingleStep(step)
    s.setSuffix(suffix)
    s.setKeyboardTracking(False)
    return s


def _toggle(text: str, tip: str) -> QToolButton:
    b = QToolButton()
    b.setText(text)
    b.setToolTip(tip)
    b.setCheckable(True)
    b.setMinimumWidth(30)
    return b


class PropertiesPanel(QWidget):
    propertiesEdited = Signal(str, dict, str)       # id, valores, clave de fusión

    def __init__(self, model: DocumentModel, fonts: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.model = model
        self.current_id: str | None = None
        self._updating = False

        self.title = QLabel(tr("No selection"))
        self.title.setStyleSheet("font-weight: 600; font-size: 14px;")
        self.stack = QStackedWidget()
        self.empty = QLabel(tr("Select an element on the canvas\nor in the layer list."))
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.stack.addWidget(self.empty)
        self.pages: dict[str, QWidget] = {
            "text": self._build_text(fonts), "image": self._build_image(), "qr": self._build_qr(),
            "barcode": self._build_barcode(), "shape": self._build_shape(),
        }
        for page in self.pages.values():
            self.stack.addWidget(page)

        self.geom_box = QGroupBox(tr("Position and size"))
        g = QFormLayout(self.geom_box)
        self.x = _dspin(-200, 400)
        self.y = _dspin(-200, 400)
        self.w = _dspin(0.5, 400)
        self.h = _dspin(0.5, 400)
        g.addRow(tr("X"), self.x)
        g.addRow(tr("Y"), self.y)
        g.addRow(tr("Width"), self.w)
        g.addRow(tr("Height"), self.h)
        for spin, key in ((self.x, "x"), (self.y, "y"), (self.w, "w"), (self.h, "h")):
            spin.valueChanged.connect(lambda _v, k=key: self._geometry_edited(k))

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.addWidget(self.title)
        root.addWidget(self.stack)
        root.addWidget(self.geom_box)
        root.addStretch(1)

        names = {
            "propertiesPanel": self, "propTitle": self.title, "propStack": self.stack,
            "geomX": self.x, "geomY": self.y, "geomW": self.w, "geomH": self.h,
            "textContent": self.t_text, "textFont": self.t_font, "textSize": self.t_size,
            "textBold": self.t_bold, "textItalic": self.t_italic, "textUnderline": self.t_under,
            "textRotation": self.t_rot, "textInvert": self.t_invert,
            "imagePath": self.i_path, "imageKeepAspect": self.i_keep, "imageMode": self.i_mode,
            "imageThreshold": self.i_thr, "imageRotation": self.i_rot,
            "qrData": self.q_data, "qrSize": self.q_size,
            "barcodeData": self.b_data, "barcodeSymbology": self.b_sym, "barcodeShowText": self.b_text,
            "shapeType": self.s_type, "shapeStroke": self.s_stroke, "shapeFilled": self.s_fill,
        }
        for n, w in names.items():
            w.setObjectName(n)
        for b in self.t_align_group.buttons():
            b.setObjectName(f"textAlign_{b.property('align')}")
        for b in self.t_valign_group.buttons():
            b.setObjectName(f"textValign_{b.property('valign')}")
        self.t_fit.setObjectName("textFit")
        self.t_overflow.setObjectName("textOverflowWarning")
        model.elementChanged.connect(self._on_element_changed)
        model.structureChanged.connect(self._on_structure)
        model.documentReset.connect(lambda: self.set_selection([]))
        self.set_selection([])

    # ------------------------------------------------------------ páginas
    def _build_text(self, fonts: list[str]) -> QWidget:
        box = QGroupBox(tr("Text"))
        f = QFormLayout(box)
        self.t_text = QPlainTextEdit()
        self.t_text.setPlaceholderText(tr("Type the text… use {{column}} for CSV data"))
        self.t_text.setFixedHeight(80)
        self.t_font = QComboBox()
        self.t_font.setEditable(True)
        self.t_font.addItems(fonts)
        self.t_size = _dspin(4, 200, " pt", 1, 1)
        self.t_bold = _toggle(tr("B"), tr("Bold"))
        self.t_bold.setStyleSheet("font-weight: bold;")
        self.t_italic = _toggle(tr("I"), tr("Italic"))
        self.t_italic.setStyleSheet("font-style: italic;")
        self.t_under = _toggle(tr("U"), tr("Underline"))
        self.t_under.setStyleSheet("text-decoration: underline;")
        style_row = QHBoxLayout()
        for b in (self.t_bold, self.t_italic, self.t_under):
            style_row.addWidget(b)
        style_row.addStretch(1)
        self.t_align_group = QButtonGroup(self)
        align_row = QHBoxLayout()
        for key, text, tip in (("left", "⇤", tr("Align left")), ("center", "↔", tr("Center")),
                               ("right", "⇥", tr("Align right"))):
            b = _toggle(text, tip)
            b.setProperty("align", key)
            self.t_align_group.addButton(b)
            align_row.addWidget(b)
        self.t_align_group.setExclusive(True)
        align_row.addStretch(1)
        self.t_valign_group = QButtonGroup(self)
        self.t_valign_group.setExclusive(True)
        valign_row = QHBoxLayout()
        for key, text, tip in (("top", "⤒", tr("Vertical align: top")), ("middle", "↕", tr("Vertical align: middle")),
                               ("bottom", "⤓", tr("Vertical align: bottom"))):
            b = _toggle(text, tip)
            b.setProperty("valign", key)
            self.t_valign_group.addButton(b)
            valign_row.addWidget(b)
        valign_row.addStretch(1)
        self.t_fit = QCheckBox(tr("Fit text to box"))
        self.t_fit.setToolTip(tr("Shrinks the font (min. 4 pt) until all the text fits.\n"
                                 "When off, whatever does not fit is clipped (⚠ on the canvas)."))
        self.t_overflow = QLabel(tr("⚠ The text does not fit in the box and will be clipped."))
        self.t_overflow.setStyleSheet("color: #d0312d;")
        self.t_overflow.setWordWrap(True)
        self.t_overflow.setVisible(False)
        self.t_rot = _dspin(-360, 360, " °", 0, 15)
        self.t_invert = QCheckBox(tr("Invert (white on black)"))
        f.addRow(tr("Content"), self.t_text)
        f.addRow(tr("Font"), self.t_font)
        f.addRow(tr("Size"), self.t_size)
        f.addRow(tr("Style"), style_row)
        f.addRow(tr("Alignment"), align_row)
        f.addRow(tr("Vertical"), valign_row)
        f.addRow("", self.t_fit)
        f.addRow("", self.t_overflow)
        f.addRow(tr("Rotation"), self.t_rot)
        f.addRow("", self.t_invert)

        self.t_text.textChanged.connect(lambda: self._emit({"text": self.t_text.toPlainText()}, "text"))
        # Solo se aplica al confirmar (selección, Intro o pérdida de foco), no por tecla.
        self.t_font.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.t_font.activated.connect(lambda _i: self._font_committed())
        self.t_font.lineEdit().editingFinished.connect(self._font_committed)
        self.t_size.valueChanged.connect(lambda v: self._emit({"font_size_pt": v}, "size"))
        self.t_bold.toggled.connect(lambda v: self._emit({"bold": v}))
        self.t_italic.toggled.connect(lambda v: self._emit({"italic": v}))
        self.t_under.toggled.connect(lambda v: self._emit({"underline": v}))
        self.t_align_group.buttonClicked.connect(lambda b: self._emit({"align": b.property("align")}))
        self.t_valign_group.buttonClicked.connect(lambda b: self._emit({"valign": b.property("valign")}))
        self.t_fit.toggled.connect(lambda v: self._emit({"fit": "shrink" if v else "wrap"}))
        self.t_rot.valueChanged.connect(lambda v: self._emit({"rotation_deg": v}, "rot"))
        self.t_invert.toggled.connect(lambda v: self._emit({"invert": v}))
        return box

    def _build_image(self) -> QWidget:
        box = QGroupBox(tr("Image"))
        f = QFormLayout(box)
        self.i_path = QLineEdit()
        self.i_path.setReadOnly(True)
        browse = QPushButton(tr("Browse…"))
        browse.setObjectName("btnImageBrowse")
        browse.clicked.connect(self._browse_image)
        row = QHBoxLayout()
        row.addWidget(self.i_path, 1)
        row.addWidget(browse)
        self.i_keep = QCheckBox(tr("Keep aspect ratio"))
        self.i_mode = QComboBox()
        self.i_mode.addItem(tr("Dithering (photos)"), True)
        self.i_mode.addItem(tr("Threshold (logos)"), False)
        self.i_thr = QSlider(Qt.Orientation.Horizontal)
        self.i_thr.setRange(0, 255)
        self.i_thr_label = QLabel("128")
        self.i_thr_label.setMinimumWidth(28)
        thr_row = QHBoxLayout()
        thr_row.addWidget(self.i_thr, 1)
        thr_row.addWidget(self.i_thr_label)
        self.i_rot = _dspin(-360, 360, " °", 0, 15)
        f.addRow(tr("File"), row)
        f.addRow("", self.i_keep)
        f.addRow(tr("Conversion"), self.i_mode)
        f.addRow(tr("Threshold"), thr_row)
        f.addRow(tr("Rotation"), self.i_rot)

        self.i_keep.toggled.connect(lambda v: self._emit({"keep_aspect": v}))
        self.i_mode.activated.connect(lambda _i: self._emit({"dither": bool(self.i_mode.currentData())}))
        self.i_thr.valueChanged.connect(self._threshold_changed)
        self.i_rot.valueChanged.connect(lambda v: self._emit({"rotation_deg": v}, "rot"))
        return box

    def _build_qr(self) -> QWidget:
        box = QGroupBox(tr("QR code"))
        f = QFormLayout(box)
        self.q_data = QPlainTextEdit()
        self.q_data.setFixedHeight(60)
        self.q_data.setPlaceholderText(tr("URL, text or {{column}}"))
        self.q_size = _dspin(3, 200)
        f.addRow(tr("Data"), self.q_data)
        f.addRow(tr("Size"), self.q_size)
        self.q_data.textChanged.connect(lambda: self._emit({"data": self.q_data.toPlainText()}, "data"))
        self.q_size.valueChanged.connect(lambda v: self._emit({"size_mm": v}, "size"))
        return box

    def _build_barcode(self) -> QWidget:
        box = QGroupBox(tr("Barcode"))
        f = QFormLayout(box)
        self.b_data = QLineEdit()
        self.b_data.setPlaceholderText(tr("Data or {{column}}"))
        self.b_sym = QComboBox()
        for key, name in SYMBOLOGIES.items():
            self.b_sym.addItem(name, key)
        self.b_text = QCheckBox(tr("Show human-readable text"))
        f.addRow(tr("Data"), self.b_data)
        f.addRow(tr("Symbology"), self.b_sym)
        f.addRow("", self.b_text)
        self.b_data.textEdited.connect(lambda v: self._emit({"data": v}, "data"))
        self.b_sym.activated.connect(lambda _i: self._emit({"symbology": self.b_sym.currentData()}))
        self.b_text.toggled.connect(lambda v: self._emit({"show_text": v}))
        return box

    def _build_shape(self) -> QWidget:
        box = QGroupBox(tr("Shape"))
        f = QFormLayout(box)
        self.s_type = QComboBox()
        for key, name in SHAPE_NAMES.items():
            self.s_type.addItem(tr(name), key)
        self.s_stroke = _dspin(0.1, 10, " mm", 2, 0.1)
        self.s_fill = QCheckBox(tr("Filled"))
        f.addRow(tr("Type"), self.s_type)
        f.addRow(tr("Stroke"), self.s_stroke)
        f.addRow("", self.s_fill)
        self.s_type.activated.connect(lambda _i: self._shape_type_changed())
        self.s_stroke.valueChanged.connect(lambda v: self._emit({"stroke_mm": v}, "stroke"))
        self.s_fill.toggled.connect(lambda v: self._emit({"filled": v}))
        return box

    # ------------------------------------------------------------ selección
    def set_fonts(self, fonts: list[str]) -> None:
        with QSignalBlocker(self.t_font):
            cur = self.t_font.currentText()
            self.t_font.clear()
            self.t_font.addItems(fonts)
            self.t_font.setCurrentText(cur)

    def set_selection(self, ids: list[str]) -> None:
        self.current_id = ids[0] if len(ids) == 1 else None
        if len(ids) > 1:
            self.title.setText(tr("{n} elements selected", n=len(ids)))
            self.empty.setText(tr("Multiple selection: use the canvas or the arrow keys to move them."))
            self.stack.setCurrentWidget(self.empty)
            self.geom_box.setVisible(False)
            return
        el = self.model.element(self.current_id) if self.current_id else None
        if el is None:
            self.current_id = None
            self.title.setText(tr("No selection"))
            self.empty.setText(tr("Select an element on the canvas\nor in the layer list."))
            self.stack.setCurrentWidget(self.empty)
            self.geom_box.setVisible(False)
            return
        self.title.setText(tr(ELEMENT_NAMES.get(el.type, "Element")))
        self.stack.setCurrentWidget(self.pages[el.type])
        self.geom_box.setVisible(True)
        self.refresh()

    def _on_element_changed(self, el_id: str) -> None:
        if el_id == self.current_id and not self._updating:
            self.refresh()

    def _on_structure(self) -> None:
        if self.current_id and self.model.element(self.current_id) is None:
            self.set_selection([])

    def refresh(self) -> None:
        el = self.model.element(self.current_id) if self.current_id else None
        if el is None:
            return
        self._updating = True
        try:
            self._fill(el)
        finally:
            self._updating = False

    def _set(self, widget: QWidget, setter: Callable[[Any], None], value: Any) -> None:
        with QSignalBlocker(widget):
            setter(value)

    def _fill(self, el: Element) -> None:
        x, y, w, h = geometry(el)
        # Primero los límites (con señales bloqueadas) y DESPUÉS el valor: si no, una línea
        # con alto 0 se mostraría como 0,5. Una línea puede tener ancho o alto 0, no ambos.
        min_size = 0.0 if isinstance(el, ShapeElement) and el.shape == "line" else 0.5
        for spin in (self.w, self.h):
            with QSignalBlocker(spin):
                spin.setMinimum(min_size)
        for spin, v in ((self.x, x), (self.y, y), (self.w, w), (self.h, h)):
            self._set(spin, spin.setValue, v)
        is_qr = isinstance(el, QRElement)
        self.h.setEnabled(not is_qr)
        if isinstance(el, TextElement):
            if self.t_text.toPlainText() != el.text:
                self._set(self.t_text, self.t_text.setPlainText, el.text)
            self._set(self.t_font, self.t_font.setCurrentText, el.font_family)
            self._set(self.t_size, self.t_size.setValue, el.font_size_pt)
            self._set(self.t_bold, self.t_bold.setChecked, el.bold)
            self._set(self.t_italic, self.t_italic.setChecked, el.italic)
            self._set(self.t_under, self.t_under.setChecked, el.underline)
            for b in self.t_align_group.buttons():
                self._set(b, b.setChecked, b.property("align") == el.align)
            for b in self.t_valign_group.buttons():
                self._set(b, b.setChecked, b.property("valign") == el.valign)
            self._set(self.t_fit, self.t_fit.setChecked, el.fit == "shrink")
            layout = text_layout(el)
            self.t_overflow.setVisible(layout.overflow)
            if el.fit == "shrink" and layout.size_pt < el.font_size_pt - 0.05:
                self.t_size.setToolTip(tr("Effective size: {size} pt (reduced to fit)", size=f"{layout.size_pt:.1f}"))
            else:
                self.t_size.setToolTip("")
            self._set(self.t_rot, self.t_rot.setValue, el.rotation_deg)
            self._set(self.t_invert, self.t_invert.setChecked, el.invert)
        elif isinstance(el, ImageElement):
            self.i_path.setText(el.path)
            self.i_path.setToolTip(el.path)
            self._set(self.i_keep, self.i_keep.setChecked, el.keep_aspect)
            self._set(self.i_mode, self.i_mode.setCurrentIndex, 0 if el.dither else 1)
            self._set(self.i_thr, self.i_thr.setValue, el.threshold)
            self.i_thr_label.setText(str(el.threshold))
            self.i_thr.setEnabled(not el.dither)
            self._set(self.i_rot, self.i_rot.setValue, el.rotation_deg)
        elif isinstance(el, QRElement):
            if self.q_data.toPlainText() != el.data:
                self._set(self.q_data, self.q_data.setPlainText, el.data)
            self._set(self.q_size, self.q_size.setValue, el.size_mm)
        elif isinstance(el, BarcodeElement):
            if self.b_data.text() != el.data:
                self._set(self.b_data, self.b_data.setText, el.data)
            idx = self.b_sym.findData(el.symbology)
            self._set(self.b_sym, self.b_sym.setCurrentIndex, max(idx, 0))
            self._set(self.b_text, self.b_text.setChecked, el.show_text)
        elif isinstance(el, ShapeElement):
            idx = self.s_type.findData(el.shape)
            self._set(self.s_type, self.s_type.setCurrentIndex, max(idx, 0))
            self._set(self.s_stroke, self.s_stroke.setValue, el.stroke_mm)
            self._set(self.s_fill, self.s_fill.setChecked, el.filled)

    # -------------------------------------------------------------- emisión
    def _emit(self, values: dict[str, Any], merge: str = "") -> None:
        if self._updating or self.current_id is None:
            return
        el = self.model.element(self.current_id)
        if el is None:
            return
        if all(getattr(el, k, None) == v for k, v in values.items()):
            return
        key = f"{self.current_id}:{merge}" if merge else ""
        self._updating = True
        try:
            self.propertiesEdited.emit(self.current_id, values, key)
        finally:
            self._updating = False
        self.refresh()

    def _geometry_edited(self, which: str = "") -> None:
        """Escribe SOLO el campo editado (x, y, w o h); los demás no se reescriben."""
        el = self.model.element(self.current_id) if self.current_id else None
        if el is None:
            return
        x0, y0, w0, h0 = geometry(el)
        x, y, w, h = x0, y0, w0, h0
        if which == "x":
            x = self.x.value()
        elif which == "y":
            y = self.y.value()
        elif which == "w":
            w = self.w.value()
        elif which == "h":
            h = self.h.value()
        else:
            x, y, w, h = self.x.value(), self.y.value(), self.w.value(), self.h.value()
        if w <= 0 and h <= 0:      # línea degenerada: se rechaza
            self.refresh()
            return
        full = geometry_fields(el, x, y, w, h)
        before = geometry_fields(el, x0, y0, w0, h0)
        vals = {k: v for k, v in full.items() if v != before[k]}
        if vals:
            self._emit(vals, "geom")

    def _shape_type_changed(self) -> None:
        """Cambiar de línea a rect/elipse: una dimensión 0 sube a 5 mm, en el MISMO paso de deshacer."""
        el = self.model.element(self.current_id) if self.current_id else None
        if not isinstance(el, ShapeElement):
            return
        new = self.s_type.currentData()
        values: dict[str, Any] = {"shape": new}
        if new != "line":
            for key in ("width_mm", "height_mm"):
                if getattr(el, key) < 0.5:
                    values[key] = 5.0
        self._emit(values)

    def _font_committed(self) -> None:
        name = self.t_font.currentText().strip()
        if name:
            self._emit({"font_family": name})

    def _threshold_changed(self, v: int) -> None:
        self.i_thr_label.setText(str(v))
        self._emit({"threshold": v}, "thr")

    def _browse_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, tr("Choose image"), "", tr(IMAGE_FILTER))
        if path:
            self._emit({"path": path})
