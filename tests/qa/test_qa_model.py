"""QA: modelo y formato .plabel (app/model/label.py)."""
from __future__ import annotations

import json
from dataclasses import fields
from pathlib import Path

import pytest

from app.model.label import (PRESETS, BarcodeElement, ImageElement, LabelDocument, QRElement,
                             ShapeElement, TextElement)


def full_doc() -> LabelDocument:
    return LabelDocument(width_mm=40, height_mm=20, dpi=203, gap_mm=2.5, name="Prueba ñ €", elements=[
        TextElement(text="Línea 1\nLínea 2 {{nombre}}", x_mm=1.5, y_mm=2.25, width_mm=20,
                    height_mm=9, font_family="Helvetica", font_size_pt=11.5, bold=True,
                    italic=True, underline=True, align="center", rotation_deg=15, invert=True,
                    valign="bottom", fit="wrap"),
        ImageElement(path="/tmp/logo ñ.png", x_mm=3, y_mm=4, width_mm=5, height_mm=6,
                     keep_aspect=False, dither=False, threshold=77, rotation_deg=90),
        QRElement(data="https://ex.com/ü?a=1&b=2", x_mm=25, y_mm=1, size_mm=12.5),
        BarcodeElement(data="590123412345", symbology="ean13", x_mm=1, y_mm=12,
                       width_mm=30, height_mm=7, show_text=False),
        ShapeElement(shape="ellipse", x_mm=0.5, y_mm=0.5, width_mm=39, height_mm=19,
                     stroke_mm=0.6, filled=True),
    ])


def test_roundtrip_all_fields(tmp_path: Path) -> None:
    doc = full_doc()
    p = tmp_path / "a.plabel"
    doc.save(p)
    back = LabelDocument.load(p)
    assert back == doc
    for a, b in zip(doc.elements, back.elements):
        assert type(a) is type(b)
        for f in fields(a):
            assert getattr(a, f.name) == getattr(b, f.name), f.name


def test_file_is_utf8_json_readable(tmp_path: Path) -> None:
    p = tmp_path / "a.plabel"
    full_doc().save(p)
    raw = p.read_bytes()
    assert "ñ".encode() in raw            # ensure_ascii=False
    d = json.loads(raw.decode("utf-8"))
    assert d["elements"][0]["type"] == "text"
    assert {"width_mm", "height_mm", "dpi", "gap_mm", "elements", "name"} <= set(d)


def test_old_file_without_new_fields_loads_defaults(tmp_path: Path) -> None:
    """Un .plabel anterior a valign/fit debe abrir con los valores por defecto."""
    d = full_doc().to_dict()
    del d["elements"][0]["valign"], d["elements"][0]["fit"]
    p = tmp_path / "old.plabel"
    p.write_text(json.dumps(d), "utf-8", newline="")
    el = LabelDocument.load(p).elements[0]
    assert el.valign == "top" and el.fit == "shrink"


@pytest.mark.parametrize("content", [
    "", "{", "[]", '{"elements": [{"type": "nope"}]}', '{"elements": [{"text": "x"}]}',
    '{"width_mm": 50, "foo": 1}', '\xff\xfe',
])
def test_damaged_files_raise(tmp_path: Path, content: str) -> None:
    p = tmp_path / "bad.plabel"
    p.write_text(content, "latin-1", newline="")
    with pytest.raises(Exception):
        LabelDocument.load(p)


def test_defaults_contract() -> None:
    d = LabelDocument()
    assert (d.width_mm, d.height_mm, d.dpi, d.gap_mm) == (50.0, 30.0, 203, 3.0)
    t = TextElement()
    assert t.fit == "shrink" and t.valign == "top"
    assert BarcodeElement().symbology == "code128"


def test_ids_unique() -> None:
    assert len({TextElement().id for _ in range(500)}) == 500


def test_presets() -> None:
    assert PRESETS[0].name.startswith("50 × 30") and (PRESETS[0].width_mm, PRESETS[0].height_mm) == (50, 30)
    assert any(p.gap_mm == 0 for p in PRESETS)
    for p in PRESETS:
        assert p.width_mm > 0 and p.height_mm > 0
