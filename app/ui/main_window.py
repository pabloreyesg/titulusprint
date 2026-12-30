"""Ventana principal del editor de etiquetas."""
from __future__ import annotations

from app.i18n import tr

import copy
import json
import uuid
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QByteArray, QMimeData, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QColor, QPalette, QImageReader, QKeySequence, QUndoStack
from PySide6.QtWidgets import (QApplication, QDockWidget, QFileDialog, QHBoxLayout, QLabel, QMainWindow,
                               QSizePolicy,
                               QMenu, QMessageBox, QProgressBar, QScrollArea, QToolBar,
                               QToolButton, QWidget)

from app.backend.api import ConnState, PrinterStatus
from app.model.label import (PRESETS, BarcodeElement, Element, ImageElement, LabelDocument,
                             QRElement, ShapeElement, TextElement)
from app.ui.batch_dialog import BatchDialog
from app.ui.bridge import BackendBridge, error_text
from app.ui.canvas import LabelScene, LabelView
from app.ui.connect_dialog import AUTO_RECONNECT_KEY, PROFILE_KEY, ConnectDialog, load_last_device
from app.ui.document import (AddElementsCommand, ChangeElementsCommand, ChangeLabelCommand,
                             DocumentModel, RemoveElementsCommand, ReorderCommand)
from app.ui.conn_status import (ClickableLabel, button_text, short_name, state_color, status_text,
                                transport_icon)
from app.ui.icons import app_icon, icon, icon_colored
from app.i18n import AVAILABLE, language
from app.version import APP_NAME, APP_TAGLINE, IS_BETA, __version__
from app.ui.label_panel import LabelPanel
from app.ui.lifecycle import install_exit_guard
from app.ui.print_dialog import PrintDialog
from app.ui.printer_settings_dialog import PrinterSettingsDialog
from app.ui.profiles import active_profile, head_width_mm, is_verified, profile_name, render_preview
from app.ui.properties_panel import IMAGE_FILTER, PropertiesPanel

FILE_FILTER = "TitulusPrint labels (*.titulus *.plabel);;All files (*)"   # tr() al usarlo
FILE_EXTENSIONS = (".titulus", ".plabel")
DEFAULT_EXTENSION = ".titulus"
MAX_RECENT = 8
CLIP_MIME = "application/x-printlabel-elements"
STATE_NAMES = {
    ConnState.DISCONNECTED: "Disconnected", ConnState.CONNECTING: "Connecting…",
    ConnState.CONNECTED: "Connected", ConnState.PRINTING: "Printing…", ConnState.ERROR: "Error",
}


LANGUAGE_KEY = "ui/language"


def display_version() -> str:
    """«0.1.0b1» → «0.1 beta» (para el título y el diálogo Acerca de)."""
    import re
    m = re.match(r"(\d+)\.(\d+)(?:\.(\d+))?(?:(a|b|rc)(\d+))?", __version__)
    if not m:
        return __version__
    major, minor, patch, pre, _n = m.groups()
    base = f"{major}.{minor}" + (f".{patch}" if patch and patch != "0" else "")
    label = {"a": " alpha", "b": " beta", "rc": " RC"}.get(pre or "", " beta" if IS_BETA else "")
    return base + label


def new_document() -> LabelDocument:
    p = PRESETS[0]
    return LabelDocument(width_mm=float(p.width_mm), height_mm=float(p.height_mm), gap_mm=float(p.gap_mm))


