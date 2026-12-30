"""Descubrimiento y resolución de fuentes del sistema."""
from __future__ import annotations

import logging
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from PIL import ImageFont

log = logging.getLogger(__name__)

FONT_EXTS = {".ttf", ".otf", ".ttc", ".otc"}


def font_dirs() -> list[Path]:
    """Carpetas de fuentes conocidas que existen en este sistema."""
    home = Path.home()
    cands = [
        Path("/System/Library/Fonts"),
        Path("/Library/Fonts"),
        home / "Library" / "Fonts",
        # Linux
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
        home / ".fonts",
        home / ".local" / "share" / "fonts",
    ]
    if sys.platform.startswith("win"):
        windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
        cands.append(windir / "Fonts")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            cands.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    return [p for p in cands if p.is_dir()]


@dataclass(frozen=True)
class FontFace:
    """Una cara concreta de fuente (archivo + índice en colecciones .ttc)."""
    family: str
    style: str
    path: str
    index: int = 0

    @property
    def is_bold(self) -> bool:
        s = self.style.lower()
        return any(k in s for k in ("bold", "black", "heavy", "semibold", "demibold"))

    @property
    def is_italic(self) -> bool:
        s = self.style.lower()
        return "italic" in s or "oblique" in s


class FontRegistry:
    """Escanea (una sola vez, perezosamente) y resuelve familia+estilo a una cara."""

    def __init__(self, dirs: list[Path] | None = None) -> None:
        self._dirs = dirs
        self._lock = threading.Lock()
        self._families: dict[str, list[FontFace]] | None = None

    def _scan(self) -> dict[str, list[FontFace]]:
        fams: dict[str, list[FontFace]] = {}
        for d in (self._dirs if self._dirs is not None else font_dirs()):
            for root, _dirs, files in os.walk(d):
                for fn in files:
                    if Path(fn).suffix.lower() not in FONT_EXTS:
                        continue
                    path = os.path.join(root, fn)
                    is_coll = fn.lower().endswith((".ttc", ".otc"))
                    for idx in range(32 if is_coll else 1):
                        try:
                            f = ImageFont.truetype(path, 10, index=idx)
                        except Exception:  # noqa: BLE001 - fuentes rotas o fin de colección
                            break
                        family, style = f.getname()
                        if family:
                            fams.setdefault(family, []).append(
                                FontFace(family, style or "Regular", path, idx))
        return fams

    def families(self) -> dict[str, list[FontFace]]:
        with self._lock:
            if self._families is None:
                try:
                    self._families = self._scan()
                except Exception as e:  # noqa: BLE001
                    log.warning("Font scan failed: %s", e)
                    self._families = {}
            return self._families

    def list_families(self) -> list[str]:
        """Familias visibles (se omiten las internas de macOS que empiezan por '.')."""
        return sorted((f for f in self.families() if not f.startswith(".")), key=str.casefold)

    def find_face(self, family: str, bold: bool, italic: bool) -> FontFace | None:
        """Mejor cara para la familia pedida (None si la familia no existe)."""
        fams = self.families()
        faces = fams.get(family)
        if faces is None:
            low = family.casefold()
            for name, fs in fams.items():
                if name.casefold() == low:
                    faces = fs
                    break
        if not faces:
            return None

        def score(f: FontFace) -> int:
            s = 0
            s += 0 if f.is_bold == bold else 10
            s += 0 if f.is_italic == italic else 10
            st = f.style.lower()
            # Preferir pesos "normales" frente a light/condensed/etc.
            for bad in ("light", "thin", "condensed", "narrow", "black", "heavy",
                        "semibold", "medium", "ultra", "extra", "compressed", "wide"):
                if bad in st:
                    s += 1
            return s

        return min(faces, key=score)

    def load(self, family: str, size_px: int, bold: bool = False,
             italic: bool = False) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, bool, bool]:
        """Carga la fuente; devuelve (fuente, falta_negrita, falta_cursiva) para sintetizar."""
        size_px = max(1, int(round(size_px)))
        face = self.find_face(family, bold, italic)
        if face is not None:
            try:
                font = ImageFont.truetype(face.path, size_px, index=face.index)
                return font, bold and not face.is_bold, italic and not face.is_italic
            except Exception as e:  # noqa: BLE001
                log.warning("Could not load %s: %s", face.path, e)
        return default_font(size_px), bold, italic


def default_font(size_px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Fuente por defecto de Pillow (escalable si hay FreeType)."""
    try:
        return ImageFont.load_default(size=size_px)
    except Exception:  # noqa: BLE001
        return ImageFont.load_default()


REGISTRY = FontRegistry()
