"""Envía bytes arbitrarios a la impresora e imprime las respuestas (descubrir protocolo).

Uso:
    .venv/bin/python tools/send_raw.py --usb-list                     # lista USB/serie
    .venv/bin/python tools/send_raw.py --usb auto --hex "1b 21 3f"    # estado TSPL
    .venv/bin/python tools/send_raw.py --usb auto --text 'SELFTEST\\r\\n'
    .venv/bin/python tools/send_raw.py --ble <UUID> --hex "1b40" --listen 5
    .venv/bin/python tools/send_raw.py --serial /dev/cu.usbserial-1 --baud 9600 -i
    .venv/bin/python tools/send_raw.py --usb auto --test-print --profile pt260_tspl

--usb acepta "auto" (primera impresora USB encontrada) o "usb:VVVV:PPPP:BUS:ADDR".
--hex puede repetirse; cada uno se envía como un paquete. -i: modo interactivo
(una línea hex por paquete; las que empiezan por ' se envían como texto con \\r\\n).
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.backend.api import DeviceInfo, PrintOptions  # noqa: E402
from app.i18n import tr  # noqa: E402
from app.backend.transports.base import Transport  # noqa: E402


def hexdump(data: bytes) -> str:
    txt = "".join(chr(b) if 32 <= b < 127 else "." for b in data)
    return f"{data.hex(' ')}  |{txt}|"


def parse_hex(s: str) -> bytes:
    return bytes.fromhex(s.replace(",", " ").replace("0x", "").replace(":", " "))


def unescape(s: str) -> bytes:
    return s.encode("latin-1").decode("unicode_escape").encode("latin-1")


async def make_transport(args: argparse.Namespace) -> Transport:
    if args.ble:
        from app.backend.transports.ble import BleTransport
        t: Transport = BleTransport(DeviceInfo("ble", args.ble, args.ble),
                                    write_uuid=args.write_char, notify_uuid=args.notify_char,
                                    with_response=args.with_response)
    elif args.serial:
        from app.backend.transports.usb import SerialTransport
        t = SerialTransport(DeviceInfo("usb", args.serial, args.serial), baudrate=args.baud)
    else:
        from app.backend.transports.usb import UsbPrinterTransport, scan_usb_printers
        addr = args.usb
        if addr == "auto":
            found = scan_usb_printers()
            if not found:
                sys.exit(tr("No USB printer found"))
            print(tr("Using {name}  {address}", name=found[0].name, address=found[0].address))
            addr = found[0].address
        t = UsbPrinterTransport(DeviceInfo("usb", addr, addr))
    if args.chunk:
        t.chunk_size = args.chunk
    t.delay_s = args.delay
    t.on_notify = lambda d: print(f"<< {hexdump(d)}")
    t.on_disconnect = lambda: print("!! " + tr("disconnected"))
    return t


def test_print_packets(profile_name: str) -> list[bytes]:
    """Etiqueta de prueba (marco + texto) codificada con el perfil indicado."""
    from app.backend.protocols.registry import get_profile
    from app.backend.service import prepare_labels
    from app.model.label import LabelDocument, ShapeElement, TextElement

    prof = get_profile(profile_name)
    doc = LabelDocument(elements=[
        ShapeElement(x_mm=0.5, y_mm=0.5, width_mm=49, height_mm=29, stroke_mm=0.5),
        TextElement(text=f"TEST {prof.name}", x_mm=2, y_mm=10, width_mm=46, height_mm=10,
                    font_size_pt=12, align="center", bold=True),
    ])
    jobs = prepare_labels([doc], 1, prof)
    enc = prof.make_encoder()
    return enc.encode([j.job for j in jobs], PrintOptions()).packets


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--ble", metavar="DIRECCION")
    g.add_argument("--usb", metavar="auto|usb:VVVV:PPPP:BUS:ADDR")
    g.add_argument("--serial", metavar="PUERTO")
    g.add_argument("--usb-list", action="store_true", help=tr("list USB printers and serial ports"))
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--hex", action="append", default=[], help=tr("hex packet (repeatable)"))
    ap.add_argument("--text", action="append", default=[], help=tr("text packet (supports \\r\\n)"))
    ap.add_argument("--file", help=tr("send the contents of a file (.bin)"))
    ap.add_argument("--test-print", action="store_true", help=tr("print a test label"))
    ap.add_argument("--profile", default="pt260_tspl")
    ap.add_argument("--listen", type=float, default=2.0, help=tr("seconds to listen at the end"))
    ap.add_argument("-i", "--interactive", action="store_true")
    ap.add_argument("--chunk", type=int, help=tr("chunk size (bytes)"))
    ap.add_argument("--delay", type=float, default=0.0, help=tr("pause between chunks (s)"))
    ap.add_argument("--write-char", help=tr("BLE: force write UUID"))
    ap.add_argument("--notify-char", help=tr("BLE: force notify UUID"))
    ap.add_argument("--with-response", action="store_true", default=None,
                    help=tr("BLE: write with response"))
    args = ap.parse_args()

    if args.usb_list:
        from app.backend.transports.usb import scan_usb_all
        for d in scan_usb_all():
            print(f"- {d.name:30} {d.address}")
        return
    if not (args.ble or args.usb or args.serial):
        ap.error(tr("specify --ble, --usb or --serial"))

    packets = [parse_hex(h) for h in args.hex] + [unescape(s) for s in args.text]
    if args.file:
        packets.append(Path(args.file).read_bytes())
    if args.test_print:
        packets += test_print_packets(args.profile)

    t = await make_transport(args)
    await t.open()
    print(tr("Connected."))
    if hasattr(t, "characteristics"):
        print(tr("Characteristics (write, notify): {chars}", chars=t.characteristics))  # type: ignore[attr-defined]
    try:
        for p in packets:
            print(f">> {hexdump(p[:64])}{' …' if len(p) > 64 else ''} ({len(p)} bytes)")
            await t.write(p)
        if args.interactive:
            print(tr("Interactive mode: one hex packet per line, prefix ' for text, empty line to quit."))
            while True:
                line = (await asyncio.to_thread(input, "> ")).strip()
                if not line:
                    break
                data = unescape(line[1:] + "\\r\\n") if line.startswith("'") else parse_hex(line)
                await t.write(data)
                await asyncio.sleep(0.5)
        await asyncio.sleep(args.listen)
    finally:
        await t.close()


if __name__ == "__main__":
    asyncio.run(main())
