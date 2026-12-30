"""Diálogo «Imprimir»: copias, densidad, vista previa 1-bit, progreso y cancelación."""
from __future__ import annotations

from app.i18n import tr

from concurrent.futures import CancelledError
from typing import Callable

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QDialog, QFormLayout, QHBoxLayout, QLabel, QMessageBox,
                               QProgressBar, QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget)

from app.backend.api import ConnState, PrinterStatus, PrintOptions
from app.model.label import LabelDocument
from app.ui.bridge import BackendBridge, error_text
from app.ui.canvas import pil_to_qimage
from app.ui.profiles import head_width_mm, render_preview

DENSITY_MIN, DENSITY_MAX, DENSITY_DEFAULT = 0, 15, 8


def preview_pixmap(bridge: BackendBridge, doc: LabelDocument, max_w: int, max_h: int) -> QPixmap:
    """Renderiza con el backend (exactamente lo que se imprime) y escala sin suavizado."""
    img = render_preview(bridge.backend, doc)
    pm = QPixmap.fromImage(pil_to_qimage(img))
    return pm.scaled(max_w, max_h, Qt.AspectRatioMode.KeepAspectRatio,
                     Qt.TransformationMode.FastTransformation)


class PrintDialog(QDialog):
    def __init__(self, bridge: BackendBridge, docs: list[LabelDocument], settings: QSettings,
                 parent: QWidget | None = None,
                 open_connect: Callable[[], None] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Print") if len(docs) == 1 else tr("Print batch ({n} labels)", n=len(docs)))
        self.setMinimumWidth(460)
        self.bridge = bridge
        self.docs = docs
        self.settings = settings
        self.open_connect = open_connect
        self.printing = False
        self.cancelled = False
        self.finished_ok = False
        self._last_message = ""
        self._result_text = ""

        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumHeight(180)
        self.preview.setStyleSheet("background: #d8d8dc; border-radius: 8px; padding: 10px;")
        self.preview_caption = QLabel()
        self.preview_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.copies = QSpinBox()
        self.copies.setRange(1, 999)
        self.copies.setValue(int(settings.value("print/copies", 1)))
        self.density = QSlider(Qt.Orientation.Horizontal)
        self.density.setRange(DENSITY_MIN, DENSITY_MAX)
        self.density.setValue(int(settings.value("print/density", DENSITY_DEFAULT)))
        self.density.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.density_label = QLabel()
        self.density_label.setMinimumWidth(24)
        dens_row = QHBoxLayout()
        dens_row.addWidget(QLabel(tr("Light")))
        dens_row.addWidget(self.density, 1)
        dens_row.addWidget(QLabel(tr("Dark")))
        dens_row.addWidget(self.density_label)
        form = QFormLayout()
        form.addRow(tr("Copies"), self.copies)
        form.addRow(tr("Density"), dens_row)

        self.head_warning = QLabel()
        self.head_warning.setObjectName("printHeadWarning")
        self.head_warning.setWordWrap(True)
        self.head_warning.setStyleSheet("color: #D93025; font-weight: 600;")
        hw = head_width_mm(bridge.backend)
        too_wide = [d for d in docs if hw and d.width_mm > hw + 0.05]
        if too_wide:
            self.head_warning.setText(tr("⚠ The label ({w} mm) is wider than the printhead ({head} mm): "
                                         "the right part will not be printed.",
                                         w=f"{too_wide[0].width_mm:g}", head=f"{hw:g}"))
        self.head_warning.setVisible(bool(too_wide))
        self.status = QLabel()
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setVisible(False)
        self.btn_connect = QPushButton(tr("Connect…"))
        self.btn_print = QPushButton(tr("Print"))
        self.btn_print.setDefault(True)
        self.btn_cancel = QPushButton(tr("Close"))
        btns = QHBoxLayout()
        btns.addWidget(self.btn_connect)
        btns.addStretch(1)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_print)

        lay = QVBoxLayout(self)
        lay.addWidget(self.preview)
        lay.addWidget(self.preview_caption)
        lay.addLayout(form)
        lay.addWidget(self.head_warning)
        lay.addWidget(self.status)
        lay.addWidget(self.progress)
        lay.addLayout(btns)

        for w, n in ((self, "printDialog"), (self.preview, "printPreview"), (self.copies, "copiesSpin"),
                     (self.density, "densitySlider"), (self.density_label, "densityValue"),
                     (self.status, "printStatus"), (self.progress, "printProgress"),
                     (self.btn_connect, "btnPrintConnect"), (self.btn_print, "btnPrint"),
                     (self.btn_cancel, "btnPrintCancel")):
            w.setObjectName(n)
        self.density.valueChanged.connect(lambda v: self.density_label.setText(str(v)))
        self.density_label.setText(str(self.density.value()))
        self.btn_print.clicked.connect(self.start_print)
        self.btn_cancel.clicked.connect(self._cancel_or_close)
        self.btn_connect.clicked.connect(self._connect)
        bridge.statusChanged.connect(self._on_status)

        self._render_preview()
        self._on_status(bridge.status())

    # -------------------------------------------------------------- vista previa
    def _render_preview(self) -> None:
        doc = self.docs[0]
        try:
            self.preview.setPixmap(preview_pixmap(self.bridge, doc, 420, 240))
        except Exception as exc:
            self.preview.setText(tr("Could not generate the preview:\n{error}", error=error_text(exc)))
        extra = " · " + tr("{n} labels", n=len(self.docs)) if len(self.docs) > 1 else ""
        self.preview_caption.setText(f"{doc.width_mm:g} × {doc.height_mm:g} mm · {doc.dpi} " + tr("dpi") + extra)

    def options(self) -> PrintOptions:
        return PrintOptions(copies=self.copies.value(), density=self.density.value())

    # ---------------------------------------------------------------- impresión
    def start_print(self) -> None:
        if self.printing:
            return
        if self.bridge.status().state != ConnState.CONNECTED:
            QMessageBox.warning(self, tr("Print"), tr("The printer is not connected.\n"
                                                      "Use “Connect…” to choose a printer."))
            return
        opts = self.options()
        self.settings.setValue("print/copies", opts.copies)
        self.settings.setValue("print/density", opts.density)
        self.printing, self.cancelled = True, False
        self.finished_ok = False
        self._last_message = ""
        self._result_text = ""
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.btn_print.setEnabled(False)
        self.btn_cancel.setText(tr("Cancel"))
        self.status.setText(tr("Sending to the printer…"))
        backend = self.bridge.backend
        try:
            fut = (backend.print_label(self.docs[0], opts) if len(self.docs) == 1
                   else backend.print_batch(self.docs, opts))
        except Exception as exc:
            self._failed(exc)
            return
        self.bridge.run(fut, self._done, self._failed)

    def was_cancelled(self) -> bool:
        """Se decide por el resultado REAL: el último estado del backend tras el trabajo.
        El contrato termina el Future con None también al cancelar, así que solo cuenta
        como cancelado si el backend lo confirmó ("Impresión cancelada"); si llegó
        "Impresión enviada/terminada…", fue un éxito aunque se pulsara Cancelar tarde."""
        return "cancel" in self._last_message.lower()   # «cancelada» / «cancelled»

    def _done(self, _r: object) -> None:
        self.printing = False
        self.btn_cancel.setText(tr("Close"))
        self.btn_print.setEnabled(True)
        if self.was_cancelled():
            self.cancelled = True
            self.finished_ok = False
            self.progress.setVisible(False)
            self._result_text = tr("Print cancelled.")
            self.status.setText(self._result_text)
            return
        self.finished_ok = True
        self.progress.setValue(1000)
        self._result_text = tr("Print finished.")
        self.status.setText(self._result_text)
        self.accept()

    def _failed(self, exc: BaseException) -> None:
        self.printing = False
        self.btn_print.setEnabled(True)
        self.btn_cancel.setText(tr("Close"))
        self.progress.setVisible(False)
        self.finished_ok = False
        if self.was_cancelled() or (self.cancelled and isinstance(exc, (InterruptedError, CancelledError))):
            self.cancelled = True
            self._result_text = tr("Print cancelled.")
            self.status.setText(self._result_text)
            return
        self._result_text = tr("Print error.")
        self.status.setText(self._result_text)
        QMessageBox.critical(self, tr("Print"), tr("Could not print:\n{error}", error=error_text(exc)))

    def _cancel_or_close(self) -> None:
        if self.printing:
            self.cancelled = True
            self.status.setText(tr("Cancelling…"))
            self.bridge.backend.cancel()
        else:
            self.reject()

    def reject(self) -> None:
        if self.printing:       # Esc durante la impresión = cancelar
            self._cancel_or_close()
            return
        super().reject()

    def _connect(self) -> None:
        if self.open_connect:
            self.open_connect()

    def _on_status(self, st: PrinterStatus) -> None:
        if st.progress is not None and self.printing:
            self.progress.setValue(int(st.progress * 1000))
        if st.message and self.printing:
            self._last_message = st.message
            self.status.setText(st.message)
        connected = st.state in (ConnState.CONNECTED, ConnState.PRINTING)
        self.btn_connect.setVisible(not connected and self.open_connect is not None)
        if not self.printing:
            base = (tr("Connected to {name}", name=st.device.name) if connected and st.device
                    else tr("Printer not connected"))
            self.status.setText(f"{self._result_text} {base}".strip() if self._result_text else base)
