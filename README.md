# TitulusPrint

> *Titulus* — Latin for "label".
> A free desktop label designer for generic thermal label printers.

**Status: beta (0.1).** Use it, break it, and tell us what happened.

TitulusPrint lets you design labels with text, images, QR codes, barcodes and shapes,
preview exactly what will be printed, and send it to a cheap generic thermal printer over
USB or Bluetooth, with no vendor app or phone required.

## Features

- Visual WYSIWYG editor at real scale (mm): drag, resize, snap to grid, undo/redo
- Text with any system font, auto-shrink to fit, alignment, rotation, invert
- Images (dithering or threshold), QR codes, barcodes (Code 128, EAN-13/8, UPC-A, Code 39), shapes
- Pixel-exact 1-bit print preview
- Label size presets plus custom sizes and gap (die-cut or continuous)
- Batch printing from CSV with `{{column}}` placeholders
- Templates (`.titulus`)
- English and Spanish UI
- Simulated printer: saves every job as PNG plus raw bytes, so you can try the app without hardware

## Supported printers

| Printer | Connection | Status |
|---|---|---|
| Generic "Label Printer PT-260" (USB `0483:5720`, GEZHI) | USB | ✅ **Verified** (50 × 30 mm labels) |
| Generic "Label Printer PT-260" (`PT-260_xxxx`) | Bluetooth LE | ✅ **Verified** (acknowledged writes, the default `ack` mode) |
| Other TSPL printers (Xprinter, HPRT, iDPRT, Munbyn, Beeprt…) | USB | 🟡 Experimental: auto-detected, adjustable profile |
| ESC/POS printers | USB | 🟡 Experimental |
| Other printers over Bluetooth LE | BLE | 🟡 Experimental (try `tools/ble_test.py`) |
| Zebra / ZPL, Niimbot, Phomemo mini printers | — | ❌ Not supported |

If you try a printer that isn't listed, please open an issue with its model and the result,
even if it didn't work.

## Download

Get the latest build from the [Releases](../../releases) page:

- **macOS (Apple Silicon):** `TitulusPrint-macos-arm64.zip`. The app is unsigned, so the first
  time you open it you need to right-click it and choose **Open**.
- **Windows (x64):** `TitulusPrint-windows-x64.zip`. Unzip it and run `TitulusPrint.exe`.
  SmartScreen will warn you; choose **More info → Run anyway**.
  The printer must be installed in Windows; the "Generic / Text Only" driver works.
- **Linux (x64):** `TitulusPrint-linux-x64.tar.gz`. Install the udev rule so your user can
  access the printer:
  ```bash
  sudo cp 99-titulusprint.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger
  ```

## Run from source

Requires Python 3.13 or newer.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.main
```

Run the tests:

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/pytest
```

## How it works

The PT-260 identifies itself over USB as `COMMAND SET: TSC/ESC/POS` and speaks **TSPL**.
TitulusPrint renders the label to a 1-bit bitmap at 203 dpi, then sends it as:

```
SIZE 50 mm,30 mm / GAP 3 mm,0 mm / DIRECTION 1,0 / DENSITY 8 / CLS
BITMAP 0,0,50,240,0,<raw bits, 1 = white>
PRINT 1,<copies>
```

| Path | Contents |
|---|---|
| `app/model/` | Label document model and templates |
| `app/backend/` | Rendering, printer protocols (TSPL, ESC/POS), transports (USB, BLE, Windows spooler, Linux `usblp`, simulated) |
| `app/ui/` | PySide6 (Qt) desktop interface |
| `tests/` | Test suite (`tests/qa/` is the independent QA suite) |
| `tools/` | Diagnostic scripts for reverse-engineering new printers |

## License

[GPL-3.0](LICENSE). TitulusPrint uses Qt for Python (PySide6, LGPL-3.0).
