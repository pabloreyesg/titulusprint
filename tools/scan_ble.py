"""Scan for Bluetooth LE printers and list their services and characteristics.

Usage:
    .venv/bin/python tools/scan_ble.py                 # scan and explore candidates
    .venv/bin/python tools/scan_ble.py --all           # show every device
    .venv/bin/python tools/scan_ble.py --address <ID>  # explore one device

The output is also saved to tools/ble_report.txt
"""
import argparse
import asyncio
import sys
from pathlib import Path

from bleak import BleakClient, BleakScanner

KEYWORDS = ("pt", "print", "label", "260", "ble", "lp", "tp")
REPORT = Path(__file__).with_name("ble_report.txt")
lines: list[str] = []


def out(msg: str = "") -> None:
    print(msg)
    lines.append(msg)


async def explore(address: str) -> None:
    out(f"\n=== Connecting to {address} ===")
    try:
        async with BleakClient(address, timeout=15) as client:
            out(f"Connected. MTU: {client.mtu_size}")
            for service in client.services:
                out(f"\n[Service] {service.uuid}  ({service.description})")
                for ch in service.characteristics:
                    props = ",".join(ch.properties)
                    out(f"   [Char] {ch.uuid}  props={props}  ({ch.description})")
                    if "read" in ch.properties:
                        try:
                            val = await client.read_gatt_char(ch)
                            out(f"        value: {val.hex()}  {val!r}")
                        except Exception as e:  # noqa: BLE001
                            out(f"        (could not read: {e})")
    except Exception as e:  # noqa: BLE001
        out(f"Connection error: {e}")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="show every device")
    ap.add_argument("--address", help="explore only this device")
    ap.add_argument("--time", type=float, default=8.0, help="scan duration in seconds")
    args = ap.parse_args()

    if args.address:
        await explore(args.address)
    else:
        out(f"Scanning Bluetooth for {args.time:.0f} s... (switch the printer on)")
        found = await BleakScanner.discover(timeout=args.time, return_adv=True)
        candidates = []
        for addr, (dev, adv) in sorted(found.items(), key=lambda x: -(x[1][1].rssi or -999)):
            name = dev.name or adv.local_name or ""
            is_cand = any(k in name.lower() for k in KEYWORDS)
            if args.all or is_cand:
                out(f"- {name or '(no name)':30} {addr}  RSSI={adv.rssi}  "
                    f"services={adv.service_uuids}")
            if is_cand:
                candidates.append(addr)
        if not candidates:
            out("\nNo candidates found by name. Try --all and then --address <ID>.")
        for addr in candidates:
            await explore(addr)

    REPORT.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nReport saved to {REPORT}")


if __name__ == "__main__":
    if sys.platform == "darwin":
        print("Note: macOS will ask for Bluetooth permission for the terminal the first time.\n")
    asyncio.run(main())
