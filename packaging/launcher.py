"""Punto de entrada para PyInstaller (equivale a `python -m app.main`)."""
import sys

from app.main import main

if __name__ == "__main__":
    sys.exit(main())
