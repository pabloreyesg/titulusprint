"""Cierre ordenado de la aplicación (evita segfaults al salir del intérprete).

Problema: los objetos Qt creados desde Python y cedidos a Qt con vida «estática»
(p. ej. un QMimeData pasado a QClipboard.setMimeData) sobreviven hasta los
destructores estáticos de QtGui, que se ejecutan cuando Python ya terminó;
destruir entonces su envoltorio de Shiboken provoca SIGSEGV.

Solución: liberar esos objetos mientras el intérprete sigue vivo.
"""
from __future__ import annotations

import atexit
import logging
from typing import Any

from PySide6.QtGui import QClipboard
from PySide6.QtWidgets import QApplication, QWidget

log = logging.getLogger(__name__)
_guard_installed = False


def release_clipboard(app: QApplication | None = None) -> None:
    """Sustituye el QMimeData creado en Python por datos creados en C++.

    Conserva el texto plano para otras aplicaciones (setText crea el QMimeData
    dentro de Qt, sin envoltorio Python) y descarta el formato propio.
    """
    app = app or QApplication.instance()  # type: ignore[assignment]
    if app is None:
        return
    try:
        cb = app.clipboard()
        for mode in (QClipboard.Mode.Clipboard, QClipboard.Mode.Selection):
            if mode == QClipboard.Mode.Selection and not cb.supportsSelection():
                continue
            md = cb.mimeData(mode)
            text = md.text() if md is not None and md.hasText() else ""
            cb.clear(mode)
            if text:
                cb.setText(text, mode)
    except RuntimeError:     # objetos Qt ya destruidos
        pass


def install_exit_guard() -> None:
    """Registra (una vez) la liberación del portapapeles en atexit, que corre
    mientras Python sigue vivo. Útil para scripts y tests que no llamen a
    `cleanup_before_exit`."""
    global _guard_installed
    if not _guard_installed:
        atexit.register(release_clipboard)
        _guard_installed = True


def cleanup_before_exit(app: QApplication, window: QWidget | None = None,
                        backend: Any | None = None) -> None:
    """Orden: portapapeles → backend (shutdown o disconnect) → ventana → eventos pendientes."""
    release_clipboard(app)
    if backend is not None:
        try:
            shutdown = getattr(backend, "shutdown", None)
            if callable(shutdown):
                shutdown()
            else:
                backend.disconnect().result(timeout=3)
        except Exception as exc:  # el cierre nunca debe fallar
            log.warning("Error while shutting down the backend: %s", exc)
    if window is not None:
        try:
            window.close()
            window.deleteLater()
        except RuntimeError:
            pass
    app.processEvents()
    app.sendPostedEvents(None, 0)   # procesa los DeferredDelete
    app.processEvents()
