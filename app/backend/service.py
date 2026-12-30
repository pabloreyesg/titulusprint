"""PrinterService: implementación de PrinterBackend (ver app/backend/api.py).

Corre un event loop asyncio propio en un hilo daemon. Los métodos públicos son
thread-safe; los lentos devuelven concurrent.futures.Future.

Extras fuera del Protocol (documentados para el frontend / herramientas):
- list_profiles() -> list[Profile]; get_profile() -> Profile; set_profile(name)
  (se guarda en ~/.titulusprint/config.json).
- send_raw(data: bytes) -> Future[None]: envía bytes tal cual (diagnóstico).
- reset_profile_settings(name): borra los ajustes guardados de un perfil editable.
- get_profile_settings(name) -> dict; set_profile_settings(name, dict) (solo
  perfiles editables: generic_tspl; ValueError con mensaje tr() si es inválido).
- detected_profile() -> str | None: perfil deducido del IEEE 1284 Device ID al
  conectar. Al conectar se usa, por orden: el perfil guardado para ese dispositivo
  (config "device_profiles", escrito por set_profile() con dispositivo conectado o
  remember=True), si no el detectado (salvo auto_profile=false; solo en memoria, no
  se guarda), si no el activo. device_key(device) da la clave usada.
- calibrate(force=False) -> Future[None]: GAPDETECT TSPL (experimental).
- notifications() -> list[bytes]: últimas notificaciones recibidas (diagnóstico).
- jobs_dir: carpeta donde la "Simulated printer" guarda PNG + .bin.
- shutdown(): desconecta y detiene el hilo del backend.

Semántica: cancel() aborta el trabajo en curso y los encolados; su Future termina
sin excepción y el estado queda con message=tr("Printing cancelled") (sin trabajos
activos cancel() no hace nada). Antes de imprimir se consulta el estado: tapa
abierta, sin papel o un error reportado (TSPL 0x02 atasco, 0x80 error) bloquean la
impresión con PrinterError. Tras shutdown(), los métodos con Future fallan con
PrinterError(tr("The service is stopped")). scan() siempre
añade la "Simulated printer" (salvo config show_mock=false).
Todos los mensajes visibles van en inglés envueltos en tr() (app/i18n.py).
"""
from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import dataclasses
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Coroutine, TypeVar

from PIL import Image

from app.i18n import tr
from app.backend.api import (ConnState, DeviceInfo, PrinterStatus, PrintOptions, Transport as
                             TransportKind)
from app.backend.config import Config
from app.backend.fonts import REGISTRY
from app.backend.protocols.base import Encoder, LabelJob, StatusUpdate
from app.backend.protocols.registry import (PROFILES, Profile, apply_settings, detect_profile,
                                            get_profile, validate_settings)
from app.backend.render import list_fonts, prepare_for_head, render_document
from app.backend.transports.base import Transport, TransportError
from app.backend.transports.mock import MockTransport, mock_device
from app.model.label import LabelDocument

log = logging.getLogger(__name__)
T = TypeVar("T")

CONNECT_TIMEOUT_S = 25.0
RESYNC_MIN_TIMEOUT_S = 15.0
RESYNC_FALLBACK_RATE_BPS = 500.0   # velocidad supuesta si no se pudo medir (conservadora)
STATUS_WAIT_S = 0.8


RESYNC_FAILED_MSG = ("Printing cancelled, but the printer may still be waiting for data. "
                     "Turn it off and on before printing again.")


class PrintCancelled(Exception):
    """Uso interno: el usuario canceló la impresión."""


class PrinterError(RuntimeError):
    """Error de impresión con mensaje para el usuario (traducido con tr())."""


@dataclasses.dataclass
class PreparedLabel:
    doc: LabelDocument
    preview: Image.Image
    job: LabelJob
    warning: str | None = None   # p.ej. etiqueta más ancha que el cabezal (recortada)


