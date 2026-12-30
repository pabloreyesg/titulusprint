"""Print ONE test label over Bluetooth LE and log every notification.

Meant to diagnose BLE flow control on the PT-260 and other printers.

Usage:
    .venv/bin/python tools/ble_test.py --scan                     # list BLE devices
    .venv/bin/python tools/ble_test.py --address <ID> --flow ack  # verified on PT-260
    .venv/bin/python tools/ble_test.py --address <ID> --flow credit --profile generic_tspl
    .venv/bin/python tools/ble_test.py --address <ID> --dry-run   # status query only

Flow modes:
    ack     write-with-response, one GATT confirmation per chunk (verified on PT-260)
    credit  write-without-response honouring "01 NN" credits notified on ff03
            (experimental; falls back to ack if no credit arrives within 2 s)
    none    write-without-response with no flow control (the PT-260 drops packets)

Before and after the job it sends the TSPL status query ESC ! ? (or the profile's
own query). A log with timestamps is written to tools/ble_test_<time>.log.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.backend.api import DeviceInfo, PrintOptions  # noqa: E402
from app.backend.protocols.registry import PROFILES, get_profile  # noqa: E402
from app.backend.service import prepare_labels  # noqa: E402
from app.backend.transports.ble import FLOW_MODES, BleTransport, scan_ble  # noqa: E402
from app.model.label import LabelDocument, QRElement, ShapeElement, TextElement  # noqa: E402

T0 = time.monotonic()
LOG: list[str] = []


def log(msg: str) -> None:
    line = f"[{time.monotonic() - T0:7.3f}s] {msg}"
    print(line)
    LOG.append(line)


def hexdump(data: bytes) -> str:
    txt = "".join(chr(b) if 32 <= b < 127 else "." for b in data)
    return f"{data.hex(' ')}  |{txt}|"


def test_document(profile_name: str, flow: str, width: float, height: float) -> LabelDocument:
    """Frame + text + QR, sized to the label."""
    return LabelDocument(name="ble-test", width_mm=width, height_mm=height, elements=[
        ShapeElement(x_mm=0.5, y_mm=0.5, width_mm=width - 1, height_mm=height - 1, stroke_mm=0.4),
        TextElement(text=f"BLE TEST · {flow}", x_mm=2, y_mm=2, width_mm=width - 4,
                    height_mm=7, font_size_pt=12, bold=True, align="center"),
        TextElement(text=profile_name, x_mm=2, y_mm=10, width_mm=width - 18, height_mm=5,
                    font_size_pt=8),
        QRElement(data=f"titulusprint ble {flow}", x_mm=width - 14, y_mm=height - 14,
                  size_mm=12),
    ])


async def status_query(t: BleTransport, query: bytes | None, label: str) -> None:
    if query is None:
        return
    log(f"{label}: >> {hexdump(query)}")
    await t.write(query)
    await asyncio.sleep(1.0)


async def run(args: argparse.Namespace) -> None:
    if args.scan:
        for d in await scan_ble(args.scan_time):
            print(f"- {d.name:30} {d.address}  RSSI={d.rssi}")
        return
    if not args.address:
        sys.exit("--address is required (use --scan to find it)")

    prof = get_profile(args.profile)
    enc = prof.make_encoder()
    t = BleTransport(DeviceInfo("ble", args.address, args.address), flow=args.flow,
                     write_uuid=args.write_char, notify_uuid=args.notify_char)
    if args.chunk:
        t.chunk_size = args.chunk
    t.delay_s = args.delay
    t.on_notify_char = lambda uuid, data: log(f"<< [{uuid[4:8] if len(uuid) > 8 else uuid}] "
                                              f"{hexdump(data)}")
    t.on_disconnect = lambda: log("!! disconnected")

    log(f"Connecting to {args.address} (flow={args.flow}, profile={prof.name})…")
    await t.open()
    write_uuid, notify_uuid = t.characteristics
    log(f"Connected. MTU={t._client.mtu_size} write={write_uuid} notify={notify_uuid} "
        f"credit_char={t._credit_char.uuid if t._credit_char else None} "
        f"flow={t.flow} response={t._response} chunk={t.effective_chunk_size()}")
    try:
        await status_query(t, enc.status_request(), "status before")
        if not args.dry_run:
            doc = test_document(prof.name, args.flow, args.width, args.height)
            jobs = prepare_labels([doc], 1, prof)
            packets = enc.encode([j.job for j in jobs], PrintOptions(density=args.density)).packets
            total = sum(len(p) for p in packets)
            writes = [0]

            def progress(n: int) -> None:
                writes[0] += 1

            log(f"Sending {len(packets)} packets, {total} bytes…")
            start = time.monotonic()
            for p in packets:
                await t.write(p, progress)
            dt = time.monotonic() - start
            log(f"Sent {total} bytes in {writes[0]} writes, {dt:.2f} s "
                f"({total / dt / 1024:.1f} KiB/s); flow at end={t.flow}")
            await asyncio.sleep(args.listen)
        await status_query(t, enc.status_request(), "status after")
    finally:
        await t.close()
        out = Path(__file__).with_name(f"ble_test_{time.strftime('%Y%m%d-%H%M%S')}.log")
        out.write_text("\n".join(LOG), encoding="utf-8")
        print(f"\nLog saved to {out}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scan", action="store_true", help="list BLE devices and exit")
    ap.add_argument("--scan-time", type=float, default=6.0)
    ap.add_argument("--address", help="BLE address / UUID of the printer")
    ap.add_argument("--flow", choices=FLOW_MODES, default="ack")
    ap.add_argument("--profile", default="pt260_tspl", choices=sorted(PROFILES))
    ap.add_argument("--width", type=float, default=50.0, help="label width in mm")
    ap.add_argument("--height", type=float, default=30.0, help="label height in mm")
    ap.add_argument("--density", type=int, default=8)
    ap.add_argument("--chunk", type=int, help="force chunk size in bytes")
    ap.add_argument("--delay", type=float, default=0.0, help="pause between chunks (s)")
    ap.add_argument("--listen", type=float, default=3.0, help="seconds to listen after sending")
    ap.add_argument("--write-char", help="force the write characteristic UUID")
    ap.add_argument("--notify-char", help="force the notify characteristic UUID")
    ap.add_argument("--dry-run", action="store_true", help="only send the status query")
    asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    main()
