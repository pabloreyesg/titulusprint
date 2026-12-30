"""Detect printers connected over USB.

Usage:
    .venv/bin/python tools/scan_usb.py

Shows serial ports (/dev/cu.*, COMx), USB printer-class devices (class 7) with
their IEEE 1284 Device ID (GET_DEVICE_ID via pyusb/libusb, the most useful data to
diagnose a new printer: MODEL and COMMAND SET), and the system USB tree.
The output is also saved to tools/usb_report.txt
"""
import subprocess
import sys
from pathlib import Path

from serial.tools import list_ports

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

REPORT = Path(__file__).with_name("usb_report.txt")
lines: list[str] = []


def out(msg: str = "") -> None:
    print(msg)
    lines.append(msg)


def scan_printer_class() -> None:
    """USB printer-class devices (or known VID/PID) with their IEEE 1284 Device ID."""
    from app.backend.protocols.registry import detect_profile
    from app.backend.transports.usb import _is_printer, libusb_backend, read_device_id

    be = libusb_backend()
    if be is None:
        out("(libusb not available: install the libusb-package Python package)")
        return
    import usb.core
    import usb.util
    found = 0
    for dev in usb.core.find(find_all=True, backend=be):
        intf = _is_printer(dev)
        if intf is None:
            continue
        found += 1
        try:
            product = usb.util.get_string(dev, dev.iProduct) if dev.iProduct else None
            maker = usb.util.get_string(dev, dev.iManufacturer) if dev.iManufacturer else None
        except Exception:  # noqa: BLE001
            product = maker = None
        out(f"- VID:PID={dev.idVendor:04x}:{dev.idProduct:04x}  bus={dev.bus} addr={dev.address}"
            f"  interface={intf}  manufacturer={maker}  product={product}")
        info = read_device_id(dev, intf)
        if info:
            for k, v in info.items():
                out(f"      {k}: {v}")
            out(f"      -> suggested profile: {detect_profile(info) or '(unknown)'}")
        else:
            out("      (GET_DEVICE_ID did not answer: the device may be claimed by another driver)")
    if not found:
        out("(none)")


out("=== Serial ports ===")
ports = list(list_ports.comports())
for p in ports:
    out(f"- {p.device}  desc={p.description}  VID:PID={p.vid}:{p.pid}  "
        f"manufacturer={p.manufacturer}  product={p.product}")
if not ports:
    out("(none)")

out("\n=== USB printer-class devices (IEEE 1284 Device ID) ===")
try:
    scan_printer_class()
except Exception as e:  # noqa: BLE001
    out(f"Could not scan USB devices: {e}")

out("\n=== USB devices (system) ===")
try:
    if sys.platform == "darwin":
        cmd = ["system_profiler", "SPUSBDataType"]
    elif sys.platform.startswith("linux"):
        cmd = ["lsusb"]
    else:
        cmd = ["pnputil", "/enum-devices", "/connected", "/class", "USB"]
    info = subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout
    out(info.strip() or "(empty)")
except Exception as e:  # noqa: BLE001
    out(f"Could not query: {e}")

REPORT.write_text("\n".join(lines), encoding="utf-8")
print(f"\nReport saved to {REPORT}")
