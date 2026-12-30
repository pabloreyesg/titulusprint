"""Subproceso QA (BUG-12): crea la app offscreen, copia un elemento y sale.

Uso: copy_and_exit.py <modo> donde modo es una combinación separada por comas de:
  cleanup   -> llama a cleanup_before_exit antes de salir
  mock      -> conecta y desconecta la impresora simulada
  fake      -> usa FakeBackend en vez del backend real
  sysexit   -> sale con sys.exit(0) (por defecto: final normal del script)
Escribe en QA_OUT un JSON con lo observado en el portapapeles antes de salir.
"""
import json
import os
import sys

os.environ["QT_QPA_PLATFORM"] = "offscreen"
mode = set(sys.argv[1].split(",")) if len(sys.argv) > 1 and sys.argv[1] else set()

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
from app.ui.bridge import BackendBridge  # noqa: E402
from app.ui.main_window import MainWindow, CLIP_MIME  # noqa: E402

if "fake" in mode:
    from app.ui.fake_backend import FakeBackend
    backend = FakeBackend(delay_s=0.01)
else:
    from app.backend.service import PrinterService
    backend = PrinterService()
settings = QSettings(os.environ["QA_SETTINGS"], QSettings.Format.IniFormat)
settings.setValue("printer/auto_reconnect", False)
win = MainWindow(BackendBridge(backend, "fake" in mode), settings)
win.show()
t = win.add_text()
win._props_edited(t.id, {"text": "Texto copiado QA"}, "")
win.copy_selection()
app.processEvents()
md = app.clipboard().mimeData()
out = {"has_custom": md.hasFormat(CLIP_MIME), "text": md.text()}
if "mock" in mode and "fake" not in mode:
    from app.backend.transports.mock import MOCK_DEVICE
    backend.connect(MOCK_DEVICE).result(5)
    backend.disconnect().result(5)
win.undo.setClean()
if "cleanup" in mode:
    from app.ui.lifecycle import cleanup_before_exit
    cleanup_before_exit(app, win, backend)
    md = app.clipboard().mimeData()
    out["after_cleanup"] = {"has_custom": md.hasFormat(CLIP_MIME), "text": md.text()}
else:
    if hasattr(backend, "shutdown"):
        backend.shutdown()
with open(os.environ["QA_OUT"], "w", encoding="utf-8") as f:
    json.dump(out, f)
if "sysexit" in mode:
    sys.exit(0)
