"""Diálogo «Imprimir lote desde CSV»."""
from __future__ import annotations

from app.i18n import tr

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QSettings, QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QFormLayout, QGroupBox,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListView,
                               QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSpinBox,
                               QTableWidget, QVBoxLayout, QWidget)

from app.model.label import LabelDocument
from app.ui.batch import (DELIMITERS, SINGLE_COLUMN, build_batch, default_mapping, detect_delimiter,
                          placeholders, read_csv)
from app.ui.bridge import BackendBridge, error_text
from app.ui.print_dialog import PrintDialog, preview_pixmap

UNASSIGNED = "(unassigned)"   # tr() al mostrar


class BatchDialog(QDialog):
    def __init__(self, bridge: BackendBridge, doc: LabelDocument, settings: QSettings,
                 parent: QWidget | None = None, open_connect: Callable[[], None] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Print batch from CSV"))
        self.resize(720, 560)
        self.bridge = bridge
        self.doc = doc
        self.settings = settings
        self.open_connect = open_connect
        self.columns: list[str] = []
        self.rows: list[dict[str, str]] = []
        self.fields = placeholders(doc)

        self.path = QLineEdit()
        self.path.setReadOnly(True)
        self.path.setPlaceholderText(tr("Choose a CSV file with a header row"))
        browse = QPushButton(tr("Choose CSV…"))
        browse.clicked.connect(self.choose_csv)
        self.delim = QComboBox()
        self.delim.addItem(tr("Automatic"), None)
        for d, name in DELIMITERS.items():
            self.delim.addItem(tr(name), d)
        self.delim.addItem(tr("Single column"), SINGLE_COLUMN)
        self.delim.setToolTip(tr("CSV column separator"))
        self.delim_info = QLabel()
        top = QHBoxLayout()
        top.addWidget(self.path, 1)
        top.addWidget(browse)
        top.addWidget(QLabel(tr("Separator:")))
        top.addWidget(self.delim)
        top.addWidget(self.delim_info)
        self.info = QLabel()
        self.info.setWordWrap(True)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([tr("Field in the label"), tr("CSV column")])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        map_box = QGroupBox(tr("Field mapping"))
        mv = QVBoxLayout(map_box)
        mv.addWidget(self.table)

        self.n_preview = QSpinBox()
        self.n_preview.setRange(1, 50)
        self.n_preview.setValue(6)
        self.preview = QListWidget()
        self.preview.setViewMode(QListView.ViewMode.IconMode)
        self.preview.setIconSize(QSize(200, 120))
        self.preview.setResizeMode(QListView.ResizeMode.Adjust)
        self.preview.setSpacing(8)
        self.preview.setMovement(QListView.Movement.Static)
        prev_box = QGroupBox(tr("Preview"))
        pv = QVBoxLayout(prev_box)
        pf = QFormLayout()
        pf.addRow(tr("Labels to show"), self.n_preview)
        pv.addLayout(pf)
        pv.addWidget(self.preview)

        self.btn_print = QPushButton(tr("Print batch…"))
        self.btn_print.setDefault(True)
        close = QPushButton(tr("Close"))
        close.clicked.connect(self.reject)
        btns = QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(close)
        btns.addWidget(self.btn_print)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.info)
        lay.addWidget(map_box, 1)
        lay.addWidget(prev_box, 2)
        lay.addLayout(btns)

        self.delim.setObjectName("csvDelimiter")
        self.delim_info.setObjectName("csvDelimiterDetected")
        self.delim.activated.connect(lambda _i: self.reload_csv())
        for w, n in ((self, "batchDialog"), (self.path, "csvPath"), (browse, "btnChooseCsv"),
                     (self.info, "batchInfo"), (self.table, "mappingTable"), (self.n_preview, "previewCount"),
                     (self.preview, "batchPreview"), (self.btn_print, "btnBatchPrint")):
            w.setObjectName(n)
        self.n_preview.valueChanged.connect(lambda _v: self.update_preview())
        self.btn_print.clicked.connect(self.print_batch)
        self._update_info()

    # -------------------------------------------------------------- CSV
    def choose_csv(self) -> None:
        start = str(self.settings.value("batch/last_dir", ""))
        path, _ = QFileDialog.getOpenFileName(self, tr("Choose CSV"), start, tr("CSV (*.csv *.txt);;All files (*)"))
        if path:
            self.settings.setValue("batch/last_dir", str(Path(path).parent))
            self.load_csv(path)

    def load_csv(self, path: str, delimiter: str | None = None) -> None:
        """Carga el CSV; `delimiter` None = el elegido en el combo (o automático)."""
        if delimiter is None:
            delimiter = self.delim.currentData()
        try:
            detected = detect_delimiter(path)
            self.columns, self.rows = read_csv(path, delimiter)
        except Exception as exc:
            QMessageBox.critical(self, "CSV", tr("Could not read the CSV:\n{error}", error=error_text(exc)))
            return
        names = {**DELIMITERS, SINGLE_COLUMN: "Single column"}
        self.delim_info.setText(tr("(detected: {sep})", sep=tr(names.get(detected, repr(detected))).lower()))
        self.path.setText(path)
        self._fill_table()
        self._update_info()
        self.update_preview()

    def reload_csv(self) -> None:
        if self.path.text():
            self.load_csv(self.path.text())

    def _fill_table(self) -> None:
        mapping = default_mapping(self.fields, self.columns)
        self.table.setRowCount(len(self.fields))
        for r, f in enumerate(self.fields):
            label = QLabel(f"  {{{{{f}}}}}")
            self.table.setCellWidget(r, 0, label)
            combo = QComboBox()
            combo.addItem(tr(UNASSIGNED), None)
            for c in self.columns:
                combo.addItem(c, c)
            if mapping.get(f):
                combo.setCurrentIndex(combo.findData(mapping[f]))
            combo.setObjectName(f"mapCombo_{f}")
            combo.currentIndexChanged.connect(lambda _i: self.update_preview())
            self.table.setCellWidget(r, 1, combo)

    def mapping(self) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for r, f in enumerate(self.fields):
            combo = self.table.cellWidget(r, 1)
            out[f] = combo.currentData() if isinstance(combo, QComboBox) else None
        return out

    def _update_info(self) -> None:
        if not self.fields:
            self.info.setText(tr("⚠ The label has no variable fields. Type {{column}} in a text, QR or "
                                 "barcode (e.g. {{name}}) to fill it from the CSV."))
        elif not self.rows:
            self.info.setText(tr("Fields in the label: {fields}. Choose a CSV.", fields=", ".join(self.fields)))
        else:
            self.info.setText(tr("{n} rows · columns: {cols}", n=len(self.rows), cols=", ".join(self.columns)))
        self.btn_print.setEnabled(bool(self.rows))

    def documents(self) -> list[LabelDocument]:
        return build_batch(self.doc, self.rows, self.mapping())

    def update_preview(self) -> None:
        self.preview.clear()
        if not self.rows:
            return
        docs = build_batch(self.doc, self.rows[: self.n_preview.value()], self.mapping())
        for i, d in enumerate(docs, 1):
            try:
                pm = preview_pixmap(self.bridge, d, 200, 120)
                it = QListWidgetItem(QIcon(pm), tr("Row {n}", n=i))
            except Exception as exc:
                it = QListWidgetItem(tr("Row {n}: error {error}", n=i, error=error_text(exc)))
            self.preview.addItem(it)

    # --------------------------------------------------------- imprimir
    def print_batch(self) -> None:
        docs = self.documents()
        if not docs:
            return
        dlg = PrintDialog(self.bridge, docs, self.settings, self, open_connect=self.open_connect)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.accept()
