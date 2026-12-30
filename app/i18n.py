"""Internacionalización mínima (CONTRATO compartido frontend/backend).

Regla: todo texto visible para el usuario se escribe en INGLÉS en el código y se
envuelve con `tr()`. El inglés es el idioma por defecto. Las traducciones viven en
catálogos `app/locales/<lang>.py` con un dict `MESSAGES = {"English source": "Traducción"}`.

    from app.i18n import tr
    msg = tr("Connected to {name}", name=dev.name)

- Las plantillas usan str.format con argumentos con nombre; la traducción debe
  conservar los mismos {placeholders}.
- Si falta una traducción se usa el texto en inglés (nunca falla).
- Idioma: variable de entorno TITULUSPRINT_LANG ("en", "es"), si no la preferencia
  guardada con set_language(), si no "en". (El frontend puede ofrecer un selector en
  Preferencias y llamar set_language(); el cambio aplica al reiniciar la ventana.)
- Para extraer cadenas: grep de `tr("` sobre app/.
"""
from __future__ import annotations

import importlib
import os

AVAILABLE = {"en": "English", "es": "Español"}
DEFAULT = "en"

_lang = DEFAULT
_catalog: dict[str, str] = {}


def _load(lang: str) -> dict[str, str]:
    if lang == "en":
        return {}
    try:
        return dict(importlib.import_module(f"app.locales.{lang}").MESSAGES)
    except (ImportError, AttributeError):
        return {}


def set_language(lang: str | None) -> str:
    """Activa un idioma ('en', 'es'); valores desconocidos -> inglés. Devuelve el activo."""
    global _lang, _catalog
    lang = (lang or DEFAULT).split("_")[0].split("-")[0].lower()
    if lang not in AVAILABLE:
        lang = DEFAULT
    _lang, _catalog = lang, _load(lang)
    return _lang


def language() -> str:
    return _lang


def tr(text: str, /, **kwargs: object) -> str:
    """Traduce `text` (fuente en inglés) y aplica format(**kwargs) si hay argumentos."""
    out = _catalog.get(text, text)
    if kwargs:
        try:
            return out.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return text.format(**kwargs)
    return out


set_language(os.environ.get("TITULUSPRINT_LANG", DEFAULT))
