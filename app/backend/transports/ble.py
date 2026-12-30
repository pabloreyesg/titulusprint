"""Transporte Bluetooth LE (bleak) con autodetección de características."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, Iterable

from app.i18n import tr
from app.backend.api import DeviceInfo
from app.backend.transports.base import Transport, TransportError

log = logging.getLogger(__name__)

BASE_UUID_SUFFIX = "-0000-1000-8000-00805f9b34fb"
MAX_CHUNK = 180


def norm_uuid(u: str) -> str:
    """Normaliza a UUID de 128 bits en minúsculas ('ff02' -> '0000ff02-0000-...')."""
    u = u.lower()
    if len(u) == 4:
        return f"0000{u}{BASE_UUID_SUFFIX}"
    if len(u) == 8:
        return f"{u}{BASE_UUID_SUFFIX}"
    return u


# Servicios/características típicas de impresoras térmicas chinas (orden = prioridad).
KNOWN_SERVICES = [norm_uuid(u) for u in (
    "ff00", "ae30", "49535343-fe7d-4ae5-8fa9-9fafd205e455",
    "e7810a71-73ae-499d-8c15-faa9aef0c3f2", "18f0", "fff0",
)]
KNOWN_WRITE_CHARS = [norm_uuid(u) for u in (
    "ff02", "ae01", "49535343-8841-43f4-a8d4-ecbe34729bb3",
    "bef8d6c9-9c21-4c9e-b632-bd58c1009f9f", "2af1", "fff2",
)]
KNOWN_NOTIFY_CHARS = [norm_uuid(u) for u in (
    "ff01", "ff03", "ae02", "49535343-1e4d-4bd9-ba61-23c647249616", "2af0", "fff1",
)]
# Servicios estándar que nunca son el canal de datos.
IGNORED_SERVICES = {norm_uuid(u) for u in ("1800", "1801", "180a", "180f")}

WRITE_PROPS = {"write", "write-without-response"}
NOTIFY_PROPS = {"notify", "indicate"}


def select_characteristics(services: Iterable[Any]) -> tuple[Any | None, Any | None]:
    """Elige (característica_escritura, característica_notificación).

    `services` son objetos con .uuid y .characteristics (cada una con .uuid,
    .properties y .service_uuid opcional). Función pura para poder testearla.
    """
    pairs: list[tuple[str, Any]] = []
    for s in services:
        su = norm_uuid(str(s.uuid))
        if su in IGNORED_SERVICES:
            continue
        for c in s.characteristics:
            pairs.append((su, c))

    def props(c: Any) -> set[str]:
        return set(getattr(c, "properties", []) or [])

    def pick(known: list[str], wanted: set[str], prefer_service: str | None) -> tuple[str, Any] | None:
        cands = [(su, c) for su, c in pairs if props(c) & wanted]
        if not cands:
            return None
        for k in known:  # 1) UUID conocido
            for su, c in cands:
                if norm_uuid(str(c.uuid)) == k:
                    return su, c
        if prefer_service:  # 2) mismo servicio que la de escritura
            for su, c in cands:
                if su == prefer_service:
                    return su, c
        for ks in KNOWN_SERVICES:  # 3) servicio conocido
            for su, c in cands:
                if su == ks:
                    return su, c
        return cands[0]  # 4) la primera que sirva

    w = pick(KNOWN_WRITE_CHARS, WRITE_PROPS, None)
    n = pick(KNOWN_NOTIFY_CHARS, NOTIFY_PROPS, w[0] if w else None)
    return (w[1] if w else None), (n[1] if n else None)


_DEVICE_CACHE: dict[str, Any] = {}


async def scan_ble(timeout_s: float = 6.0, name_filter: str | None = None) -> list[DeviceInfo]:
    """Escanea BLE. Devuelve todos los dispositivos con nombre (filtrados si se indica)."""
    from bleak import BleakScanner

    found = await BleakScanner.discover(timeout=timeout_s, return_adv=True)
    out: list[DeviceInfo] = []
    for addr, (dev, adv) in found.items():
        name = dev.name or adv.local_name or ""
        if not name:
            continue
        if name_filter and name_filter.lower() not in name.lower():
            continue
        _DEVICE_CACHE[addr] = dev
        out.append(DeviceInfo("ble", addr, name, adv.rssi))
    out.sort(key=lambda d: -(d.rssi if d.rssi is not None else -999))
    return out


class BleTransport(Transport):
    """Conexión BLE: escribe en la característica detectada, escucha notificaciones.

    Atributos configurables antes de open(): write_uuid / notify_uuid (forzar
    características), with_response (None = automático).
    """

    kind = "ble"
    default_chunk_size = MAX_CHUNK

    def __init__(self, device: DeviceInfo, write_uuid: str | None = None,
                 notify_uuid: str | None = None, with_response: bool | None = None) -> None:
        super().__init__(device)
        self.write_uuid = write_uuid
        self.notify_uuid = notify_uuid
        self.with_response = with_response
        self._client: Any = None
        self._write_char: Any = None
        self._notify_char: Any = None
        self._auto_chunk = MAX_CHUNK
        self._response = False

    @property
    def is_open(self) -> bool:
        return bool(self._client and self._client.is_connected)

    async def open(self) -> None:
        from bleak import BleakClient

        await super().open()
        target = _DEVICE_CACHE.get(self.device.address, self.device.address)
        self._client = BleakClient(target, disconnected_callback=self._on_ble_disconnect,
                                   timeout=15.0)
        try:
            await self._client.connect()
        except Exception as e:  # noqa: BLE001
            raise TransportError(tr("Could not connect via Bluetooth: {error}", error=e)) from e

        services = list(self._client.services)
        w, n = select_characteristics(services)
        if self.write_uuid:
            w = self._client.services.get_characteristic(self.write_uuid)
        if self.notify_uuid:
            n = self._client.services.get_characteristic(self.notify_uuid)
        if w is None:
            await self.close()
            raise TransportError(tr("The device has no writable characteristic"))
        self._write_char, self._notify_char = w, n
        props = set(w.properties)
        self._response = (self.with_response if self.with_response is not None
                          else "write-without-response" not in props)
        self._auto_chunk = self._compute_chunk(w)
        log.info("BLE: write=%s notify=%s response=%s chunk=%d", w.uuid,
                 n.uuid if n else None, self._response, self._auto_chunk)
        if n is not None:
            try:
                await self._client.start_notify(n, lambda _c, data: self._deliver(bytes(data)))
            except Exception as e:  # noqa: BLE001
                log.warning("Could not subscribe to notifications: %s", e)
                self._notify_char = None

    def _compute_chunk(self, char: Any) -> int:
        try:
            if not self._response:
                size = int(char.max_write_without_response_size)
            else:
                size = int(self._client.mtu_size) - 3
            if size < 20:
                raise ValueError(size)
            return min(size, MAX_CHUNK)
        except Exception:  # noqa: BLE001
            return MAX_CHUNK

    def effective_chunk_size(self) -> int:
        return max(1, self.chunk_size or self._auto_chunk)

    async def _write_chunk(self, chunk: bytes) -> None:
        try:
            await self._client.write_gatt_char(self._write_char, chunk, response=self._response)
        except Exception as e:  # noqa: BLE001
            raise TransportError(tr("Error sending via Bluetooth: {error}", error=e)) from e

    def _on_ble_disconnect(self, _client: Any) -> None:
        if self.on_disconnect:
            if self._loop and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(self.on_disconnect)

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is None:
            return
        cb, self.on_disconnect = self.on_disconnect, None  # cierre voluntario: no avisar
        with contextlib.suppress(Exception):
            if self._notify_char is not None and client.is_connected:
                await client.stop_notify(self._notify_char)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client.disconnect(), 10)
        self.on_disconnect = cb

    @property
    def characteristics(self) -> tuple[str | None, str | None]:
        """UUIDs (escritura, notificación) en uso, para diagnóstico."""
        return (self._write_char.uuid if self._write_char else None,
                self._notify_char.uuid if self._notify_char else None)