def prepare_labels(docs: list[LabelDocument], copies: int, prof: Profile) -> list[PreparedLabel]:
    """Render + orientación al cabezal según el perfil (síncrono).

    - Si prof.dpi != doc.dpi se renderiza con el dpi del perfil (las medidas son mm).
    - prof.crop_to_head (TSPL genérico): si el bitmap es más ancho que el cabezal se
      recorta por la derecha y PreparedLabel.warning lo explica (tr()).
    - prof.warn_only (pt260_tspl): mismo aviso pero sin recortar (bytes intactos).
    - Si no, prof.printhead_dots centra/recorta como en prepare_for_head().
    """
    out = []
    for doc in docs:
        if doc.dpi != prof.dpi:
            doc = dataclasses.replace(doc, dpi=prof.dpi)
        img = render_document(doc)
        warning = None
        if prof.crop_to_head or prof.warn_only:
            head = prepare_for_head(img, prof.rotation_deg, None, prof.head_offset_dots)
            # ancho útil = cabezal menos el desplazamiento X positivo (BITMAP x)
            x_off = max(0, round(prof.x_offset_mm * prof.dpi / 25.4))
            dots = prof.printhead_dots - x_off if prof.printhead_dots else None
            if dots and head.width > dots:
                head_mm = prof.printhead_width_mm or prof.printhead_dots * 25.4 / prof.dpi
                if prof.crop_to_head:
                    head = head.crop((0, 0, max(8, dots // 8 * 8), head.height))
                    warning = tr("The label is wider than the print head ({label} mm > {head} mm); "
                                 "it will be cropped",
                                 label=f"{doc.width_mm:g}", head=f"{head_mm:g}")
                else:  # warn_only: no se tocan los bytes
                    warning = tr("The label is wider than the verified print width "
                                 "({label} mm > {head} mm); the edge may not print",
                                 label=f"{doc.width_mm:g}", head=f"{head_mm:g}")
        else:
            head = prepare_for_head(img, prof.rotation_deg, prof.printhead_dots,
                                    prof.head_offset_dots)
        w_mm, h_mm = doc.width_mm, doc.height_mm
        if prof.rotation_deg % 180:
            w_mm, h_mm = h_mm, w_mm
        out.append(PreparedLabel(doc, img, LabelJob(head, w_mm, h_mm, doc.gap_mm, copies),
                                 warning))
    return out


class PrinterService:
    """Backend de impresión: descubrimiento, conexión, render y envío."""

    def __init__(self, config_path: str | Path | None = None,
                 jobs_dir: str | Path | None = None) -> None:
        self._config = Config(config_path)
        self.jobs_dir = Path(jobs_dir or self._config.get("mock_dir")).expanduser()
        self._lock = threading.RLock()
        self._status = PrinterStatus(ConnState.DISCONNECTED, message=tr("Not connected"))
        self._callbacks: list[Callable[[PrinterStatus], None]] = []
        self._profile = self._resolve_profile(get_profile(self._config.get("profile")).name)
        self._detected: str | None = None
        self._cancel_gen = 0
        self._active_jobs = 0             # trabajos de impresión en curso o en cola
        self._printer_error: str | None = None  # último error reportado (atasco, etc.)
        self._stopped = False
        # Resincronización pendiente (falló tras un aborto): (clave de dispositivo, bytes)
        self._pending_resync: tuple[str, bytes] | None = None
        self._rate_bps: float | None = None   # velocidad medida del último envío
        self._notifications: collections.deque[bytes] = collections.deque(maxlen=50)

        # Estado propio del loop (solo se toca desde el hilo del backend)
        self._transport: Transport | None = None
        self._encoder: Encoder = self._profile.make_encoder()
        self._print_lock: asyncio.Lock | None = None
        self._status_event: asyncio.Event | None = None
        self._poll_task: asyncio.Task[None] | None = None

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="printer-backend",
                                        daemon=True)
        self._thread.start()
        self._loop.call_soon_threadsafe(
            lambda: self._loop.run_in_executor(None, REGISTRY.families))  # precarga fuentes

    # ================================================================ infraestructura
    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._print_lock = asyncio.Lock()
        self._status_event = asyncio.Event()
        self._loop.run_forever()

    def _submit(self, coro: Coroutine[Any, Any, T]) -> concurrent.futures.Future[T]:
        """Ejecuta coro en el loop. Tras shutdown() devuelve un Future ya fallido con
        PrinterError(tr("The service is stopped")) en vez de colgarse."""
        with self._lock:
            stopped = self._stopped or self._loop.is_closed()
        if not stopped:
            try:
                return asyncio.run_coroutine_threadsafe(coro, self._loop)
            except RuntimeError:  # loop cerrado entre medias
                pass
        coro.close()
        fut: concurrent.futures.Future[T] = concurrent.futures.Future()
        fut.set_exception(PrinterError(tr("The service is stopped")))
        return fut

    def shutdown(self, timeout: float = 5.0) -> None:
        """Desconecta y detiene el hilo del backend (idempotente). Después, todos los
        métodos que devuelven Future fallan de inmediato con PrinterError."""
        with self._lock:
            if self._stopped:
                return
        try:
            self._submit(self._disconnect()).result(timeout)
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            self._stopped = True
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout)

    # ================================================================ estado
    def status(self) -> PrinterStatus:
        with self._lock:
            return dataclasses.replace(self._status)

    def on_status(self, callback: Callable[[PrinterStatus], None]) -> None:
        with self._lock:
            self._callbacks.append(callback)

    def _set(self, **changes: Any) -> None:
        with self._lock:
            new = dataclasses.replace(self._status, **changes)
            if new == self._status:
                return
            self._status = new
            snap = dataclasses.replace(self._status)
            cbs = list(self._callbacks)
        for cb in cbs:
            try:
                cb(snap)
            except Exception:  # noqa: BLE001
                log.exception("Error in on_status callback")

    # ================================================================ perfiles (extra)
    def _resolve_profile(self, name: str) -> Profile:
        """Perfil con los ajustes guardados aplicados (solo perfiles editables)."""
        base = PROFILES[name]
        if not base.editable:
            return base
        saved = (self._config.get("profile_settings", {}) or {}).get(name, {}) or {}
        try:
            return apply_settings(base, validate_settings(saved))
        except ValueError as e:
            log.warning("Ignoring invalid saved settings for %s: %s", name, e)
            return base

    def list_profiles(self) -> list[Profile]:
        """Perfiles disponibles (extra fuera del Protocol); description traducida y
        ajustes guardados aplicados. Profile.verified=False -> mostrar "Experimental"."""
        return [dataclasses.replace(p, description=p.label)
                for p in (self._resolve_profile(n) for n in PROFILES)]

    def get_profile_settings(self, name: str) -> dict[str, Any]:
        """Ajustes de un perfil (claves en registry.SETTING_KEYS) + "editable"/"verified"."""
        if name not in PROFILES:
            raise ValueError(tr("Unknown profile: {name}", name=name))
        prof = self._resolve_profile(name)
        return {**prof.settings(), "editable": prof.editable, "verified": prof.verified}

    def set_profile_settings(self, name: str, values: dict[str, Any]) -> None:
        """Valida y guarda ajustes de un perfil editable (generic_tspl).

        ValueError (mensaje tr()) si el perfil no existe, no es editable o algún valor
        es inválido. Solo se cambian las claves dadas. Si es el perfil activo, se aplica ya.
        """
        if name not in PROFILES:
            raise ValueError(tr("Unknown profile: {name}", name=name))
        if not PROFILES[name].editable:
            raise ValueError(tr("Profile {name} is not editable", name=name))
        clean = validate_settings(dict(values))
        all_settings = dict(self._config.get("profile_settings", {}) or {})
        merged = {**(all_settings.get(name) or {}), **clean}
        all_settings[name] = merged
        self._config.set("profile_settings", all_settings)
        with self._lock:
            active = self._profile.name == name
        if active:
            self._set_profile(name, persist=False)

    def reset_profile_settings(self, name: str) -> None:
        """Borra los ajustes guardados de un perfil editable (vuelve a sus valores por
        defecto) y lo aplica si es el activo. ValueError (tr()) si no existe o no es editable."""
        if name not in PROFILES:
            raise ValueError(tr("Unknown profile: {name}", name=name))
        if not PROFILES[name].editable:
            raise ValueError(tr("Profile {name} is not editable", name=name))
        all_settings = dict(self._config.get("profile_settings", {}) or {})
        all_settings.pop(name, None)
        self._config.set("profile_settings", all_settings)
        with self._lock:
            active = self._profile.name == name
        if active:
            self._set_profile(name, persist=False)

    def detected_profile(self) -> str | None:
        """Perfil deducido del IEEE 1284 Device ID al conectar (None si no se pudo)."""
        with self._lock:
            return self._detected

    def get_profile(self) -> Profile:
        """Perfil activo (description traducida)."""
        with self._lock:
            prof = self._profile
        return dataclasses.replace(prof, description=prof.label)

    @staticmethod
    def device_key(device: DeviceInfo) -> str:
        """Clave del dispositivo para "device_profiles": "VVVV:PPPP" en USB directo
        (estable al reconectar), si no la dirección (UUID BLE, winspool:…, /dev/…)."""
        if device.address.startswith("usb:"):
            parts = device.address.split(":")
            if len(parts) >= 3:
                return f"{parts[1]}:{parts[2]}"
        return device.address

    def set_profile(self, name: str, remember: bool | None = None) -> None:
        """Cambia el perfil activo y lo guarda en la configuración ("profile").

        remember: guarda la elección para el dispositivo (config "device_profiles"),
        que entonces tiene prioridad sobre la autodetección al reconectar. None =
        recordar si hay un dispositivo conectado (o conectándose).
        """
        self._set_profile(name, persist=True, remember=remember)

    def _set_profile(self, name: str, persist: bool, remember: bool | None = False) -> None:
        if name not in PROFILES:
            raise ValueError(tr("Unknown profile: {name}", name=name))
        prof = self._resolve_profile(name)
        with self._lock:
            self._profile = prof
            device = self._status.device
        if persist:
            self._config.set("profile", name)
        if remember is None:
            remember = device is not None
        if remember and device is not None:
            mapping = dict(self._config.get("device_profiles", {}) or {})
            mapping[self.device_key(device)] = name
            self._config.set("device_profiles", mapping)

        def apply() -> None:
            self._encoder = prof.make_encoder()
            if self._transport:
                self._configure_transport(self._transport, prof)
        self._loop.call_soon_threadsafe(apply)

    @staticmethod
    def _configure_transport(t: Transport, prof: Profile) -> None:
        t.chunk_size = prof.chunk_size
        t.delay_s = prof.delay_s

    # ================================================================ render
    def render(self, doc: LabelDocument) -> Image.Image:
        return render_document(doc)

    def list_fonts(self) -> list[str]:
        return list_fonts()

    # ================================================================ descubrimiento
    def scan(self, transports: tuple[TransportKind, ...] = ("ble", "usb"),
             timeout_s: float = 6.0) -> concurrent.futures.Future[list[DeviceInfo]]:
        return self._submit(self._scan(tuple(transports), timeout_s))

    async def _scan(self, transports: tuple[str, ...], timeout_s: float) -> list[DeviceInfo]:
        tasks: dict[str, asyncio.Future[list[DeviceInfo]]] = {}
        if "ble" in transports:
            from app.backend.transports.ble import scan_ble
            tasks["ble"] = asyncio.ensure_future(scan_ble(timeout_s))
        if "usb" in transports:
            from app.backend.transports.usb import scan_usb_all
            tasks["usb"] = asyncio.ensure_future(asyncio.to_thread(
                scan_usb_all, list(self._config.get("win_printers", []) or []),
                bool(self._config.get("show_all_printers", False))))
        results: list[DeviceInfo] = []
        problems: list[str] = []
        for kind, task in tasks.items():
            try:
                results += await task
            except Exception as e:  # noqa: BLE001
                log.warning("Scan %s failed: %s", kind, e)
                problems.append(tr("Bluetooth unavailable ({error})", error=e) if kind == "ble"
                                else tr("USB unavailable ({error})", error=e))
        if "mock" in transports or self._config.get("show_mock", True):
            results.append(mock_device())
        if problems:
            self._set(message="; ".join(problems))
        return results

    # ================================================================ conexión
    def connect(self, device: DeviceInfo) -> concurrent.futures.Future[None]:
        return self._submit(self._connect(device))

    def _make_transport(self, device: DeviceInfo) -> Transport:
        if device.transport == "mock":
            return MockTransport(device, self.jobs_dir)
        if device.transport == "ble":
            from app.backend.transports.ble import BleTransport
            return BleTransport(device, flow=str(self._config.get("ble_flow", "ack")))
        if device.transport == "usb":
            from app.backend.transports.usb import make_usb_transport
            return make_usb_transport(device, int(self._config.get("serial_baudrate", 115200)))
        raise ValueError(tr("Unknown transport: {name}", name=device.transport))

    async def _connect(self, device: DeviceInfo) -> None:
        await self._disconnect(quiet=True)
        self._printer_error = None
        self._set(state=ConnState.CONNECTING, device=device, progress=None,
                  battery_pct=None, paper_out=False, cover_open=False, overheated=False,
                  message=tr("Connecting to {name}…", name=device.name))
        t = self._make_transport(device)
        self._configure_transport(t, self.get_profile())
        t.on_notify = self._on_notify
        t.on_disconnect = self._on_lost
        try:
            await asyncio.wait_for(t.open(), CONNECT_TIMEOUT_S)
        except Exception as e:
            msg = tr("timed out") if isinstance(e, TimeoutError) else str(e)
            self._set(state=ConnState.ERROR, message=tr("Could not connect: {error}", error=msg))
            try:
                await t.close()
            except Exception:  # noqa: BLE001
                pass
            raise PrinterError(tr("Could not connect: {error}", error=msg)) from e
        self._transport = t
        if self._pending_resync is not None:
            await self._flush_pending_resync(t)
        detected = None
        try:
            detected = detect_profile(await asyncio.to_thread(t.device_id))
        except Exception as e:  # noqa: BLE001
            log.debug("Device ID read failed: %s", e)
        with self._lock:
            self._detected = detected
        saved = (self._config.get("device_profiles", {}) or {}).get(self.device_key(device))
        target = None
        if saved in PROFILES:            # elección manual del usuario: manda
            target = saved
        elif detected and self._config.get("auto_profile", True):
            target = detected            # autodetección, solo en memoria
        if target and target != self.get_profile().name:
            log.info("Selecting profile %s (%s)", target, "saved" if target == saved else "detected")
            self._set_profile(target, persist=False)
            await asyncio.sleep(0)  # deja que apply() actualice el encoder
        if device.transport == "mock":
            msg = tr("Connected to {name} (jobs saved in {folder})", name=device.name,
                     folder=self.jobs_dir)
        else:
            msg = tr("Connected to {name}", name=device.name)
        if t.kind == "ble" and getattr(t, "flow", "ack") != "ack":
            msg += " — " + tr("experimental Bluetooth mode: {mode}", mode=getattr(t, "flow"))
        active = self.get_profile()
        if not active.verified:
            msg += " — " + tr("experimental profile: {profile}", profile=active.label)
        self._set(state=ConnState.CONNECTED, message=msg)
        await self._query_status(wait=False)
        interval = float(self._config.get("status_poll_s", 30) or 0)
        if (interval > 0 and self._encoder.status_request() is not None
                and t.supports_status):
            self._poll_task = asyncio.ensure_future(self._poll_status(interval))

    def disconnect(self) -> concurrent.futures.Future[None]:
        return self._submit(self._disconnect())

    async def _disconnect(self, quiet: bool = False) -> None:
        if self._poll_task:
            self._poll_task.cancel()
            self._poll_task = None
        t, self._transport = self._transport, None
        if t is not None:
            t.on_disconnect = None
            try:
                await t.close()
            except Exception as e:  # noqa: BLE001
                log.warning("Error while closing: %s", e)
        if not quiet:
            self._set(state=ConnState.DISCONNECTED, device=None, progress=None,
                      battery_pct=None, message=tr("Disconnected"))

    def _on_lost(self) -> None:
        """La conexión se cayó sin que la cerráramos (en el loop)."""
        if self._transport is None:
            return
        t, self._transport = self._transport, None
        if self._poll_task:
            self._poll_task.cancel()
            self._poll_task = None
        asyncio.ensure_future(t.close())
        self._set(state=ConnState.DISCONNECTED, progress=None,
                  message=tr("Lost connection to the printer"))

    # ================================================================ notificaciones
    def notifications(self) -> list[bytes]:
        """Últimas notificaciones recibidas (diagnóstico)."""
        with self._lock:
            return list(self._notifications)

    def _on_notify(self, data: bytes) -> None:
        with self._lock:
            self._notifications.append(data)
        log.debug("Notification: %s", data.hex(" "))
        upd = self._encoder.parse_status(data)
        if upd is None:
            return
        self._apply_update(upd)
        if self._status_event:
            self._status_event.set()

    def _apply_update(self, upd: StatusUpdate) -> None:
        if upd.flow and self._transport:
            (self._transport.pause if upd.flow == "pause" else self._transport.resume)()
        changes: dict[str, Any] = {}
        for f in ("battery_pct", "paper_out", "cover_open", "overheated"):
            v = getattr(upd, f)
            if v is not None:
                changes[f] = v
        if not changes and not upd.error:
            return
        prev_error = self._printer_error
        if changes or upd.error:  # respuesta de estado completa: el error vigente es este
            self._printer_error = upd.error
        cur = self.status()
        merged = dataclasses.replace(cur, **changes)
        problems = []
        if merged.cover_open:
            problems.append(tr("Cover open"))
        if merged.paper_out:
            problems.append(tr("Out of paper"))
        if merged.overheated:
            problems.append(tr("Print head overheated"))
        if upd.error:
            problems.append(upd.error[0].upper() + upd.error[1:])
        if problems:
            changes["message"] = " · ".join(problems)
        elif any((cur.cover_open, cur.paper_out, cur.overheated, prev_error)):
            changes["message"] = tr("Printer ready")
        self._set(**changes)

    async def _query_status(self, wait: bool = True) -> bool:
        """Envía la consulta de estado del protocolo; si wait, espera la respuesta."""
        req = self._encoder.status_request()
        t = self._transport
        if req is None or t is None or self._status_event is None or not t.supports_status:
            return False
        self._status_event.clear()
        try:
            await t.write(req)
        except Exception as e:  # noqa: BLE001
            log.debug("Status query failed: %s", e)
            return False
        if not wait:
            return False
        try:
            await asyncio.wait_for(self._status_event.wait(), STATUS_WAIT_S)
            return True
        except TimeoutError:
            return False

    async def _poll_status(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            assert self._print_lock is not None
            if self._transport is None:
                return
            if not self._print_lock.locked():
                await self._query_status(wait=False)

    @staticmethod
    def resync_timeout(nbytes: int, rate_bps: float | None) -> float:
        """Tiempo límite para enviar un tramo de `nbytes` de resincronización:
        max(15 s, nbytes / velocidad * 2 + 5 s), con la velocidad medida durante el
        trabajo o, si no hay medida, 500 B/s."""
        rate = rate_bps if rate_bps and rate_bps > 0 else RESYNC_FALLBACK_RATE_BPS
        return max(RESYNC_MIN_TIMEOUT_S, nbytes / rate * 2 + 5.0)

    async def _send_resync(self, t: Transport, data: bytes) -> bool:
        """Envía bytes de resincronización por tramos; cada tramo tiene su propio límite
        (resync_timeout según la velocidad medida, actualizada con la del propio envío),
        así un enlace lento pero vivo termina y solo se aborta si se atasca. Si falla,
        guarda lo pendiente en self._pending_resync (se reintenta antes del siguiente
        trabajo o al reconectar)."""
        done = [0]

        def count(n: int) -> None:
            done[0] += n

        key = self.device_key(t.device)
        piece = max(256, t.effective_chunk_size() * 8)
        start = time.monotonic()
        try:
            t.resume()
            while done[0] < len(data):
                part = data[done[0]:done[0] + piece]
                await asyncio.wait_for(t.write(part, count),
                                       self.resync_timeout(len(part), self._rate_bps))
                elapsed = time.monotonic() - start
                if elapsed > 0:
                    self._rate_bps = done[0] / elapsed
            log.info("Resync sent (%d bytes)", len(data))
            self._pending_resync = None
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("Resync failed after %d of %d bytes: %s", done[0], len(data), e)
            self._pending_resync = (key, data[done[0]:])
            return False

    async def _resync(self, t: Transport, enc: Encoder, packet: bytes, sent: int) -> bool:
        """Tras abortar a mitad de un paquete, envía encoder.resync_bytes(): completa el
        bloque de imagen con blanco y vacía el búfer sin imprimir, para que la impresora
        no se "coma" el siguiente trabajo (BLE, USB y serie). False si no se pudo
        completar (queda pendiente: ver _flush_pending_resync)."""
        data = enc.resync_bytes(packet, sent)
        if not data:
            return True
        if not t.is_open:
            self._pending_resync = (self.device_key(t.device), data)
            return False
        return await self._send_resync(t, data)

    async def _flush_pending_resync(self, t: Transport) -> bool:
        """Reintenta una resincronización pendiente para este dispositivo (True si no
        queda nada pendiente). Si es de otro dispositivo, se descarta."""
        pending = self._pending_resync
        if pending is None:
            return True
        key, data = pending
        if key != self.device_key(t.device):
            self._pending_resync = None
            return True
        log.info("Retrying pending resync (%d bytes)", len(data))
        return await self._send_resync(t, data)

    def needs_resync(self) -> bool:
        """True si una resincronización falló y sigue pendiente (extra, diagnóstico)."""
        return self._pending_resync is not None

    def calibrate(self, force: bool = False) -> concurrent.futures.Future[None]:
        """EXPERIMENTAL: envía GAPDETECT (TSPL) para que la impresora mida el gap.

        Solo con perfiles TSPL. Con el perfil verificado pt260_tspl se rechaza
        (PrinterError) salvo force=True: no está probado en la PT-260.
        """
        async def go() -> None:
            assert self._print_lock is not None
            t = self._transport
            if t is None:
                raise PrinterError(tr("No printer connected"))
            prof = self.get_profile()
            if prof.encoder != "tspl":
                raise PrinterError(tr("Calibration is only available for TSPL printers"))
            if prof.name == "pt260_tspl" and not force:
                raise PrinterError(tr("Calibration is not enabled for the PT-260; "
                                      "use force to send it anyway"))
            from app.backend.protocols.tspl import TSPLEncoder
            async with self._print_lock:
                await t.write(TSPLEncoder.calibrate_command())
            self._set(message=tr("Calibration command sent (experimental)"))
        return self._submit(go())

    def send_raw(self, data: bytes) -> concurrent.futures.Future[None]:
        """Envía bytes sin procesar a la impresora conectada (diagnóstico)."""
        async def go() -> None:
            if self._transport is None:
                raise PrinterError(tr("No printer connected"))
            await self._transport.write(data)
        return self._submit(go())

    # ================================================================ impresión
    def print_label(self, doc: LabelDocument,
                    options: PrintOptions) -> concurrent.futures.Future[None]:
        return self.print_batch([doc], options)

    def print_batch(self, docs: list[LabelDocument],
                    options: PrintOptions) -> concurrent.futures.Future[None]:
        with self._lock:
            gen = self._cancel_gen
            self._active_jobs += 1
        fut = self._submit(self._print(list(docs), options, gen))
        fut.add_done_callback(self._job_done)
        return fut

    def _job_done(self, _fut: concurrent.futures.Future[None]) -> None:
        with self._lock:
            self._active_jobs = max(0, self._active_jobs - 1)

    def cancel(self) -> None:
        """Cancela el trabajo en curso y los encolados. Sin trabajos activos es no-op."""
        with self._lock:
            if self._active_jobs == 0:
                return
            self._cancel_gen += 1
        self._set(message=tr("Cancelling…"))

    def _cancelled(self, gen: int) -> bool:
        with self._lock:
            return gen != self._cancel_gen

    async def _print(self, docs: list[LabelDocument], options: PrintOptions, gen: int) -> None:
        assert self._print_lock is not None
        if not docs:
            return
        async with self._print_lock:
            if self._cancelled(gen):
                self._set(message=tr("Printing cancelled"))
                return
            t = self._transport
            if t is None:
                raise PrinterError(tr("No printer connected"))
            prof, enc = self.get_profile(), self._encoder
            copies = max(1, int(options.copies))
            if not await self._flush_pending_resync(t):
                msg = tr(RESYNC_FAILED_MSG)
                self._set(message=msg)
                raise PrinterError(msg)
            self._set(state=ConnState.PRINTING, progress=0.0, message=tr("Preparing labels…"))
            try:
                prepared = await asyncio.to_thread(prepare_labels, docs, copies, prof)
                warning = next((p.warning for p in prepared if p.warning), None)
                if warning:
                    self._set(message=warning)
                if await self._query_status():
                    st = self.status()
                    if st.cover_open or st.paper_out or self._printer_error:
                        raise PrinterError(tr("Cannot print: {reason}", reason=st.message))

                header, footer = enc.job_header(options), enc.job_footer(options)
                per_doc: list[list[bytes]] = []
                for i, p in enumerate(prepared):
                    pk = enc.encode_label(p.job, options) if enc.handles_copies else [
                        b for _ in range(copies) for b in enc.encode_label(p.job, options)]
                    if i == 0:
                        pk = header + pk
                    if i == len(prepared) - 1:
                        pk = pk + footer
                    per_doc.append(pk)
                total = sum(len(b) for pk in per_doc for b in pk) or 1
                sent = 0
                send_start = time.monotonic()
                resync_ok = True
                last_emit = 0.0
                current = [1]
                packet_sent = [0]

                def progress(n: int) -> None:
                    nonlocal sent, last_emit
                    sent += n               # el trozo ya se escribió
                    packet_sent[0] += n
                    if self._cancelled(gen):
                        raise PrintCancelled()
                    now = time.monotonic()
                    if now - last_emit > 0.1 or sent >= total:
                        last_emit = now
                        self._set(progress=min(1.0, sent / total),
                                  message=tr("Printing label {current} of {total}…",
                                             current=current[0], total=len(per_doc)))

                try:
                    for i, (p, pk) in enumerate(zip(prepared, per_doc), start=1):
                        current[0] = i
                        await t.begin_job(p.doc.name)
                        packet = b""
                        try:
                            for packet in pk:
                                packet_sent[0] = 0
                                await t.write(packet, progress)
                        except Exception:
                            elapsed = time.monotonic() - send_start
                            if sent > 0 and elapsed > 0:
                                self._rate_bps = sent / elapsed
                            resync_ok = await self._resync(t, enc, packet, packet_sent[0])
                            raise
                        finally:
                            await t.end_job(p.preview)
                except PrintCancelled:
                    self._set(state=ConnState.CONNECTED, progress=None,
                              message=tr("Printing cancelled") if resync_ok
                              else tr(RESYNC_FAILED_MSG))
                    return
                except Exception as e:
                    if not resync_ok:
                        raise PrinterError(f"{e} · {tr(RESYNC_FAILED_MSG)}") from e
                    raise
                elapsed = time.monotonic() - send_start
                if elapsed > 0:
                    self._rate_bps = sent / elapsed
                self._set(state=ConnState.CONNECTED, progress=None,
                          message=(tr("Print job sent") if len(docs) == 1 and copies == 1
                                   else tr("Print job sent ({labels} label(s) × {copies})",
                                           labels=len(docs), copies=copies))
                          + (f" · {warning}" if warning else ""))
                await self._query_status(wait=False)
            except Exception as e:
                alive = self._transport is not None and self._transport.is_open
                msg = str(e) if isinstance(e, (PrinterError, TransportError)) else \
                    tr("Printing error: {error}", error=e)
                self._set(state=ConnState.CONNECTED if alive else ConnState.ERROR,
                          progress=None, message=msg)
                if isinstance(e, PrinterError):
                    raise
                raise PrinterError(msg) from e
