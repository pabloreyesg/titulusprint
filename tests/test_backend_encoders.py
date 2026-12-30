"""Tests de encoders de protocolo y perfiles."""
from __future__ import annotations

from PIL import Image

from app.backend.api import PrintOptions
from app.backend.protocols.base import LabelJob, pack_rows
from app.backend.protocols.escpos_raster import EscPosRasterEncoder, decode_raster
from app.backend.protocols.phomemo_like import PhomemoLikeEncoder
from app.backend.protocols.registry import DEFAULT_PROFILE, PROFILES, get_profile
from app.backend.protocols.tspl import TSPLEncoder


def small_bitmap() -> Image.Image:
    """16x2: píxel negro en (0,0) y fila 1 entera negra en la mitad derecha."""
    img = Image.new("1", (16, 2), 1)
    img.putpixel((0, 0), 0)
    for x in range(8, 16):
        img.putpixel((x, 1), 0)
    return img


def test_pack_rows_bit_order() -> None:
    wb, rows, data = pack_rows(small_bitmap(), black_is_one=True)
    assert (wb, rows, data) == (2, 2, bytes([0x80, 0x00, 0x00, 0xFF]))
    _, _, raw = pack_rows(small_bitmap(), black_is_one=False)
    assert raw == bytes([0x7F, 0xFF, 0xFF, 0x00])


def test_pack_rows_pads_width() -> None:
    wb, rows, data = pack_rows(Image.new("1", (10, 1), 0), black_is_one=True)
    assert (wb, rows, data) == (2, 1, bytes([0xFF, 0xC0]))


def test_tspl_exact_bytes() -> None:
    job = LabelJob(small_bitmap(), 50, 30, 3, copies=2)
    pk = TSPLEncoder().encode([job], PrintOptions(copies=2, density=8)).packets
    assert pk == [
        b"SIZE 50 mm,30 mm\r\nGAP 3 mm,0 mm\r\nDIRECTION 1,0\r\nDENSITY 8\r\nCLS\r\n",
        b"BITMAP 0,0,2,2,0," + bytes([0x7F, 0xFF, 0xFF, 0x00]) + b"\r\n",
        b"PRINT 1,2\r\n",
    ]


def test_tspl_black_pixel_is_bit_zero() -> None:
    """Verificado en la PT-260: datos = PIL '1'.tobytes() sin invertir (negro -> bit 0)."""
    img = Image.new("1", (400, 240), 1)
    img.putpixel((0, 0), 0)
    pk = TSPLEncoder().encode_label(LabelJob(img, 50, 30, 3), PrintOptions())
    prefix = b"BITMAP 0,0,50,240,0,"
    assert pk[1].startswith(prefix)
    data = pk[1][len(prefix):-2]
    assert data == img.tobytes()
    assert len(data) == 50 * 240
    assert data[0] == 0x7F and data[1] == 0xFF


def test_tspl_continuous_speed_density_clamp() -> None:
    pk = TSPLEncoder().encode_label(LabelJob(small_bitmap(), 15.5, 40, 0),
                                    PrintOptions(density=99, speed=3))
    head = pk[0].decode()
    assert "SIZE 15.5 mm,40 mm" in head and "GAP 0 mm,0 mm" in head
    assert "DENSITY 15" in head and "SPEED 3" in head


def test_tspl_status() -> None:
    enc = TSPLEncoder()
    assert enc.status_request() == b"\x1b!?"
    ok = enc.parse_status(b"\x00")
    assert ok and ok.paper_out is False and ok.cover_open is False and ok.error is None
    bad = enc.parse_status(b"\x05")
    assert bad and bad.paper_out and bad.cover_open
    assert enc.parse_status(b"\x02").error.lower() == "paper jam"
    assert enc.parse_status(b"hello") is None


def test_escpos_exact_bytes() -> None:
    enc = EscPosRasterEncoder(band_rows=1, density_cmd="esc_n")
    pk = enc.encode([LabelJob(small_bitmap(), 2, 0.25, 3, copies=2)],
                    PrintOptions(copies=2, density=5)).packets
    band0 = b"\x1dv0\x00\x02\x00\x01\x00" + bytes([0x80, 0x00])
    band1 = b"\x1dv0\x00\x02\x00\x01\x00" + bytes([0x00, 0xFF])
    assert pk == [b"\x1b@", b"\x1bN\x04\x05", band0, band1, b"\x1d\x0c",
                  band0, band1, b"\x1d\x0c"]


def test_escpos_feed_lines_and_decode() -> None:
    enc = EscPosRasterEncoder(density_cmd="none", feed_lines=4)
    pk = enc.encode_label(LabelJob(small_bitmap(), 2, 0.25, 0), PrintOptions())
    assert pk[-1] == b"\x1bd\x04"
    imgs = decode_raster(b"".join(pk))
    assert len(imgs) == 1 and imgs[0].tobytes() == small_bitmap().tobytes()


def test_escpos_status() -> None:
    enc = EscPosRasterEncoder()
    assert enc.parse_status(b"\x12").paper_out is False
    assert enc.parse_status(b"\x72").paper_out is True
    assert enc.parse_status(b"\x13").flow == "pause"


def test_phomemo_d30_bytes() -> None:
    pk = PhomemoLikeEncoder(variant="d30").encode_label(
        LabelJob(small_bitmap(), 2, 0.25, 3), PrintOptions())
    assert pk[0] == b"\x1f\x11\x24\x00\x1b@"
    assert pk[1] == b"\x1dv0\x00\x02\x00\x02\x00" + bytes([0x80, 0, 0, 0xFF])
    assert pk[-1] == b"\x1bd\x00"
    assert PhomemoLikeEncoder().parse_status(b"\x1a\x04\x50").battery_pct == 80


def test_phomemo_m110_header_footer() -> None:
    enc = PhomemoLikeEncoder(variant="m110")
    job = enc.encode([LabelJob(small_bitmap(), 2, 0.25, 0)], PrintOptions(density=10, speed=3))
    assert job.packets[:4] == [b"\x1b@", b"\x1bN\x0d\x03", b"\x1bN\x04\x0a", b"\x1f\x11\x0b"]
    assert job.packets[-2:] == [b"\x1f\xf0\x05\x00", b"\x1f\xf0\x03\x00"]


def test_profiles() -> None:
    assert DEFAULT_PROFILE == "pt260_tspl"
    assert get_profile(None).encoder == "tspl"
    assert get_profile("no-existe").name == DEFAULT_PROFILE
    for p in PROFILES.values():
        assert p.make_encoder() is not None
        assert p.rotation_deg % 90 == 0
