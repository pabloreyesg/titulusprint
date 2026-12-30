"""Diálogo «Printer settings…»: perfil activo, verificado/experimental y ajustes editables."""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QSettings, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout,
                               QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)

from app.backend.api import ConnState, PrintOptions
from app.i18n import tr
from app.ui.bridge import BackendBridge, error_text
from app.ui.conn_status import state_color
from app.ui.profiles import (active_profile, calibration_document, list_profiles, profile_description,
                             profile_name, profile_settings, is_verified)

SETTING_WIDGETS = ("dpi", "printhead_width_mm", "x_offset_mm", "y_offset_mm", "gap_mm",
                   "density", "speed", "direction", "mirror")


def _dspin(lo: float, hi: float, step: float = 0.1, decimals: int = 1, suffix: str = " mm") -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setSingleStep(step)
    s.setDecimals(decimals)
    s.setSuffix(suffix)
    return s


class PrinterSettingsDialog(QDialog):
    settingsChanged = Signal()          # perfil o ajustes guardados (p. ej. para refrescar el lienzo)

    def __init__(self, bridge: BackendBridge, settings: QSettings, doc_size: tuple[float, float, float],
                 parent: QWidget | None = None,
                 confirm: Callable[[str, str], bool] | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("printerSettingsDialog")
        self.setWindowTitle(tr("Printer settings"))
        self.setMinimumWidth(460)
        self.bridge = bridge
        self.backend = bridge.backend
        self.settings = settings
        self.doc_size = doc_size            # (ancho, alto, gap) de la etiqueta actual
        self._confirm = confirm or self._ask

        # --- perfil
        self.profile = QComboBox()
        self.profile.setObjectName("settingsProfileCombo")
        self.badge = QLabel()
        self.badge.setObjectName("profileBadge")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setMinimumWidth(96)
        self.detected = QLabel()
        self.detected.setObjectName("detectedProfileLabel")
        self.description = QLabel()
        self.description.setObjectName("profileDescription")
        self.description.setWordWrap(True)
        top = QHBoxLayout()
        top.addWidget(self.profile, 1)
        top.addWidget(self.badge)
        prof_box = QGroupBox(tr("Profile"))
        pv = QVBoxLayout(prof_box)
        pv.addLayout(top)
        pv.addWidget(self.description)
        pv.addWidget(self.detected)

        # --- ajustes
        self.dpi = QComboBox()
        self.dpi.setObjectName("dpiCombo")
        for v in (203, 300):
            self.dpi.addItem(f"{v} dpi", v)
        self.head = _dspin(10, 120, 0.5)
        self.head.setObjectName("headWidthSpin")
        self.off_x = _dspin(-20, 20)
        self.off_x.setObjectName("offsetXSpin")
        self.off_y = _dspin(-20, 20)
        self.off_y.setObjectName("offsetYSpin")
        self.gap = _dspin(0, 20, 0.5)
        self.gap.setObjectName("defaultGapSpin")
        self.density = QSpinBox()
        self.density.setRange(0, 15)
        self.density.setObjectName("defaultDensitySpin")
        self.speed = QComboBox()
        self.speed.setObjectName("speedCombo")
        self.speed.addItem(tr("Auto"), None)
        for v in range(1, 7):
            self.speed.addItem(str(v), v)
        self.direction = QComboBox()
        self.direction.setObjectName("directionCombo")
        self.direction.addItem("0", 0)
        self.direction.addItem("1", 1)
        self.mirror = QCheckBox(tr("Mirror"))
        self.mirror.setObjectName("mirrorCheck")
        self.settings_box = QGroupBox(tr("Settings"))
        self.settings_box.setObjectName("profileSettingsBox")
        f = QFormLayout(self.settings_box)
        f.addRow(tr("Resolution"), self.dpi)
        f.addRow(tr("Printhead width"), self.head)
        f.addRow(tr("X offset"), self.off_x)
        f.addRow(tr("Y offset"), self.off_y)
        f.addRow(tr("Default gap"), self.gap)
        f.addRow(tr("Default density"), self.density)
        f.addRow(tr("Speed"), self.speed)
        f.addRow(tr("Direction"), self.direction)
        f.addRow("", self.mirror)
        self.readonly_note = QLabel(tr("This profile is fixed (verified); its settings cannot be edited."))
        self.readonly_note.setObjectName("profileReadOnlyNote")
        self.readonly_note.setWordWrap(True)

        # --- botones
        self.btn_save = QPushButton(tr("Save"))
        self.btn_save.setObjectName("btnSaveSettings")
        self.btn_save.setDefault(True)
        self.btn_restore = QPushButton(tr("Restore defaults"))
        self.btn_restore.setObjectName("btnRestoreDefaults")
        self.btn_test = QPushButton(tr("Print test label"))
        self.btn_test.setObjectName("btnTestLabel")
        self.btn_gap = QPushButton(tr("Detect gap"))
        self.btn_gap.setObjectName("btnDetectGap")
        self.btn_close = QPushButton(tr("Close"))
        self.btn_close.setObjectName("btnSettingsClose")
        self.status = QLabel()
        self.status.setObjectName("settingsStatus")
        self.status.setWordWrap(True)
        row1 = QHBoxLayout()
        row1.addWidget(self.btn_test)
        row1.addWidget(self.btn_gap)
        row1.addStretch(1)
        row2 = QHBoxLayout()
        row2.addWidget(self.btn_restore)
        row2.addStretch(1)
        row2.addWidget(self.btn_close)
        row2.addWidget(self.btn_save)

        lay = QVBoxLayout(self)
        lay.addWidget(prof_box)
        lay.addWidget(self.settings_box)
        lay.addWidget(self.readonly_note)
        lay.addLayout(row1)
        lay.addWidget(self.status)
        lay.addLayout(row2)

        self.btn_save.clicked.connect(self.save)
        self.btn_restore.clicked.connect(self.restore_defaults)
        self.btn_test.clicked.connect(self.print_test_label)
        self.btn_gap.clicked.connect(self.detect_gap)
        self.btn_close.clicked.connect(self.reject)
        self.profile.currentIndexChanged.connect(lambda _i: self.load_profile(self.current_name()))
        bridge.statusChanged.connect(lambda _s: self._update_buttons())

        self._fill_profiles()
        self._update_buttons()

    # ---------------------------------------------------------------- perfiles
    def _fill_profiles(self) -> None:
        profiles = list_profiles(self.backend)
        active = active_profile(self.backend)
        active_name = profile_name(active) if active is not None else ""
        with QSignalBlocker(self.profile):
            self.profile.clear()
            for p in profiles:
                name = profile_name(p)
                desc = profile_description(p)
                self.profile.addItem(f"{name} — {desc}" if desc else name, name)
                self.profile.setItemData(self.profile.count() - 1, p, Qt.ItemDataRole.UserRole + 1)
            if active_name:
                i = self.profile.findData(active_name)
                if i >= 0:
                    self.profile.setCurrentIndex(i)
        det = getattr(self.backend, "detected_profile", None)
        name = None
        if callable(det):
            try:
                name = det()
            except Exception:
                name = None
        self.detected.setText(tr("Detected on connection: {name}", name=name) if name
                              else tr("Detected on connection: —"))
        self.load_profile(self.current_name())

    def current_name(self) -> str:
        return str(self.profile.currentData() or "")

    def current_profile(self) -> Any:
        return self.profile.currentData(Qt.ItemDataRole.UserRole + 1) or self.current_name()

    def load_profile(self, name: str) -> None:
        p = self.current_profile()
        s = profile_settings(self.backend, name) if name else {}
        verified = is_verified(self.backend, p)
        self.set_badge(verified)
        self.description.setText(profile_description(p))
        self.editable = bool(s.get("editable", False)) and hasattr(self.backend, "set_profile_settings")
        self._fill_settings(s)
        for w in (self.dpi, self.head, self.off_x, self.off_y, self.gap, self.density, self.speed,
                  self.direction, self.mirror):
            w.setEnabled(self.editable)
        self.readonly_note.setVisible(not self.editable)
        self.btn_restore.setEnabled(self.editable)
        self._update_buttons()

    def set_badge(self, verified: bool) -> None:
        if verified:
            text, color = tr("Verified"), state_color(ConnState.CONNECTED)
        else:
            text, color = tr("Experimental"), state_color(ConnState.CONNECTING)
        self.badge.setText(text)
        self.badge.setProperty("verified", verified)
        self.badge.setStyleSheet(f"QLabel#profileBadge {{ background: {color.name()}; color: white;"
                                 " font-weight: 600; border-radius: 9px; padding: 2px 10px; }")

    def _fill_settings(self, s: dict[str, Any]) -> None:
        def setv(w: QWidget, fn: Callable[[Any], None], v: Any) -> None:
            with QSignalBlocker(w):
                fn(v)
        setv(self.dpi, self.dpi.setCurrentIndex, max(0, self.dpi.findData(int(s.get("dpi") or 203))))
        setv(self.head, self.head.setValue, float(s.get("printhead_width_mm") or 48.0))
        setv(self.off_x, self.off_x.setValue, float(s.get("x_offset_mm") or 0.0))
        setv(self.off_y, self.off_y.setValue, float(s.get("y_offset_mm") or 0.0))
        setv(self.gap, self.gap.setValue, float(s.get("gap_mm") if s.get("gap_mm") is not None else 3.0))
        setv(self.density, self.density.setValue, int(s.get("density") if s.get("density") is not None else 8))
        sp = s.get("speed")
        setv(self.speed, self.speed.setCurrentIndex, 0 if sp is None else max(0, self.speed.findData(int(sp))))
        setv(self.direction, self.direction.setCurrentIndex, max(0, self.direction.findData(int(s.get("direction", 1)))))
        setv(self.mirror, self.mirror.setChecked, bool(s.get("mirror", False)))

    def values(self) -> dict[str, Any]:
        return {
            "dpi": int(self.dpi.currentData()), "printhead_width_mm": self.head.value(),
            "x_offset_mm": self.off_x.value(), "y_offset_mm": self.off_y.value(), "gap_mm": self.gap.value(),
            "density": self.density.value(), "speed": self.speed.currentData(),
            "direction": int(self.direction.currentData()), "mirror": self.mirror.isChecked(),
        }

    # ----------------------------------------------------------------- acciones
    def save(self) -> bool:
        name = self.current_name()
        try:
            if hasattr(self.backend, "set_profile") and name:
                self.backend.set_profile(name)  # type: ignore[attr-defined]
                self.settings.setValue("printer/profile", name)
            if self.editable:
                self.backend.set_profile_settings(name, self.values())  # type: ignore[attr-defined]
        except Exception as exc:
            QMessageBox.warning(self, tr("Printer settings"), tr("Could not save the settings:\n{error}",
                                                                 error=error_text(exc)))
            return False
        self.status.setText(tr("Settings saved."))
        self.settingsChanged.emit()
        return True

    def restore_defaults(self) -> None:
        """Rellena los valores por defecto del perfil (se aplican al pulsar Save)."""
        name = self.current_name()
        reset = getattr(self.backend, "reset_profile_settings", None)
        if callable(reset):
            try:
                reset(name)
                self.load_profile(name)
                self.status.setText(tr("Defaults restored."))
                self.settingsChanged.emit()
                return
            except Exception as exc:
                QMessageBox.warning(self, tr("Printer settings"), error_text(exc))
                return
        defaults: dict[str, Any] = {}
        try:   # valores de fábrica del registro de perfiles (sin ajustes guardados)
            from app.backend.protocols.registry import PROFILES
            if name in PROFILES:
                defaults = dict(PROFILES[name].settings())
        except Exception:
            defaults = {}
        self._fill_settings(defaults)
        self.status.setText(tr("Default values loaded. Press Save to apply them."))

    def _connected(self) -> bool:
        return self.bridge.status().state == ConnState.CONNECTED

    def _update_buttons(self) -> None:
        conn = self._connected()
        self.btn_test.setEnabled(conn)
        self.btn_gap.setEnabled(conn and hasattr(self.backend, "calibrate"))
        tip = "" if conn else tr("Connect a printer first")
        self.btn_test.setToolTip(tip)
        self.btn_gap.setToolTip(tip if not conn else tr("Experimental: the printer measures the gap"))

    def test_document(self) -> Any:
        w, h, gap = self.doc_size
        dpi = int(self.dpi.currentData()) if self.editable else int(profile_settings(
            self.backend, self.current_name()).get("dpi") or 203)
        caption = tr("{app} test · {profile} · {dpi} dpi · {w}×{h} mm", app="TitulusPrint",
                     profile=self.current_name() or "—", dpi=dpi, w=f"{w:g}", h=f"{h:g}")
        return calibration_document(w, h, dpi, gap, caption)

    def print_test_label(self) -> None:
        if not self._connected():
            QMessageBox.warning(self, tr("Print test label"), tr("The printer is not connected."))
            return
        doc = self.test_document()
        self.btn_test.setEnabled(False)
        self.status.setText(tr("Printing test label…"))

        def ok(_r: object) -> None:
            self.status.setText(tr("Test label sent."))
            self._update_buttons()

        def fail(exc: BaseException) -> None:
            self._update_buttons()
            self.status.setText("")
            QMessageBox.critical(self, tr("Print test label"), tr("Could not print:\n{error}", error=error_text(exc)))

        opts = PrintOptions(copies=1, density=self.density.value() if self.editable else 8)
        self.bridge.run(self.backend.print_label(doc, opts), ok, fail)

    def _ask(self, title: str, text: str) -> bool:
        return QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes

    def detect_gap(self) -> None:
        if not self._confirm(tr("Detect gap"), tr("This will feed several labels. Continue?")):
            return
        try:
            fut = self.backend.calibrate()  # type: ignore[attr-defined]
        except Exception as exc:
            QMessageBox.warning(self, tr("Detect gap"), error_text(exc))
            return
        self.status.setText(tr("Detecting gap…"))
        self.bridge.run(fut, lambda _r: self.status.setText(tr("Gap detection sent (experimental).")),
                        lambda e: (self.status.setText(""),
                                   QMessageBox.warning(self, tr("Detect gap"), error_text(e))))
