# -*- mode: python ; coding: utf-8 -*-
"""Especificación PyInstaller para TitulusPrint (macOS / Windows / Linux).

Uso (desde la raíz del proyecto):
    pyinstaller --noconfirm --clean packaging/titulusprint.spec
Resultado en dist/:
    macOS  -> dist/TitulusPrint.app
    Windows-> dist/TitulusPrint/TitulusPrint.exe
    Linux  -> dist/TitulusPrint/TitulusPrint
"""
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).parent
sys.path.insert(0, str(ROOT))
from app.version import APP_ID, APP_NAME, __version__  # noqa: E402

hidden = []
hidden += collect_submodules("app")
hidden += collect_submodules("bleak")          # backends BLE por plataforma (corebluetooth/winrt/bluezdbus)
hidden += collect_submodules("barcode")
hidden += collect_submodules("qrcode")
hidden += ["usb.backend.libusb1", "serial.tools.list_ports"]
if sys.platform == "win32":
    hidden += ["win32print", "win32api", "pywintypes"]

binaries = []
datas = []
try:  # libusb-1.0 empaquetado (mac/win/linux)
    binaries += collect_dynamic_libs("libusb_package")
    datas += collect_data_files("libusb_package")
except Exception:
    pass
datas += collect_data_files("barcode")          # fuentes usadas por python-barcode

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter", "pytest", "PySide6.QtWebEngineCore", "PySide6.Qt3DCore",
              "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtMultimedia"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name=APP_NAME,
    console=False,                 # app gráfica, sin terminal
    disable_windowed_traceback=False,
    target_arch=None,              # arquitectura del runner (arm64 en Apple Silicon)
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name=APP_NAME)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name=f"{APP_NAME}.app",
        bundle_identifier=APP_ID,
        version=__version__,
        info_plist={
            "CFBundleDisplayName": APP_NAME,
            "CFBundleShortVersionString": __version__,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
            # Obligatorio: sin esto macOS cierra la app al usar Bluetooth (CoreBluetooth)
            "NSBluetoothAlwaysUsageDescription":
                "TitulusPrint uses Bluetooth to connect to your label printer.",
            "CFBundleDocumentTypes": [{
                "CFBundleTypeName": "TitulusPrint template",
                "CFBundleTypeExtensions": ["titulus", "plabel"],
                "CFBundleTypeRole": "Editor",
            }],
        },
    )
