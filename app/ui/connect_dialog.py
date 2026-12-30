"""Diálogo «Conectar impresora»: buscar, conectar, desconectar y recordar el último dispositivo."""
from __future__ import annotations

from app.i18n import tr

import json
from dataclasses import asdict

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
                               QHeaderView, QLabel, QMessageBox, QProgressBar, QPushButton,
                               QTabBar, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from app.backend.api import ConnState, DeviceInfo, PrinterStatus, Transport
from app.ui.bridge import BackendBridge, error_text

TABS: list[tuple[str, tuple[Transport, ...]]] = [
    ("Bluetooth", ("ble",)), ("USB", ("usb",)), ("Simulated", ("mock",)),
]
TRANSPORT_NAMES = {"ble": "Bluetooth", "usb": "USB", "mock": "Simulated"}   # tr() al mostrar
LAST_DEVICE_KEY = "printer/last_device"
AUTO_RECONNECT_KEY = "printer/auto_reconnect"
PROFILE_KEY = "printer/profile"


def save_last_device(settings: QSettings, dev: DeviceInfo) -> None:
    settings.setValue(LAST_DEVICE_KEY, json.dumps(asdict(dev)))


def load_last_device(settings: QSettings) -> DeviceInfo | None:
    raw = settings.value(LAST_DEVICE_KEY, "")
    if not raw:
        return None
    try:
        return DeviceInfo(**json.loads(str(raw)))
    except (TypeError, ValueError):
        return None


