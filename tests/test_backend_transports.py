"""Tests de transportes sin hardware (no hay escaneos BLE/USB reales)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from app.backend.transports.ble import norm_uuid, select_characteristics
from app.backend.transports.mock import MockTransport
from app.backend.transports.usb import parse_device_id


@dataclass
class FakeChar:
    uuid: str
    properties: list[str]


@dataclass
class FakeService:
    uuid: str
    characteristics: list[FakeChar] = field(default_factory=list)


def test_norm_uuid() -> None:
    assert norm_uuid("FF02") == "0000ff02-0000-1000-8000-00805f9b34fb"


def test_select_known_chars() -> None:
    services = [
        FakeService("1800", [FakeChar("2a00", ["read", "write"])]),
        FakeService("0000ff00-0000-1000-8000-00805f9b34fb", [
            FakeChar("0000ff01-0000-1000-8000-00805f9b34fb", ["notify"]),
            FakeChar("0000ff02-0000-1000-8000-00805f9b34fb", ["write-without-response"]),
            FakeChar("0000ff03-0000-1000-8000-00805f9b34fb", ["notify"]),
        ]),
    ]
    w, n = select_characteristics(services)
    assert w.uuid.endswith("ff02-0000-1000-8000-00805f9b34fb")
    assert n.uuid.startswith("0000ff01")


def test_select_fallback_first_writable() -> None:
    services = [
        FakeService("1800", [FakeChar("2a00", ["write"])]),  # ignorado (GAP)
        FakeService("12345678-1234-1234-1234-123456789abc", [
            FakeChar("aaaa0001-0000-0000-0000-000000000000", ["read"]),
            FakeChar("aaaa0002-0000-0000-0000-000000000000", ["write"]),
            FakeChar("aaaa0003-0000-0000-0000-000000000000", ["indicate"]),
        ]),
    ]
    w, n = select_characteristics(services)
    assert w.uuid == "aaaa0002-0000-0000-0000-000000000000"
    assert n.uuid == "aaaa0003-0000-0000-0000-000000000000"
    assert select_characteristics([]) == (None, None)


def test_parse_device_id() -> None:
    s = b"MANUFACTURER:;COMMAND SET:TSC/ESC/POS;MODEL:PT260;COMMENT:gz-printer;"
    raw = (len(s) + 2).to_bytes(2, "big") + s
    info = parse_device_id(raw)
    assert info["MODEL"] == "PT260" and info["COMMAND SET"] == "TSC/ESC/POS"


def test_mock_chunking_flow_and_files(tmp_path: Path) -> None:
    async def go() -> None:
        t = MockTransport(jobs_dir=tmp_path)
        t.chunk_size = 3
        await t.open()
        progress: list[int] = []
        t.pause()
        asyncio.get_running_loop().call_later(0.05, t.resume)
        await t.begin_job("prueba/1")
        await t.write(b"0123456789", progress.append)
        await t.end_job(Image.new("1", (8, 8), 1))
        assert progress == [3, 3, 3, 1]
        png, binf = t.saved[0]
        assert binf.read_bytes() == b"0123456789" and png.exists()
        await t.write(b"\x1b!?")                    # consulta de estado TSPL
        assert await t.read(1.0) == b"\x00"
        await t.close()
    asyncio.run(go())
