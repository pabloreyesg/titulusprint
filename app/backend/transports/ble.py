"""Transporte Bluetooth LE (bleak) con autodetección de características."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, Callable, Iterable, Literal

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


FlowMode = Literal["ack", "credit", "none"]
FLOW_MODES: tuple[str, ...] = ("ack", "credit", "none")
CREDIT_CHAR = norm_uuid("ff03")
CREDIT_TIMEOUT_S = 2.0


def parse_credit(data: bytes) -> int | None:
    """Notificación de crédito en ff03: 01 NN -> NN paquetes permitidos (si no, None)."""
    if len(data) == 2 and data[0] == 0x01 and data[1] > 0:
        return data[1]
    return None


class BleTransport(Transport):
    """Conexión BLE: escribe en la característica detectada, escucha notificaciones.

    Modos de flujo (`flow`, config "ble_flow"):
    - "ack" (por defecto, VERIFICADO en la PT-260 por ff02): write-with-response si la
      característica lo admite; cada trozo espera la confirmación GATT, así la
      impresora no pierde paquetes. Trozo = min(MTU-3, 180).
    - "credit" (experimental): write-without-response respetando créditos que la
      impresora notifica por ff03 como 01 NN (NN paquetes permitidos). Se parte de
      `credit_initial` créditos (4, lo observado); si no llega crédito en 2 s se
      pasa a "ack" para el resto de la conexión.
    - "none" (experimental): write-without-response sin control (comportamiento
      antiguo; la PT-260 pierde paquetes así).
    Atributos configurables antes de open(): write_uuid / notify_uuid (forzar
    características), with_response (fuerza respuesta True/False, ignora `flow`).
    `on_notify_char(uuid, data)`: gancho de diagnóstico con la característica origen.
    """

    kind = "ble"
    default_chunk_size = MAX_CHUNK

    def __init__(self, device: DeviceInfo, write_uuid: str | None = None,
                 notify_uuid: str | None = None, with_response: bool | None = None,
                 flow: str = "ack", credit_initial: int = 4) -> None:
        super().__init__(device)
        self.write_uuid = write_uuid
        self.notify_uuid = notify_uuid
        self.with_response = with_response
        self.flow: str = flow if flow in FLOW_MODES else "ack"
        self.credit_initial = credit_initial
        self.on_notify_char: Callable[[str, bytes], None] | None = None
        self._client: Any = None
        self._write_char: Any = None
        self._notify_chars: list[Any] = []
        self._auto_chunk = MAX_CHUNK
        self._response = False
        self._credits = 0
        self._credit_event: asyncio.Event | None = None
        self._credit_char: Any = None

    @property
    def is_open(self) -> bool:
        return bool(self._client and self._client.is_connected)

    @property
    def effective_flow(self) -> str:
        """Modo en uso ("credit" puede haber caído a "ack")."""
        return self.flow

    async def open(self) -> None:
        from bleak import BleakClient

        await super().open()
        self._credit_event = asyncio.Event()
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
        self._write_char = w
        props = set(w.properties)
        can_ack = "write" in props
        can_wwr = "write-without-response" in props
        if self.with_response is not None:
            self._response = self.with_response
        elif self.flow == "ack":
            self._response = can_ack or not can_wwr
        else:
            self._response = not can_wwr
        # Característica de créditos (ff03) en el mismo servicio que la de escritura.
        svc = None
        with contextlib.suppress(Exception):
            svc = self._client.services.get_service(int(w.service_handle))
        if svc is not None:
            for c in svc.characteristics:
                if norm_uuid(str(c.uuid)) == CREDIT_CHAR and set(c.properties) & NOTIFY_PROPS:
                    self._credit_char = c
        if self.flow == "credit" and (self._credit_char is None or self._response):
            log.warning("BLE credit flow unavailable on this device; using ack")
            self.flow = "ack"
            self._response = can_ack or not can_wwr
        self._credits = self.credit_initial if self.flow == "credit" else 0
        self._auto_chunk = self._compute_chunk(w)
        log.info("BLE: write=%s notify=%s credit=%s flow=%s response=%s chunk=%d", w.uuid,
                 n.uuid if n else None, self._credit_char.uuid if self._credit_char else None,
                 self.flow, self._response, self._auto_chunk)
        to_subscribe = [c for c in (n, self._credit_char) if c is not None]
        for c in {str(c.uuid): c for c in to_subscribe}.values():
            uuid = str(c.uuid)
            try:
                await self._client.start_notify(
                    c, lambda _c, data, uuid=uuid: self._on_ble_notify(uuid, bytes(data)))
                self._notify_chars.append(c)
            except Exception as e:  # noqa: BLE001
                log.warning("Could not subscribe to notifications on %s: %s", uuid, e)

    def _on_ble_notify(self, uuid: str, data: bytes) -> None:
        if self.on_notify_char:
            try:
                self.on_notify_char(uuid, data)
            except Exception:  # noqa: BLE001
                log.exception("Error in on_notify_char")
        if norm_uuid(uuid) == CREDIT_CHAR:
            credit = parse_credit(data)
            if credit is not None:
                self._credits += credit
                if self._credit_event:
                    self._credit_event.set()
                return  # los créditos no son estado de la impresora
        self._deliver(data)

    def _compute_chunk(self, char: Any) -> int:
        """min(MTU-3, 180); en write-without-response, el máximo que permite el SO."""
        try:
            size = int(self._client.mtu_size) - 3
            if not self._response:
                size = min(size, int(char.max_write_without_response_size))
            if size < 20:
                raise ValueError(size)
            return min(size, MAX_CHUNK)
        except Exception:  # noqa: BLE001
            return MAX_CHUNK

    def effective_chunk_size(self) -> int:
        return max(1, self.chunk_size or self._auto_chunk)

    async def _wait_credit(self) -> bool:
        """Espera un crédito (True) o vence el timeout (False)."""
        assert self._credit_event is not None
        while self._credits <= 0:
            self._credit_event.clear()
            try:
                await asyncio.wait_for(self._credit_event.wait(), CREDIT_TIMEOUT_S)
            except TimeoutError:
                return False
        return True

    async def _write_chunk(self, chunk: bytes) -> None:
        response = self._response
        if self.flow == "credit":
            if await self._wait_credit():
                self._credits -= 1
            else:
                log.warning("BLE: no credit from the printer in %.0f s; switching to ack",
                            CREDIT_TIMEOUT_S)
                self.flow = "ack"
                props = set(self._write_char.properties)
                self._response = response = "write" in props
        try:
            await self._client.write_gatt_char(self._write_char, chunk, response=response)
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
        for c in self._notify_chars:
            with contextlib.suppress(Exception):
                if client.is_connected:
                    await client.stop_notify(c)
        self._notify_chars = []
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client.disconnect(), 10)
        self.on_disconnect = cb

    @property
    def characteristics(self) -> tuple[str | None, str | None]:
        """UUIDs (escritura, primera notificación) en uso, para diagnóstico."""
        return (self._write_char.uuid if self._write_char else None,
                self._notify_chars[0].uuid if self._notify_chars else None)
