"""Transportes: BLE (bleak), USB (pyusb / pyserial) y simulado."""
from app.backend.transports.base import Transport, TransportError

__all__ = ["Transport", "TransportError"]
