"""Configuración persistente del backend (~/.titulusprint/config.json).

Ruta: variable TITULUSPRINT_CONFIG; PRINTLABEL_CONFIG sigue valiendo como alias.
Migración: si existe ~/.printlabel/config.json y no la nueva, se copia al arrancar.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = Path.home() / ".titulusprint" / "config.json"
LEGACY_CONFIG_PATH = Path.home() / ".printlabel" / "config.json"
DEFAULT_JOBS_DIR = Path.home() / "Documents" / "TitulusPrint jobs"
LEGACY_JOBS_DIR = str(Path.home() / "Documents" / "printlabel_jobs")

DEFAULTS: dict[str, Any] = {
    "profile": "pt260_tspl",
    "serial_baudrate": 115200,
    "mock_dir": str(DEFAULT_JOBS_DIR),
    "show_mock": True,
}


def config_path_from_env() -> Path:
    """Ruta del config: TITULUSPRINT_CONFIG, PRINTLABEL_CONFIG (alias) o la de por defecto."""
    env = os.environ.get("TITULUSPRINT_CONFIG") or os.environ.get("PRINTLABEL_CONFIG")
    return Path(env).expanduser() if env else DEFAULT_CONFIG_PATH


def migrate_legacy_config(new: Path = DEFAULT_CONFIG_PATH,
                          old: Path = LEGACY_CONFIG_PATH) -> bool:
    """Copia ~/.printlabel/config.json a ~/.titulusprint/ si la nueva no existe."""
    try:
        if old.exists() and not new.exists():
            new.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old, new)
            log.info("Migrated config %s -> %s", old, new)
            return True
    except OSError as e:
        log.warning("Config migration failed: %s", e)
    return False


class Config:
    """Diccionario JSON con valores por defecto, thread-safe y guardado atómico."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path).expanduser() if path else config_path_from_env()
        if self.path == DEFAULT_CONFIG_PATH:
            migrate_legacy_config()
        self._lock = threading.Lock()
        self._data: dict[str, Any] = dict(DEFAULTS)
        self._load()

    def _load(self) -> None:
        try:
            if self.path.exists():
                data = json.loads(self.path.read_text("utf-8"))
                if isinstance(data, dict):
                    self._data.update(data)
                    if self._data.get("mock_dir") == LEGACY_JOBS_DIR:  # valor antiguo por defecto
                        self._data["mock_dir"] = str(DEFAULT_JOBS_DIR)
        except (OSError, ValueError) as e:
            log.warning("Could not read config %s: %s", self.path, e)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        """Asigna y guarda inmediatamente."""
        with self._lock:
            self._data[key] = value
            self._save_locked()

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), "utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("Could not save config %s: %s", self.path, e)
