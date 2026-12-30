"""Elección del backend: el real si está disponible, si no el simulado."""
from __future__ import annotations

import logging
import os

from app.backend.api import PrinterBackend

log = logging.getLogger(__name__)


def get_backend() -> tuple[PrinterBackend, bool]:
    """Devuelve (backend, es_simulado)."""
    if "1" in (os.environ.get("TITULUSPRINT_FAKE"), os.environ.get("PRINTLABEL_FAKE")):
        from app.ui.fake_backend import FakeBackend
        return FakeBackend(), True
    try:
        from app.backend.api import create_backend
        return create_backend(), False
    except ImportError as exc:
        log.warning("Real backend not available (%s); using the simulated one", exc)
        from app.ui.fake_backend import FakeBackend
        return FakeBackend(), True
