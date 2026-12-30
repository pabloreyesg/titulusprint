"""Puente asíncrono entre el backend (hilos propios) y la UI de Qt.

- `BackendBridge.statusChanged` re-emite los callbacks `on_status` del backend en
  el hilo de la UI (la señal se emite desde el hilo del backend y Qt la entrega
  con QueuedConnection al receptor que vive en el hilo principal).
- `BackendBridge.run(future, on_ok, on_error)` llama a los callbacks en el hilo de
  la UI cuando el Future termina, sin bloquear nunca.
"""
from __future__ import annotations

from app.i18n import tr

from concurrent.futures import CancelledError, Future
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, Signal, Slot

from app.backend.api import PrinterBackend, PrinterStatus


def error_text(exc: BaseException) -> str:
    """Mensaje legible en español para mostrar en un QMessageBox."""
    if isinstance(exc, CancelledError):
        return tr("Operation cancelled.")
    if isinstance(exc, TimeoutError):
        return tr("The operation took too long (timed out).")
    msg = str(exc).strip()
    return msg or exc.__class__.__name__


class _FutureWatcher(QObject):
    finished = Signal(object, object)   # (resultado, excepción | None)

    def __init__(self, on_ok: Callable[[Any], None] | None,
                 on_error: Callable[[BaseException], None] | None,
                 parent: QObject) -> None:
        super().__init__(parent)
        self._on_ok = on_ok
        self._on_error = on_error
        self.finished.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def attach(self, future: Future[Any]) -> None:
        future.add_done_callback(self._from_any_thread)

    def _from_any_thread(self, future: Future[Any]) -> None:
        # Se ejecuta en el hilo del backend (o en el actual si ya había terminado).
        try:
            result, exc = future.result(), None
        except BaseException as e:  # noqa: BLE001 - se reenvía a la UI
            result, exc = None, e
        self.finished.emit(result, exc)

    @Slot(object, object)
    def _deliver(self, result: Any, exc: BaseException | None) -> None:
        try:
            if exc is None:
                if self._on_ok:
                    self._on_ok(result)
            elif self._on_error:
                self._on_error(exc)
        finally:
            self.deleteLater()


class BackendBridge(QObject):
    statusChanged = Signal(object)          # PrinterStatus, en el hilo de la UI
    _statusFromThread = Signal(object)

    def __init__(self, backend: PrinterBackend, simulated: bool = False,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.backend = backend
        self.simulated = simulated
        # True mientras el usuario pide desconectar: así la UI distingue una
        # desconexión voluntaria de una pérdida inesperada de conexión.
        self.user_disconnect = False
        self._statusFromThread.connect(self.statusChanged, Qt.ConnectionType.QueuedConnection)
        backend.on_status(self._statusFromThread.emit)

    def status(self) -> PrinterStatus:
        return self.backend.status()

    def run(self, future: Future[Any], on_ok: Callable[[Any], None] | None = None,
            on_error: Callable[[BaseException], None] | None = None) -> None:
        """Entrega el resultado de `future` en el hilo de la UI."""
        _FutureWatcher(on_ok, on_error, self).attach(future)