class ConnectDialog(QDialog):
    profileChanged = Signal(str)        # perfil activo cambiado desde el combo
    def __init__(self, bridge: BackendBridge, settings: QSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Connect printer"))
        self.setMinimumSize(520, 380)
        self.bridge = bridge
        self.settings = settings
        self.devices: list[DeviceInfo] = []
        self._scanning = False

        self.tabs = QTabBar()
        for name, _t in TABS:
            self.tabs.addTab(tr(name))
        self.btn_scan = QPushButton(tr("Search"))
        self.btn_scan.setDefault(False)
        top = QHBoxLayout()
        top.addWidget(self.tabs, 1)
        top.addWidget(self.btn_scan)

        self.list = QTreeWidget()
        self.list.setHeaderLabels([tr("Name"), tr("Address"), "RSSI", tr("Type")])
        self.list.setRootIsDecorated(False)
        self.list.setAlternatingRowColors(True)
        self.list.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setMaximumHeight(6)
        self.busy.setTextVisible(False)
        self.busy.setVisible(False)

        self.state_label = QLabel()
        self.auto = QCheckBox(tr("Reconnect automatically when the app starts"))
        self.auto.setChecked(settings.value(AUTO_RECONNECT_KEY, True, type=bool))

        self.profile = QComboBox()
        self.profile_row = QWidget()
        pr = QHBoxLayout(self.profile_row)
        pr.setContentsMargins(0, 0, 0, 0)
        pr.addWidget(QLabel(tr("Printer profile:")))
        pr.addWidget(self.profile, 1)
        self._init_profiles()

        self.btn_connect = QPushButton(tr("Connect"))
        self.btn_disconnect = QPushButton(tr("Disconnect"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.addButton(self.btn_connect, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self.btn_disconnect, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.list, 1)
        lay.addWidget(self.busy)
        lay.addWidget(self.state_label)
        lay.addWidget(self.profile_row)
        lay.addWidget(self.auto)
        lay.addWidget(buttons)

        self.btn_scan.clicked.connect(self.scan)
        self.tabs.currentChanged.connect(lambda _i: self.scan())
        self.btn_connect.clicked.connect(self.connect_selected)
        self.btn_disconnect.clicked.connect(self.disconnect_device)
        self.list.itemDoubleClicked.connect(lambda *_: self.connect_selected())
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self.auto.toggled.connect(lambda v: self.settings.setValue(AUTO_RECONNECT_KEY, v))
        for w, n in ((self, "connectDialog"), (self.tabs, "transportTabs"), (self.btn_scan, "btnScan"),
                     (self.list, "deviceList"), (self.busy, "scanBusy"), (self.state_label, "connStateLabel"),
                     (self.auto, "autoReconnectCheck"), (self.profile, "profileCombo"),
                     (self.btn_connect, "btnConnect"), (self.btn_disconnect, "btnDisconnect")):
            w.setObjectName(n)
        bridge.statusChanged.connect(self._on_status)

        last = load_last_device(settings)
        if last is not None:
            for i, (_n, t) in enumerate(TABS):
                if last.transport in t:
                    self.tabs.setCurrentIndex(i)
                    break
        self._on_status(bridge.status())

    # ------------------------------------------------------------ perfiles
    def _init_profiles(self) -> None:
        backend = self.bridge.backend
        if not (hasattr(backend, "list_profiles") and hasattr(backend, "set_profile")):
            self.profile_row.setVisible(False)
            return
        try:
            profiles = list(backend.list_profiles())  # type: ignore[attr-defined]
        except Exception:
            self.profile_row.setVisible(False)
            return
        names: list[str] = []
        for p in profiles:   # admite str u objetos con .name/.description
            name = str(getattr(p, "name", p))
            desc = str(getattr(p, "description", "") or "")
            self.profile.addItem(f"{name} — {desc}" if desc else name, name)
            names.append(name)
        current = ""
        getter = getattr(backend, "get_profile", None)
        if callable(getter):
            try:
                cur = getter()
                current = str(getattr(cur, "name", cur))
            except Exception:
                current = ""
        if not current:
            current = str(self.settings.value(PROFILE_KEY, ""))
        if current in names:
            self.profile.setCurrentIndex(names.index(current))
        self.profile.currentIndexChanged.connect(
            lambda i: self._profile_chosen(str(self.profile.itemData(i))))

    def _profile_chosen(self, name: str) -> None:
        try:
            self.bridge.backend.set_profile(name)  # type: ignore[attr-defined]
            self.settings.setValue(PROFILE_KEY, name)
            self.profileChanged.emit(name)
        except Exception as exc:
            QMessageBox.warning(self, tr("Profile"), tr("Could not apply the profile:\n{error}", error=error_text(exc)))

    # ------------------------------------------------------------- búsqueda
    def transports(self) -> tuple[Transport, ...]:
        return TABS[self.tabs.currentIndex()][1]

    def scan(self) -> None:
        if self._scanning:
            return
        self._scanning = True
        self.busy.setVisible(True)
        self.btn_scan.setEnabled(False)
        self.btn_scan.setText(tr("Searching…"))
        self.list.clear()
        transports = self.transports()
        try:
            fut = self.bridge.backend.scan(transports)
        except Exception as exc:
            self._scan_failed(exc)
            return
        self.bridge.run(fut, lambda devs: self._scan_done(devs, transports), self._scan_failed)

    def _scan_finished(self) -> None:
        self._scanning = False
        self.busy.setVisible(False)
        self.btn_scan.setEnabled(True)
        self.btn_scan.setText(tr("Search"))

    def _scan_done(self, devices: list[DeviceInfo], transports: tuple[Transport, ...]) -> None:
        self._scan_finished()
        if transports != self.transports():   # el usuario cambió de pestaña mientras tanto
            self.scan()
            return
        # El backend puede añadir la impresora simulada a cualquier búsqueda: filtra por pestaña.
        self.devices = [d for d in devices if d.transport in transports]
        self.list.clear()
        last = load_last_device(self.settings)
        for d in self.devices:
            it = QTreeWidgetItem([d.name, d.address, "" if d.rssi is None else f"{d.rssi} dBm",
                                  tr(TRANSPORT_NAMES.get(d.transport, d.transport))])
            it.setData(0, Qt.ItemDataRole.UserRole, d)
            self.list.addTopLevelItem(it)
            if last and last.address == d.address:
                it.setSelected(True)
        if self.devices and not self.list.selectedItems():
            self.list.topLevelItem(0).setSelected(True)
        if not self.devices:
            self.state_label.setText(tr("No devices found. Check that the printer is on and nearby."))
        self.list.resizeColumnToContents(0)
        self._update_buttons()

    def _scan_failed(self, exc: BaseException) -> None:
        self._scan_finished()
        QMessageBox.warning(self, tr("Search printers"), tr("Error while searching for devices:\n{error}", error=error_text(exc)))

    # ------------------------------------------------------------- conexión
    def selected_device(self) -> DeviceInfo | None:
        items = self.list.selectedItems()
        return items[0].data(0, Qt.ItemDataRole.UserRole) if items else None

    def connect_selected(self) -> None:
        dev = self.selected_device()
        if dev is None:
            return
        self.btn_connect.setEnabled(False)

        def ok(_r: object) -> None:
            save_last_device(self.settings, dev)
            self._update_buttons()

        def fail(exc: BaseException) -> None:
            self._update_buttons()
            QMessageBox.critical(self, tr("Connect"), tr("Could not connect to “{name}”:\n{error}", name=dev.name, error=error_text(exc)))

        self.bridge.run(self.bridge.backend.connect(dev), ok, fail)

    def disconnect_device(self) -> None:
        self.bridge.user_disconnect = True
        self.bridge.run(self.bridge.backend.disconnect(), None,
                        lambda e: QMessageBox.warning(self, tr("Disconnect"), error_text(e)))

    # --------------------------------------------------------------- estado
    def _on_status(self, st: PrinterStatus) -> None:
        names = {ConnState.DISCONNECTED: tr("Disconnected"), ConnState.CONNECTING: tr("Connecting…"),
                 ConnState.CONNECTED: tr("Connected"), ConnState.PRINTING: tr("Printing"),
                 ConnState.ERROR: tr("Error")}
        dev = f" — {st.device.name}" if st.device else ""
        msg = f" · {st.message}" if st.message else ""
        self.state_label.setText(tr("Status: {state}", state=names.get(st.state, st.state)) + f"{dev}{msg}")
        self._update_buttons()

    def _update_buttons(self) -> None:
        st = self.bridge.status().state
        busy = st in (ConnState.CONNECTING, ConnState.PRINTING)
        self.btn_connect.setEnabled(self.selected_device() is not None and not busy)
        self.btn_disconnect.setEnabled(st in (ConnState.CONNECTED, ConnState.ERROR))

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        super().showEvent(event)
        if not self.devices and not self._scanning:
            self.scan()
