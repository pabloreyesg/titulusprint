"""Transporte simulado: guarda cada trabajo como PNG + .bin (sin impresora real)."""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

from PIL import Image

from app.i18n import tr
from app.backend.api import DeviceInfo
from app.backend.config import DEFAULT_JOBS_DIR
from app.backend.protocols.tspl import STATUS_QUERY as TSPL_STATUS_QUERY
from app.backend.transports.base import Transport, TransportError

MOCK_ADDRESS = "mock:simulada"
SIMULATED_NAME = "Simulated printer"


def mock_device() -> DeviceInfo:
    """Dispositivo simulado con el nombre traducido al idioma activo."""
    return DeviceInfo("mock", MOCK_ADDRESS, tr(SIMULATED_NAME))


MOCK_DEVICE = mock_device()  # nombre en el idioma activo al importar


def _safe(name: str) -> str:
    s = re.sub(r"[^\w\-]+", "_", name, flags=re.UNICODE).strip("_")
    return s[:40] or "label"


class MockTransport(Transport):
    """Acumula los bytes de cada trabajo y los vuelca a `jobs_dir`.

    Responde a la consulta de estado TSPL (ESC ! ?) con 0x00 = lista.
    `saved` lista los pares (png, bin) escritos.
    """

    kind = "mock"
    default_chunk_size = 4096

    def __init__(self, device: DeviceInfo | None = None, jobs_dir: str | Path | None = None,
                 write_delay_s: float = 0.0) -> None:
        super().__init__(device or MOCK_DEVICE)
        self.jobs_dir = Path(jobs_dir or DEFAULT_JOBS_DIR).expanduser()
        self.write_delay_s = write_delay_s
        self.status_reply: bytes = b"\x00"   # respuesta simulada a ESC ! ? (0x00 = lista)
        self._open = False
        self._buf = bytearray()
        self._job_name: str | None = None
        self.saved: list[tuple[Path, Path]] = []
        self.loose_bytes = bytearray()   # bytes enviados fuera de un trabajo

    @property
    def is_open(self) -> bool:
        return self._open

    async def open(self) -> None:
        await super().open()
        try:
            self.jobs_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise TransportError(tr("Cannot create folder {folder}: {error}", folder=self.jobs_dir, error=e)) from e
        self._open = True

    async def close(self) -> None:
        self._open = False

    async def _write_chunk(self, chunk: bytes) -> None:
        if self.write_delay_s:
            await asyncio.sleep(self.write_delay_s)
        if chunk == TSPL_STATUS_QUERY:
            asyncio.get_running_loop().call_soon(self._deliver, self.status_reply)
            return
        (self._buf if self._job_name is not None else self.loose_bytes).extend(chunk)

    async def begin_job(self, name: str) -> None:
        self._job_name = name
        self._buf = bytearray()

    async def end_job(self, preview: Image.Image | None = None) -> None:
        if self._job_name is None:
            return
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        base = self.jobs_dir / f"{stamp}_{_safe(self._job_name)}"
        n = 1
        while base.with_suffix(".bin").exists():
            n += 1
            base = self.jobs_dir / f"{stamp}_{_safe(self._job_name)}_{n}"
        png, binf = base.with_suffix(".png"), base.with_suffix(".bin")
        data = bytes(self._buf)
        await asyncio.to_thread(binf.write_bytes, data)
        if preview is not None:
            await asyncio.to_thread(preview.save, png)
        self.saved.append((png, binf))
        self._job_name = None
        self._buf = bytearray()