class MainWindow(QMainWindow):
    def __init__(self, bridge: BackendBridge, settings: QSettings | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self.settings = settings or QSettings()
        self.file_path: str | None = None
        self.setWindowIcon(app_icon())
        self.setAcceptDrops(False)

        self.model = DocumentModel(new_document(), self)
        self.undo = QUndoStack(self)
        self.scene = LabelScene(self.model, self.undo, self)
        self.scene.render_fn = lambda doc: render_preview(bridge.backend, doc)
        self.view = LabelView(self.scene)
        self.setCentralWidget(self.view)

        try:
            fonts = list(bridge.backend.list_fonts())
        except Exception:
            fonts = []
        self.label_panel = LabelPanel(self.model)
        self.props = PropertiesPanel(self.model, fonts or ["Arial"])
        self._add_dock(tr("Label"), self.label_panel, Qt.DockWidgetArea.LeftDockWidgetArea)
        self._add_dock(tr("Properties"), self.props, Qt.DockWidgetArea.RightDockWidgetArea)

        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_statusbar()
        self._connect_signals()
        self._name_objects()

        self.undo.setClean()
        self._update_title()
        self._update_actions()
        self._last_state: ConnState | None = None
        self._experimental_notified: set[str] = set()
        self._last_device = None
        self._on_status(bridge.status())
        self.refresh_head_width()
        geo = self.settings.value("window/geometry")
        if isinstance(geo, QByteArray):
            self.restoreGeometry(geo)
        else:
            self.resize(1200, 760)
        self._apply_saved_profile()

    # ================================================================ UI
    def _add_dock(self, title: str, widget: QWidget, area: Qt.DockWidgetArea) -> QDockWidget:
        dock = QDockWidget(title, self)
        dock.setObjectName("labelDock" if widget is self.label_panel else "propertiesDock")
        dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable
                         | QDockWidget.DockWidgetFeature.DockWidgetFloatable)
        scroll = QScrollArea()
        scroll.setWidget(widget)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setMinimumWidth(270)
        dock.setWidget(scroll)
        self.addDockWidget(area, dock)
        return dock

    def _act(self, text: str, slot, shortcut: QKeySequence | str | QKeySequence.StandardKey | None = None,
             icon_name: str | None = None, tip: str | None = None, checkable: bool = False) -> QAction:
        a = QAction(tr(text), self)
        if icon_name:
            a.setIcon(icon(icon_name))
        if shortcut is not None:
            a.setShortcut(QKeySequence(shortcut))
        if tip:
            a.setToolTip(tr(tip))
            a.setStatusTip(tr(tip))
        a.setCheckable(checkable)
        a.triggered.connect(slot)
        return a

    def _std_icon(self, name: str):  # noqa: ANN202
        from PySide6.QtWidgets import QStyle
        return self.style().standardIcon(getattr(QStyle.StandardPixmap, name))

    def _build_actions(self) -> None:
        S = QKeySequence.StandardKey
        self.a_new = self._act("New", self.new_file, S.New, tip="New label")
        self.a_new.setIcon(self._std_icon("SP_FileIcon"))
        self.a_open = self._act("Open…", self.open_file, S.Open, tip="Open template")
        self.a_open.setIcon(self._std_icon("SP_DialogOpenButton"))
        self.a_save = self._act("Save", self.save_file, S.Save, tip="Save template")
        self.a_save.setIcon(self._std_icon("SP_DialogSaveButton"))
        self.a_save_as = self._act("Save As…", self.save_file_as, S.SaveAs, tip="Save with another name")
        self.a_save_as.setIcon(self._std_icon("SP_DriveFDIcon"))
        self.a_save_as.setIconText(tr("Save As"))
        self.a_quit = self._act("Quit", self.close, S.Quit)

        self.a_undo = self.undo.createUndoAction(self, tr("Undo"))
        self.a_undo.setShortcut(QKeySequence(S.Undo))
        self.a_undo.setIcon(icon("undo"))
        self.a_redo = self.undo.createRedoAction(self, tr("Redo"))
        self.a_redo.setShortcut(QKeySequence(S.Redo))
        self.a_redo.setIcon(icon("redo"))
        # Versiones de texto fijo para la barra (el texto dinámico ensancharía la barra).
        self.tb_undo = self._act("Undo", self.undo.undo, icon_name="undo")
        self.tb_redo = self._act("Redo", self.undo.redo, icon_name="redo")
        self.undo.canUndoChanged.connect(self.tb_undo.setEnabled)
        self.undo.canRedoChanged.connect(self.tb_redo.setEnabled)
        self.undo.undoTextChanged.connect(lambda t: self.tb_undo.setToolTip(tr("Undo {action}", action=t).strip()))
        self.undo.redoTextChanged.connect(lambda t: self.tb_redo.setToolTip(tr("Redo {action}", action=t).strip()))
        self.tb_undo.setEnabled(False)
        self.tb_redo.setEnabled(False)
        self.a_copy = self._act("Copy", self.copy_selection, S.Copy)
        self.a_cut = self._act("Cut", self.cut_selection, S.Cut)
        self.a_paste = self._act("Paste", self.paste, S.Paste)
        self.a_dup = self._act("Duplicate", self.duplicate_selection, "Ctrl+D")
        self.a_delete = self._act("Delete", self.delete_selection)
        self.a_delete.setShortcuts([QKeySequence(Qt.Key.Key_Delete), QKeySequence(Qt.Key.Key_Backspace)])
        self.a_delete.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.view.addAction(self.a_delete)
        self.a_select_all = self._act("Select All", lambda: self.scene.select_ids(self.model.ids()), S.SelectAll)

        self.a_text = self._act("Text", self.add_text, "Ctrl+Shift+T", "text", "Add text")
        self.a_image = self._act("Image", self.add_image_dialog, "Ctrl+Shift+I", "image", "Add image")
        self.a_qr = self._act("QR", self.add_qr, "Ctrl+Shift+Q", "qr", "Add QR code")
        self.a_barcode = self._act("Barcode", self.add_barcode, "Ctrl+Shift+B", "barcode",
                                   "Add barcode")
        self.a_shape = self._act("Shape", self.add_shape, "Ctrl+Shift+F", "shape", "Add shape")

        self.a_zoom_in = self._act("Zoom In", self.view.zoom_in, S.ZoomIn, "zoom_in")
        self.a_zoom_out = self._act("Zoom Out", self.view.zoom_out, S.ZoomOut, "zoom_out")
        self.a_zoom_fit = self._act("Fit to Window", self.view.zoom_fit, "Ctrl+0", "fit")
        self.a_zoom_fit.setIconText(tr("Fit"))
        self.a_zoom_real = self._act("Actual Size (100 %)", lambda: self.view.set_zoom(1.0), "Ctrl+1")
        self.a_grid = self._act("Show Grid", self._toggle_grid, "Ctrl+'", "grid", checkable=True)
        self.a_grid.setIconText(tr("Grid"))
        self.a_grid.setChecked(self.settings.value("view/grid", True, type=bool))
        self.a_snap = self._act("Snap to Grid", self._toggle_snap, checkable=True)
        self.a_snap.setChecked(self.settings.value("view/snap", True, type=bool))
        self.a_preview = self._act("Print Preview", self._toggle_preview, "Ctrl+Shift+P",
                                   "preview", "Shows exactly what will be printed (1-bit)", True)

        self.a_connect = self._act("Connect Printer…", self.open_connect_dialog, "Ctrl+K", "connect")
        self.a_print = self._act("Print…", self.open_print_dialog, S.Print, "print", "Print label")
        self.a_batch = self._act("Print Batch from CSV…", self.open_batch_dialog, "Ctrl+Shift+L", "batch")
        self.a_printer_settings = self._act("Printer Settings…", self.open_printer_settings,
                                            tip="Printer profile, calibration and test label")
        self.a_preview.setIconText(tr("Preview"))
        self.a_connect.setIconText(tr("Connect"))
        self.a_batch.setIconText(tr("Batch (CSV)"))
        self.a_print.setIconText(tr("Print"))
        self.a_barcode.setIconText(tr("Barcode"))
        self.scene.grid_visible = self.a_grid.isChecked()
        self.scene.snap_enabled = self.a_snap.isChecked()

    def _build_menus(self) -> None:
        mb = self.menuBar()
        m = mb.addMenu(tr("&File"))
        m.addActions([self.a_new, self.a_open])
        self.recent_menu = QMenu(tr("Open Recent"), self)
        m.addMenu(self.recent_menu)
        m.addSeparator()
        m.addActions([self.a_save, self.a_save_as])
        m.addSeparator()
        m.addActions([self.a_print, self.a_batch])
        m.addSeparator()
        m.addAction(self.a_quit)
        self._refresh_recent_menu()

        m = mb.addMenu(tr("&Edit"))
        m.addActions([self.a_undo, self.a_redo])
        m.addSeparator()
        m.addActions([self.a_cut, self.a_copy, self.a_paste, self.a_dup, self.a_delete])
        m.addSeparator()
        m.addAction(self.a_select_all)

        m = mb.addMenu(tr("&Insert"))
        m.addActions([self.a_text, self.a_image, self.a_qr, self.a_barcode, self.a_shape])

        m = mb.addMenu(tr("&View"))
        self.view_menu = m
        m.addActions([self.a_zoom_in, self.a_zoom_out, self.a_zoom_fit, self.a_zoom_real])
        m.addSeparator()
        m.addActions([self.a_grid, self.a_snap, self.a_preview])

        m = mb.addMenu(tr("&Printer"))
        m.addActions([self.a_connect, self.a_print, self.a_batch])
        m.addSeparator()
        m.addAction(self.a_printer_settings)
        self.printer_menu = m

        # Ver > Idioma (se aplica al reiniciar)
        self.language_menu = QMenu(tr("Language"), self)
        self.language_menu.setObjectName("languageMenu")
        group = QActionGroup(self)
        group.setExclusive(True)
        self.language_actions: dict[str, QAction] = {}
        for code, name in AVAILABLE.items():
            a = QAction(name, self, checkable=True)
            a.setObjectName(f"actLang{code.capitalize()}")
            a.setChecked(code == language())
            a.triggered.connect(lambda _c=False, c=code: self.choose_language(c))
            group.addAction(a)
            self.language_menu.addAction(a)
            self.language_actions[code] = a
        self.view_menu.addSeparator()
        self.view_menu.addMenu(self.language_menu)

        m = mb.addMenu(tr("&Help"))
        self.a_about = QAction(tr("About {app}", app=APP_NAME), self)
        self.a_about.setObjectName("actAbout")
        self.a_about.setMenuRole(QAction.MenuRole.AboutRole)
        self.a_about.triggered.connect(self.show_about)
        m.addAction(self.a_about)

    def _make_toolbar(self, title: str, name: str) -> QToolBar:
        tb = QToolBar(title)
        tb.setObjectName(name)
        tb.setIconSize(QSize(22, 22))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        tb.setMovable(False)
        tb.setStyleSheet("QToolBar { border: none; padding: 0; }")
        return tb

    def _build_toolbar(self) -> None:
        # Barra exterior fija con dos barras dentro: la de edición (izquierda) puede
        # compactarse o desbordar (»), la de impresora (derecha: Conectar, Imprimir)
        # siempre queda visible.
        outer = QToolBar(tr("Tools"), self)
        outer.setObjectName("main_toolbar")
        outer.setMovable(False)
        outer.setFloatable(False)
        self.addToolBar(outer)

        tb = self._make_toolbar(tr("Edit"), "editToolbar")
        tb.addActions([self.a_new, self.a_open, self.a_save])
        tb.addAction(self.a_save_as)
        tb.addSeparator()
        tb.addActions([self.tb_undo, self.tb_redo])
        tb.addSeparator()
        tb.addActions([self.a_text, self.a_image, self.a_qr, self.a_barcode, self.a_shape])
        tb.addSeparator()
        tb.addActions([self.a_zoom_out])
        self.zoom_label = QLabel("100 %")
        self.zoom_label.setMinimumWidth(52)
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setToolTip(tr("Zoom (100 % = actual size). Ctrl + wheel to zoom in/out"))
        tb.addWidget(self.zoom_label)
        tb.addActions([self.a_zoom_in, self.a_zoom_fit, self.a_preview])
        tb.addSeparator()
        tb.addAction(self.a_batch)

        right = self._make_toolbar(tr("Printer"), "printerToolbar")
        right.addActions([self.a_connect, self.a_print])

        container = QWidget()
        container.setObjectName("toolbarContainer")
        lay = QHBoxLayout(container)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(tb, 1)
        lay.addWidget(right, 0)
        container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        outer.addWidget(container)
        self.toolbar = tb
        self.toolbar_right = right
        self._toolbar_text_width = tb.sizeHint().width()

    def _fit_toolbar(self) -> None:
        """Por debajo del ancho necesario, la barra de edición pasa a solo iconos (con tooltip)."""
        if not hasattr(self, "toolbar_right"):
            return
        avail = self.width() - self.toolbar_right.sizeHint().width() - 24
        style = (Qt.ToolButtonStyle.ToolButtonTextUnderIcon if self._toolbar_text_width <= avail
                 else Qt.ToolButtonStyle.ToolButtonIconOnly)
        if self.toolbar.toolButtonStyle() != style:
            self.toolbar.setToolButtonStyle(style)

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._fit_toolbar()

    def _build_statusbar(self) -> None:
        sb = self.statusBar()
        self.conn_label = ClickableLabel()
        self.conn_label.setToolTip(tr("Click to connect or change printer"))
        self.conn_label.clicked.connect(self.open_connect_dialog)
        self.battery_label = QLabel()
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setMaximumWidth(180)
        self.progress.setMaximumHeight(14)
        self.progress.setVisible(False)
        self.exp_label = QLabel("⚠ " + tr("Experimental printer"))
        self.exp_label.setObjectName("experimentalNotice")
        self.exp_label.setToolTip(tr("This printer is experimental in TitulusPrint beta. Please report results."))
        self.exp_label.setStyleSheet("color: #E37400; font-weight: 600;")
        self.exp_label.setVisible(False)
        sb.addPermanentWidget(self.exp_label)
        sb.addPermanentWidget(self.progress)
        sb.addPermanentWidget(self.battery_label)
        sb.addPermanentWidget(self.conn_label)
        if self.bridge.simulated:
            sim = QLabel(tr("Simulated backend"))
            sim.setStyleSheet("color: #c77700;")
            sb.addPermanentWidget(sim)

    def _name_objects(self) -> None:
        """objectNames estables para pruebas automatizadas (findChild / QAction)."""
        self.setObjectName("mainWindow")
        self.view.setObjectName("canvasView")
        self.scene.setObjectName("canvasScene")
        self.zoom_label.setObjectName("zoomLabel")
        self.conn_label.setObjectName("connLabel")
        self.battery_label.setObjectName("batteryLabel")
        self.progress.setObjectName("statusProgress")
        self.recent_menu.setObjectName("recentMenu")
        actions = {
            "actNew": self.a_new, "actOpen": self.a_open, "actSave": self.a_save, "actSaveAs": self.a_save_as,
            "actQuit": self.a_quit, "actUndo": self.a_undo, "actRedo": self.a_redo,
            "actUndoToolbar": self.tb_undo, "actRedoToolbar": self.tb_redo, "actCopy": self.a_copy,
            "actCut": self.a_cut, "actPaste": self.a_paste, "actDuplicate": self.a_dup,
            "actDelete": self.a_delete, "actSelectAll": self.a_select_all, "actAddText": self.a_text,
            "actAddImage": self.a_image, "actAddQR": self.a_qr, "actAddBarcode": self.a_barcode,
            "actAddShape": self.a_shape, "actZoomIn": self.a_zoom_in, "actZoomOut": self.a_zoom_out,
            "actZoomFit": self.a_zoom_fit, "actZoomReal": self.a_zoom_real, "actGrid": self.a_grid,
            "actSnap": self.a_snap, "actPreview": self.a_preview, "actConnect": self.a_connect,
            "actPrint": self.a_print, "actBatch": self.a_batch,
            "actPrinterSettings": self.a_printer_settings,
        }
        for n, a in actions.items():
            a.setObjectName(n)
        btn = self.toolbar_right.widgetForAction(self.a_print)
        if btn is not None:
            btn.setObjectName("btnPrint")
            btn.setStyleSheet("QToolButton#btnPrint { background: #007aff; color: white; font-weight: 600; }"
                              "QToolButton#btnPrint:hover { background: #1a88ff; }")
            btn.setIcon(icon_colored("print", "#ffffff"))
        cbtn = self.toolbar_right.widgetForAction(self.a_connect)
        if cbtn is not None:
            cbtn.setObjectName("btnConnectToolbar")
            cbtn.setMinimumWidth(78)
        self.conn_button = cbtn

    def _connect_signals(self) -> None:
        self.undo.cleanChanged.connect(self._on_undo_changed)
        self.undo.indexChanged.connect(self._on_undo_changed)
        self.scene.selectionChanged.connect(self._scene_selection_changed)
        self.view.zoomChanged.connect(lambda z: self.zoom_label.setText(f"{z * 100:.0f} %"))
        self.zoom_label.setText(f"{self.view.zoom * 100:.0f} %")
        self.view.imagesDropped.connect(self._images_dropped)
        self.label_panel.selectionRequested.connect(self.scene.select_ids)
        self.label_panel.labelEdited.connect(self._label_edited)
        self.label_panel.reorderRequested.connect(self._reorder)
        self.label_panel.duplicateRequested.connect(self.duplicate_selection)
        self.label_panel.deleteRequested.connect(self.delete_selection)
        self.props.propertiesEdited.connect(self._props_edited)
        self.model.structureChanged.connect(self._scene_selection_changed)
        self.bridge.statusChanged.connect(self._on_status)

    # =========================================================== estado
    def _on_undo_changed(self, *_args: object) -> None:
        try:
            self._update_title()
        except RuntimeError:    # la pila ya se destruyó (cierre de la aplicación)
            pass

    def _update_title(self) -> None:
        doc_name = self.model.doc.name
        if doc_name in ("Sin título", "Untitled", ""):     # nombre por defecto del modelo
            doc_name = tr("Untitled")
        name = Path(self.file_path).name if self.file_path else f"{doc_name}{DEFAULT_EXTENSION}"
        self.setWindowModified(not self.undo.isClean())
        self.setWindowTitle(f"{APP_NAME} {display_version()} — {name}[*]")

    def is_dirty(self) -> bool:
        return not self.undo.isClean()

    def selected_ids(self) -> list[str]:
        return self.scene.selected_ids()

    def _scene_selection_changed(self) -> None:
        ids = self.scene.selected_ids()
        self.label_panel.set_selected_ids(ids)
        self.props.set_selection(ids)
        self._update_actions()

    def _update_actions(self) -> None:
        has = bool(self.scene.selected_ids())
        for a in (self.a_copy, self.a_cut, self.a_dup, self.a_delete):
            a.setEnabled(has)

    def _update_connection_widgets(self, st: PrinterStatus) -> None:
        """Botón de conexión de la barra + indicador de la barra de estado (colores por estado)."""
        self.conn_label.setText(status_text(st))
        self.conn_label.setStyleSheet(f"color: {state_color(st.state, for_text=True).name()}; font-weight: 600;")
        self.conn_label.setProperty("connState", st.state.value)
        transport = st.device.transport if st.device and st.state != ConnState.DISCONNECTED else None
        base = state_color(st.state)
        self.a_connect.setIcon(transport_icon(transport, QApplication.palette().color(
            QPalette.ColorRole.WindowText), base))
        exp = (st.state in (ConnState.CONNECTED, ConnState.PRINTING)
               and not is_verified(self.bridge.backend, active_profile(self.bridge.backend)))
        self.a_connect.setIconText(button_text(st) + (" " + tr("(exp.)") if exp else ""))
        self.a_connect.setProperty("experimental", exp)
        if hasattr(self, "exp_label"):
            self.exp_label.setVisible(exp)
        tip = status_text(st).lstrip("● ")
        self.a_connect.setToolTip(tr("{status} — click to manage the connection", status=tip))
        btn = getattr(self, "conn_button", None)
        if btn is not None:
            btn.setIcon(transport_icon(transport, QColor("#ffffff"), None))
            hover = base.lighter(112).name()
            btn.setStyleSheet(
                f"QToolButton#btnConnectToolbar {{ background: {base.name()}; color: white; font-weight: 600; }}"
                f"QToolButton#btnConnectToolbar:hover {{ background: {hover}; }}")
            btn.setProperty("connState", st.state.value)

    def _on_status(self, st: PrinterStatus) -> None:
        prev = self._last_state
        self._last_state = st.state
        self._update_connection_widgets(st)
        if st.state == ConnState.CONNECTED and prev != ConnState.CONNECTED:
            self.refresh_head_width()
            # Después del mensaje de estado del backend, para que no lo tape.
            QTimer.singleShot(0, self._notify_experimental)
        lost = (prev in (ConnState.CONNECTED, ConnState.PRINTING)
                and st.state in (ConnState.DISCONNECTED, ConnState.ERROR)
                and not self.bridge.user_disconnect)
        if st.state in (ConnState.DISCONNECTED, ConnState.ERROR, ConnState.CONNECTING):
            self.bridge.user_disconnect = False
        if lost:
            name = short_name(self._last_device) or tr("the printer")
            self.statusBar().showMessage(tr("⚠ Connection to {name} was lost. Press “Connect” to reconnect.",
                                            name=name), 10000)
        if st.device is not None:
            self._last_device = st.device
        if lost:
            self.battery_label.setText("")
            self.progress.setVisible(False)
            return
        self.battery_label.setText(tr("Battery: {pct} %", pct=st.battery_pct) if st.battery_pct is not None else "")
        warn = [tr(t) for flag, t in ((st.paper_out, "out of paper"), (st.cover_open, "cover open"),
                                      (st.overheated, "overheated")) if flag]
        if warn:
            self.statusBar().showMessage(tr("Warning: {items}", items=", ".join(warn)), 8000)
        elif st.message:
            self.statusBar().showMessage(st.message, 5000)
        if st.state == ConnState.PRINTING and st.progress is not None:
            self.progress.setVisible(True)
            self.progress.setValue(int(st.progress * 1000))
        else:
            self.progress.setVisible(False)

    # ================================================================ archivo
    def _ask_save_changes(self) -> QMessageBox.StandardButton:
        """Pregunta si guardar los cambios (separado para poder sustituirlo en tests)."""
        return QMessageBox.question(
            self, tr("Unsaved changes"), tr("The label has unsaved changes.\nDo you want to save them?"),
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Save)

    def maybe_save(self) -> bool:
        """True si se puede continuar (guardado, descartado o sin cambios)."""
        if not self.is_dirty():
            return True
        ans = self._ask_save_changes()
        if ans == QMessageBox.StandardButton.Save:
            return self.save_file()
        return ans == QMessageBox.StandardButton.Discard

    def set_document(self, doc: LabelDocument, path: str | None) -> None:
        self.view.finish_text_edit(commit=False)
        self.model.set_document(doc)
        self.undo.clear()
        self.undo.setClean()
        self.file_path = path
        self._update_title()
        self._scene_selection_changed()

    def new_file(self) -> None:
        if self.maybe_save():
            self.set_document(new_document(), None)

    def open_file(self) -> None:
        if not self.maybe_save():
            return
        start = str(self.settings.value("files/last_dir", str(Path.home())))
        path, _ = QFileDialog.getOpenFileName(self, tr("Open template"), start, tr(FILE_FILTER))
        if path:
            self.load_path(path)

    def load_path(self, path: str) -> bool:
        try:
            doc = LabelDocument.load(path)
        except Exception as exc:
            QMessageBox.critical(self, tr("Open"), tr("Could not open “{name}”:\n{error}", name=Path(path).name, error=error_text(exc)))
            self._remove_recent(path)
            return False
        self.set_document(doc, path)
        self._add_recent(path)
        self.settings.setValue("files/last_dir", str(Path(path).parent))
        self.statusBar().showMessage(tr("Opened {path}", path=path), 4000)
        missing = [e.path for e in doc.elements if isinstance(e, ImageElement) and e.path
                   and not Path(e.path).is_file()]
        if missing:
            QMessageBox.warning(self, tr("Images not found"),
                                tr("These images were not found:") + "\n" + "\n".join(missing))
        return True

    def save_file(self) -> bool:
        if not self.file_path:
            return self.save_file_as()
        return self.save_to(self.file_path)

    def save_file_as(self) -> bool:
        start = self.file_path or str(Path(str(self.settings.value("files/last_dir", Path.home())))
                                      / f"{self.model.doc.name if self.model.doc.name not in ('Sin título', '') else tr('Untitled')}{DEFAULT_EXTENSION}")
        path, _ = QFileDialog.getSaveFileName(self, tr("Save template"), start, tr(FILE_FILTER))
        if not path:
            return False
        if not path.lower().endswith(FILE_EXTENSIONS):
            path += DEFAULT_EXTENSION
        return self.save_to(path)

    def save_to(self, path: str) -> bool:
        self.view.finish_text_edit(commit=True)
        self.model.doc.name = Path(path).stem
        try:
            self.model.doc.save(path)
        except Exception as exc:
            QMessageBox.critical(self, tr("Save"), tr("Could not save:\n{error}", error=error_text(exc)))
            return False
        self.file_path = path
        self.undo.setClean()
        self._add_recent(path)
        self.settings.setValue("files/last_dir", str(Path(path).parent))
        self._update_title()
        self.statusBar().showMessage(tr("Saved to {path}", path=path), 4000)
        return True

    # ---------------------------------------------------------------- recientes
    def recent_files(self) -> list[str]:
        raw = self.settings.value("files/recent", [])
        if isinstance(raw, str):
            raw = [raw] if raw else []
        return [str(p) for p in (raw or [])]

    def _add_recent(self, path: str) -> None:
        path = str(Path(path).resolve())
        items = [p for p in self.recent_files() if p != path]
        self.settings.setValue("files/recent", [path, *items][:MAX_RECENT])
        self._refresh_recent_menu()

    def _remove_recent(self, path: str) -> None:
        self.settings.setValue("files/recent", [p for p in self.recent_files() if p != str(Path(path).resolve())])
        self._refresh_recent_menu()

    def _refresh_recent_menu(self) -> None:
        self.recent_menu.clear()
        files = self.recent_files()
        for p in files:
            a = self.recent_menu.addAction(Path(p).name)
            a.setToolTip(p)
            a.triggered.connect(lambda _c=False, p=p: self.maybe_save() and self.load_path(p))
        if files:
            self.recent_menu.addSeparator()
            self.recent_menu.addAction(tr("Clear list"), self._clear_recent)
        self.recent_menu.setEnabled(bool(files))

    def _clear_recent(self) -> None:
        self.settings.setValue("files/recent", [])
        self._refresh_recent_menu()

    # ============================================================ elementos
    def add_element(self, el: Element, text: str | None = None) -> None:
        self.undo.push(AddElementsCommand(self.model, [el], text or "Add element"))
        self.scene.select_ids([el.id])
        self.view.setFocus()

    def add_text(self) -> TextElement:
        d = self.model.doc
        el = TextElement(text=tr("Text"), x_mm=2, y_mm=2, width_mm=max(5.0, min(30.0, d.width_mm - 4)),
                         height_mm=min(8.0, d.height_mm - 2), font_size_pt=12)
        self.add_element(el, "Add text")
        return el

    def add_qr(self) -> QRElement:
        d = self.model.doc
        size = max(5.0, min(16.0, d.height_mm - 4))
        el = QRElement(data="https://example.com", x_mm=round(d.width_mm - size - 2, 1), y_mm=2, size_mm=size)
        self.add_element(el, "Add QR")
        return el

    def add_barcode(self) -> BarcodeElement:
        d = self.model.doc
        h = max(5.0, min(10.0, d.height_mm - 4))
        el = BarcodeElement(x_mm=2, y_mm=round(d.height_mm - h - 2, 1),
                            width_mm=max(10.0, min(26.0, d.width_mm - 4)), height_mm=h)
        self.add_element(el, "Add barcode")
        return el

    def add_shape(self) -> ShapeElement:
        d = self.model.doc
        el = ShapeElement(shape="rect", x_mm=1, y_mm=1, width_mm=d.width_mm - 2, height_mm=d.height_mm - 2,
                          stroke_mm=0.4)
        self.add_element(el, "Add shape")
        return el

    def add_image_dialog(self) -> None:
        start = str(self.settings.value("files/image_dir", str(Path.home())))
        path, _ = QFileDialog.getOpenFileName(self, tr("Add image"), start, tr(IMAGE_FILTER))
        if path:
            self.settings.setValue("files/image_dir", str(Path(path).parent))
            self.add_image(path)

    def add_image(self, path: str, x_mm: float | None = None, y_mm: float | None = None) -> ImageElement | None:
        reader = QImageReader(path)
        size = reader.size()
        if not size.isValid() or size.width() <= 0:
            QMessageBox.warning(self, tr("Image"), tr("Could not read the image “{name}”.", name=Path(path).name))
            return None
        d = self.model.doc
        aspect = size.width() / size.height()
        h = max(3.0, min(20.0, d.height_mm - 4))
        w = h * aspect
        if w > d.width_mm - 4:
            w = max(3.0, d.width_mm - 4)
            h = w / aspect
        x = 2.0 if x_mm is None else min(max(0.0, x_mm - w / 2), max(0.0, d.width_mm - w))
        y = 2.0 if y_mm is None else min(max(0.0, y_mm - h / 2), max(0.0, d.height_mm - h))
        el = ImageElement(path=str(Path(path).resolve()), x_mm=round(x, 1), y_mm=round(y, 1),
                          width_mm=round(w, 2), height_mm=round(h, 2))
        self.add_element(el, "Add image")
        return el

    def _images_dropped(self, paths: list[str], x: float, y: float) -> None:
        for i, p in enumerate(paths):
            self.add_image(p, x + i * 2, y + i * 2)

    def delete_selection(self) -> None:
        ids = self.scene.selected_ids()
        if ids:
            self.undo.push(RemoveElementsCommand(self.model, ids))

    def _clone(self, el: Element, offset: float) -> Element:
        return replace(copy.deepcopy(el), id=uuid.uuid4().hex[:8],
                       x_mm=round(el.x_mm + offset, 2), y_mm=round(el.y_mm + offset, 2))

    def duplicate_selection(self) -> None:
        ids = self.scene.selected_ids()
        clones = [self._clone(e, 1.0) for i in ids if (e := self.model.element(i)) is not None]
        if clones:
            self.undo.push(AddElementsCommand(self.model, clones, "Duplicate"))
            self.scene.select_ids([c.id for c in clones])

    def copy_selection(self) -> None:
        els = [e for i in self.scene.selected_ids() if (e := self.model.element(i)) is not None]
        if not els:
            return
        payload = json.dumps(LabelDocument(elements=els).to_dict()["elements"], ensure_ascii=False)
        md = QMimeData()
        md.setData(CLIP_MIME, QByteArray(payload.encode("utf-8")))
        md.setText("\n".join(e.text for e in els if isinstance(e, TextElement)))
        install_exit_guard()      # libera este QMimeData antes de que Python finalice
        QApplication.clipboard().setMimeData(md)

    def cut_selection(self) -> None:
        self.copy_selection()
        self.delete_selection()

    def paste(self) -> None:
        md = QApplication.clipboard().mimeData()
        if md is None:
            return
        if md.hasFormat(CLIP_MIME):
            try:
                data = json.loads(bytes(md.data(CLIP_MIME).data()).decode("utf-8"))
                els = LabelDocument.from_dict({"elements": data}).elements
            except Exception:
                return
            clones = [self._clone(e, 2.0) for e in els]
        elif md.hasText() and md.text().strip():
            clones = [TextElement(text=md.text().strip(), x_mm=2, y_mm=2,
                                  width_mm=max(5.0, self.model.doc.width_mm - 4))]
        else:
            return
        self.undo.push(AddElementsCommand(self.model, clones, "Paste"))
        self.scene.select_ids([c.id for c in clones])

    def _props_edited(self, el_id: str, values: dict, merge_key: str) -> None:
        self.undo.push(ChangeElementsCommand(self.model, {el_id: values}, "Change properties",
                                             merge_key=merge_key or None))

    def _label_edited(self, values: dict, merge: bool) -> None:
        if all(getattr(self.model.doc, k) == v for k, v in values.items()):
            return
        self.undo.push(ChangeLabelCommand(self.model, values, "Change label size", merge))
        if self.view.auto_fit:     # en modo «Ajustar»; respeta el zoom manual del usuario
            QTimer.singleShot(0, self.view.zoom_fit)

    def _reorder(self, ids: list[str]) -> None:
        if ids != self.model.ids() and set(ids) == set(self.model.ids()):
            sel = self.scene.selected_ids()
            self.undo.push(ReorderCommand(self.model, ids))
            self.scene.select_ids(sel)

    # ================================================================== vista
    def _toggle_grid(self, on: bool) -> None:
        self.scene.grid_visible = on
        self.settings.setValue("view/grid", on)
        self.scene.update()

    def _toggle_snap(self, on: bool) -> None:
        self.scene.snap_enabled = on
        self.settings.setValue("view/snap", on)

    def _toggle_preview(self, on: bool) -> None:
        self.view.finish_text_edit(commit=True)
        self.scene.set_preview_mode(on)
        for a in (self.a_text, self.a_image, self.a_qr, self.a_barcode, self.a_shape):
            a.setEnabled(not on)

    # ============================================================= impresora
    def _apply_saved_profile(self) -> None:
        name = str(self.settings.value(PROFILE_KEY, ""))
        backend = self.bridge.backend
        # Si el backend persiste su propio perfil (get_profile), se respeta el suyo.
        if name and hasattr(backend, "set_profile") and not hasattr(backend, "get_profile"):
            try:
                backend.set_profile(name)  # type: ignore[attr-defined]
            except Exception:
                pass

    def _profile_changed(self, *_args: object) -> None:
        """Tras cualquier set_profile / set_profile_settings / reset: cabezal, dpi de vista previa, (exp.)."""
        self.refresh_head_width()
        self._update_connection_widgets(self.bridge.status())
        self.scene.schedule_preview()

    def open_connect_dialog(self) -> None:
        dlg = ConnectDialog(self.bridge, self.settings, self)
        dlg.profileChanged.connect(self._profile_changed)
        dlg.exec()
        self._profile_changed()

    def open_print_dialog(self) -> None:
        self.view.finish_text_edit(commit=True)
        PrintDialog(self.bridge, [self.model.doc], self.settings, self,
                    open_connect=self.open_connect_dialog).exec()

    # ------------------------------------------------ perfil / ajustes de impresora
    def refresh_head_width(self) -> None:
        """Ancho del cabezal del perfil activo -> aviso en el lienzo."""
        self.scene.set_head_width(head_width_mm(self.bridge.backend))

    def _notify_experimental(self) -> None:
        """Aviso no modal, una sola vez por perfil y sesión, si el perfil es experimental."""
        prof = active_profile(self.bridge.backend)
        if prof is None or is_verified(self.bridge.backend, prof):
            return
        key = profile_name(prof)
        if key in self._experimental_notified:
            return
        self._experimental_notified.add(key)
        self.statusBar().showMessage(
            tr("This printer is experimental in TitulusPrint beta. Please report results."), 15000)

    def open_printer_settings(self) -> None:
        d = self.model.doc
        dlg = PrinterSettingsDialog(self.bridge, self.settings, (d.width_mm, d.height_mm, d.gap_mm), self)
        dlg.settingsChanged.connect(self._profile_changed)
        dlg.exec()
        self._profile_changed()

    def open_batch_dialog(self) -> None:
        self.view.finish_text_edit(commit=True)
        BatchDialog(self.bridge, self.model.doc, self.settings, self,
                    open_connect=self.open_connect_dialog).exec()

    def auto_reconnect(self) -> None:
        """Reconecta al último dispositivo si el usuario lo tiene activado."""
        if not self.settings.value(AUTO_RECONNECT_KEY, True, type=bool):
            return
        dev = load_last_device(self.settings)
        if dev is None or self.bridge.status().state != ConnState.DISCONNECTED:
            return
        self.statusBar().showMessage(tr("Reconnecting to {name}…", name=dev.name))
        self.bridge.run(self.bridge.backend.connect(dev), None,
                        lambda e: self.statusBar().showMessage(
                            tr("Could not reconnect to {name}: {error}", name=dev.name, error=error_text(e)), 8000))

    # ============================================================ idioma / about
    def choose_language(self, code: str) -> None:
        """Guarda el idioma; se aplica al reiniciar (la UI no se reconstruye en caliente)."""
        if code == str(self.settings.value(LANGUAGE_KEY, language())) and code == language():
            return
        self.settings.setValue(LANGUAGE_KEY, code)
        msg = {"en": "Restart TitulusPrint to apply the language.",
               "es": "Reinicia TitulusPrint para aplicar el idioma."}.get(code, tr("Restart TitulusPrint to apply the language."))
        self.statusBar().showMessage(msg, 10000)
        QMessageBox.information(self, tr("Language"), msg)

    def show_about(self) -> None:
        beta = f"<p><b>{tr('Beta')}</b> — {tr('This is a beta version. Please report any problems.')}</p>" if IS_BETA else ""
        QMessageBox.about(self, tr("About {app}", app=APP_NAME),
                          f"<h2>{APP_NAME} {display_version()}</h2>"
                          f"<p>{tr(APP_TAGLINE)}</p>{beta}"
                          f"<p><i>{tr('Titulus — “label” in Latin')}</i></p>"
                          f"<p style='color:gray'>{tr('Version {v}', v=__version__)}</p>")

    # ================================================================ cierre
    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        super().showEvent(event)
        if not getattr(self, "_fitted", False):
            self._fitted = True
            QTimer.singleShot(0, self.view.zoom_fit)

    def changeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().changeEvent(event)
        if event.type() == event.Type.PaletteChange and hasattr(self, "conn_label"):
            self._update_connection_widgets(self.bridge.status())

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if not self.maybe_save():
            event.ignore()
            return
        self.settings.setValue("window/geometry", self.saveGeometry())
        event.accept()
