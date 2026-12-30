"""Acceso tolerante a los extras de perfil del backend (detectados con hasattr).

Los perfiles pueden ser objetos `Profile` (backend real) o simples `str` (fake).
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.model.label import LabelDocument, ShapeElement, TextElement


def profile_name(p: Any) -> str:
    return str(getattr(p, "name", p))


def profile_description(p: Any) -> str:
    return str(getattr(p, "label", None) or getattr(p, "description", "") or "")


def list_profiles(backend: Any) -> list[Any]:
    fn = getattr(backend, "list_profiles", None)
    try:
        return list(fn()) if callable(fn) else []
    except Exception:
        return []


def active_profile(backend: Any) -> Any | None:
    fn = getattr(backend, "get_profile", None)
    try:
        return fn() if callable(fn) else None
    except Exception:
        return None


def profile_settings(backend: Any, name: str) -> dict[str, Any]:
    fn = getattr(backend, "get_profile_settings", None)
    try:
        return dict(fn(name)) if callable(fn) else {}
    except Exception:
        return {}


def is_verified(backend: Any, p: Any) -> bool:
    """True si el perfil está verificado. Si el backend no lo indica, se asume verificado."""
    if p is None:
        return True
    if hasattr(p, "verified"):
        return bool(p.verified)
    s = profile_settings(backend, profile_name(p))
    return bool(s.get("verified", True))


def head_width_mm(backend: Any) -> float | None:
    """Ancho útil del cabezal del perfil activo (mm), o None si se desconoce."""
    p = active_profile(backend)
    if p is None:
        return None
    s = profile_settings(backend, profile_name(p))
    w = s.get("printhead_width_mm") or getattr(p, "printhead_width_mm", None)
    if w:
        return float(w)
    dots, dpi = getattr(p, "printhead_dots", None), s.get("dpi") or getattr(p, "dpi", 203)
    if dots and dpi:
        return float(dots) * 25.4 / float(dpi)
    return None


def active_dpi(backend: Any) -> int | None:
    """dpi del perfil activo según el backend (None si no lo expone)."""
    p = active_profile(backend)
    if p is None:
        return None
    dpi = profile_settings(backend, profile_name(p)).get("dpi") or getattr(p, "dpi", None)
    try:
        return int(dpi) if dpi else None
    except (TypeError, ValueError):
        return None


def render_preview(backend: Any, doc: LabelDocument) -> Any:
    """backend.render(doc) con el dpi del perfil activo (copia superficial del doc si difiere)."""
    dpi = active_dpi(backend)
    if dpi and dpi != doc.dpi:
        doc = replace(doc, dpi=dpi)
    return backend.render(doc)


def calibration_document(width_mm: float, height_mm: float, dpi: int, gap_mm: float,
                         caption: str) -> LabelDocument:
    """Etiqueta de calibración: borde de 1 px, cruces en las esquinas, regla en mm y texto."""
    px = 25.4 / dpi
    els: list[Any] = [ShapeElement(shape="rect", x_mm=0, y_mm=0, width_mm=width_mm, height_mm=height_mm,
                                   stroke_mm=px)]
    arm = min(4.0, width_mm / 6, height_mm / 6)
    m = 1.5
    for cx, cy in ((m + arm / 2, m + arm / 2), (width_mm - m - arm / 2, m + arm / 2),
                   (m + arm / 2, height_mm - m - arm / 2), (width_mm - m - arm / 2, height_mm - m - arm / 2)):
        els.append(ShapeElement(shape="line", x_mm=cx - arm / 2, y_mm=cy, width_mm=arm, height_mm=0, stroke_mm=px))
        els.append(ShapeElement(shape="line", x_mm=cx, y_mm=cy - arm / 2, width_mm=0, height_mm=arm, stroke_mm=px))
    # Regla horizontal (marca cada mm, larga cada 5 mm, más larga cada 10 mm)
    y0 = height_mm / 2 + 1
    els.append(ShapeElement(shape="line", x_mm=0, y_mm=y0, width_mm=width_mm, height_mm=0, stroke_mm=px))
    x = 1.0
    while x < width_mm - 0.01:
        n = round(x)
        tick = 3.0 if n % 10 == 0 else 2.0 if n % 5 == 0 else 1.0
        els.append(ShapeElement(shape="line", x_mm=x, y_mm=y0 - tick, width_mm=0, height_mm=tick, stroke_mm=px))
        x += 1.0
    els.append(TextElement(text=caption, x_mm=2, y_mm=y0 + 1, width_mm=max(5.0, width_mm - 4),
                           height_mm=max(3.0, height_mm - y0 - 3), font_size_pt=7, align="center",
                           valign="top", fit="shrink"))
    return LabelDocument(width_mm=width_mm, height_mm=height_mm, dpi=dpi, gap_mm=gap_mm,
                         elements=els, name="calibration")
