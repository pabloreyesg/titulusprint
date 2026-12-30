"""Perfiles de impresora seleccionables (encoder + geometría + parámetros de envío)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.i18n import tr
from app.backend.protocols.base import Encoder
from app.backend.protocols.escpos_raster import EscPosRasterEncoder
from app.backend.protocols.phomemo_like import PhomemoLikeEncoder
from app.backend.protocols.tspl import TSPLEncoder

ENCODERS: dict[str, type[Encoder]] = {
    "tspl": TSPLEncoder,
    "escpos_raster": EscPosRasterEncoder,
    "phomemo_like": PhomemoLikeEncoder,
}


@dataclass(frozen=True)
class Profile:
    """Perfil de impresora.

    rotation_deg: giro horario aplicado al render antes de codificar (0/90/180/270).
    printhead_dots: ancho fijo del cabezal en puntos (centra/recorta); None = sin ajuste.
    chunk_size: bytes por escritura; None = por defecto del transporte
        (BLE: MTU-3 con tope 180; USB bulk: 4096; serie: 1024).
    delay_s: pausa entre trozos.
    verified: probado con hardware real (la UI muestra "Experimental" si es False).
    editable: sus ajustes se pueden cambiar con set_profile_settings() (generic_tspl).
    crop_to_head: TSPL; si la etiqueta es más ancha que printhead_dots se recorta por la
        derecha (no se rellena: TSPL SIZE usa el ancho de la etiqueta).
    warn_only: igual que crop_to_head pero NO recorta, solo avisa (pt260_tspl: el bitmap
        no cambia; 400 puntos = 50 mm es el ancho verificado, el máximo real puede ser mayor).
    x_offset_mm / y_offset_mm: desplazamiento del contenido. Se aplica desplazando el
        bitmap: offsets positivos -> coordenadas de BITMAP x,y; negativos -> se recorta
        el borde izquierdo/superior. (No se usan REFERENCE ni SHIFT.)
    default_gap_mm / default_density: valores sugeridos para la UI (documentos nuevos,
        diálogo de impresión); el backend imprime con doc.gap_mm y PrintOptions.density.
    speed: velocidad TSPL usada cuando PrintOptions.speed es None.
    """
    name: str
    description: str            # fuente en inglés; usar .label para mostrarla traducida
    encoder: str
    printhead_dots: int | None = None
    dpi: int = 203
    chunk_size: int | None = None
    delay_s: float = 0.0
    rotation_deg: int = 0
    head_offset_dots: int = 0
    verified: bool = False
    encoder_params: dict[str, Any] = field(default_factory=dict)
    editable: bool = False
    crop_to_head: bool = False
    warn_only: bool = False     # como crop_to_head pero sin recortar: solo avisa (pt260_tspl)
    printhead_width_mm: float | None = None
    x_offset_mm: float = 0.0
    y_offset_mm: float = 0.0
    default_gap_mm: float | None = None
    default_density: int | None = None
    speed: int | None = None

    @property
    def label(self) -> str:
        """Descripción traducida al idioma activo (tr())."""
        return tr(self.description)

    def make_encoder(self) -> Encoder:
        params = dict(self.encoder_params)
        if self.encoder == "tspl":
            params.setdefault("x_offset_dots", round(self.x_offset_mm * self.dpi / 25.4))
            params.setdefault("y_offset_dots", round(self.y_offset_mm * self.dpi / 25.4))
            params.setdefault("default_speed", self.speed)
        return ENCODERS[self.encoder](**params)

    def settings(self) -> dict[str, Any]:
        """Ajustes en el formato de get_profile_settings()."""
        return {
            "dpi": self.dpi,
            "printhead_width_mm": self.printhead_width_mm,
            "x_offset_mm": self.x_offset_mm,
            "y_offset_mm": self.y_offset_mm,
            "gap_mm": self.default_gap_mm,
            "density": self.default_density,
            "speed": self.speed,
            "direction": int(self.encoder_params.get("direction", 1)),
            "mirror": bool(self.encoder_params.get("mirror", 0)),
        }


PROFILES: dict[str, Profile] = {p.name: p for p in [
    Profile("pt260_tspl", "PT-260 · TSPL — verified (USB; Bluetooth in ack mode)", "tspl", verified=True,
            printhead_dots=400, printhead_width_mm=50.0, warn_only=True,
            default_gap_mm=3.0, default_density=8),
    Profile("generic_tspl", "Generic TSPL printer (experimental, adjustable)", "tspl",
            editable=True, crop_to_head=True, printhead_width_mm=104.0,
            printhead_dots=832, default_gap_mm=3.0, default_density=8),
    Profile("generic_escpos", "Generic ESC/POS printer · raster (experimental)",
            "escpos_raster", delay_s=0.01),
    Profile("pt260_tspl_rot90", "PT-260 · TSPL with the design rotated 90°", "tspl",
            rotation_deg=90),
    Profile("pt260_escpos", "PT-260 · ESC/POS raster (alternative, unverified)",
            "escpos_raster", delay_s=0.0),
    Profile("escpos_96_rot", "Generic 12 mm · ESC/POS raster, 96 px head (unverified)",
            "escpos_raster", printhead_dots=96, rotation_deg=90, delay_s=0.02),
    Profile("escpos_384", "Generic 58 mm · ESC/POS raster, 384 px head (unverified)",
            "escpos_raster", printhead_dots=384, delay_s=0.02),
    Profile("phomemo_d30", "Phomemo D30 style · 96 px rotated (unverified)",
            "phomemo_like", printhead_dots=96, rotation_deg=90, delay_s=0.02,
            encoder_params={"variant": "d30"}),
    Profile("phomemo_m110", "Phomemo M110 style · 384 px (unverified)",
            "phomemo_like", printhead_dots=384, delay_s=0.02,
            encoder_params={"variant": "m110"}),
]}

DEFAULT_PROFILE = "pt260_tspl"

SETTING_KEYS = ("dpi", "printhead_width_mm", "x_offset_mm", "y_offset_mm", "gap_mm",
                "density", "speed", "direction", "mirror")


def validate_settings(values: dict[str, Any]) -> dict[str, Any]:
    """Valida/normaliza ajustes de un perfil editable. ValueError (mensaje tr()) si no.

    dpi: 203 o 300 · printhead_width_mm: 10–120 · x/y_offset_mm: -20–20 ·
    gap_mm: 0–20 · density: 0–15 · speed: None o 1–6 · direction: 0/1 · mirror: bool.
    Claves desconocidas -> ValueError.
    """
    unknown = set(values) - set(SETTING_KEYS)
    if unknown:
        raise ValueError(tr("Unknown setting: {name}", name=", ".join(sorted(unknown))))
    out: dict[str, Any] = {}

    def num(key: str, lo: float, hi: float, integer: bool = False) -> None:
        if key not in values:
            return
        v = values[key]
        try:
            if isinstance(v, bool):
                raise TypeError
            fv = float(v)
            if integer and fv != int(fv):
                raise TypeError
        except (TypeError, ValueError):
            raise ValueError(tr("Invalid value for {name}: {value}", name=key, value=v)) from None
        if not lo <= fv <= hi:
            raise ValueError(tr("{name} must be between {min} and {max}", name=key,
                                min=f"{lo:g}", max=f"{hi:g}"))
        out[key] = int(fv) if integer else fv

    if "dpi" in values:
        if values["dpi"] not in (203, 300) or isinstance(values["dpi"], bool):
            raise ValueError(tr("dpi must be 203 or 300"))
        out["dpi"] = int(values["dpi"])
    num("printhead_width_mm", 10, 120)
    num("x_offset_mm", -20, 20)
    num("y_offset_mm", -20, 20)
    num("gap_mm", 0, 20)
    num("density", 0, 15, integer=True)
    if "speed" in values:
        if values["speed"] is None:
            out["speed"] = None
        else:
            num("speed", 1, 6, integer=True)
    if "direction" in values:
        if values["direction"] not in (0, 1) or isinstance(values["direction"], bool):
            raise ValueError(tr("direction must be 0 or 1"))
        out["direction"] = int(values["direction"])
    if "mirror" in values:
        if not isinstance(values["mirror"], bool):
            raise ValueError(tr("mirror must be true or false"))
        out["mirror"] = values["mirror"]
    return out


def apply_settings(base: Profile, values: dict[str, Any]) -> Profile:
    """Perfil base con los ajustes (ya validados) aplicados."""
    import dataclasses
    v = {**base.settings(), **values}
    dpi = int(v["dpi"])
    width = v["printhead_width_mm"]
    dots = (int(width * dpi / 25.4) // 8) * 8 if width else base.printhead_dots
    params = {**base.encoder_params, "direction": int(v["direction"]),
              "mirror": 1 if v["mirror"] else 0}
    return dataclasses.replace(
        base, dpi=dpi, printhead_width_mm=width, printhead_dots=dots,
        x_offset_mm=float(v["x_offset_mm"]), y_offset_mm=float(v["y_offset_mm"]),
        default_gap_mm=v["gap_mm"], default_density=v["density"], speed=v["speed"],
        encoder_params=params)


def detect_profile(device_id: dict[str, str]) -> str | None:
    """Perfil según el IEEE 1284 Device ID (claves en mayúsculas).

    MODEL PT260/PT-260 -> "pt260_tspl" (verificado); COMMAND SET con TSC/TSPL ->
    "generic_tspl"; solo ESC/POS -> "generic_escpos"; si no hay datos -> None.
    """
    if not device_id:
        return None
    model = (device_id.get("MODEL") or device_id.get("MDL") or "").upper()
    cmd = (device_id.get("COMMAND SET") or device_id.get("CMD") or "").upper()
    if model.replace("-", "") .startswith("PT260"):
        return "pt260_tspl"
    if "TSPL" in cmd or "TSC" in cmd:
        return "generic_tspl"
    if "ESC/POS" in cmd or "ESCPOS" in cmd:
        return "generic_escpos"
    return None


def get_profile(name: str | None) -> Profile:
    """Perfil por nombre (o el de por defecto si no existe)."""
    return PROFILES.get(name or "", PROFILES[DEFAULT_PROFILE])
