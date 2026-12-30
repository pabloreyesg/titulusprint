"""Lógica (sin Qt) de impresión por lotes: CSV + campos {{columna}}."""
from __future__ import annotations

import copy
import csv
import io
import re
from pathlib import Path

from app.model.label import BarcodeElement, LabelDocument, QRElement, TextElement

PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")


def _fields(el: object) -> list[str]:
    if isinstance(el, TextElement):
        return ["text"]
    if isinstance(el, (QRElement, BarcodeElement)):
        return ["data"]
    return []


def placeholders(doc: LabelDocument) -> list[str]:
    """Nombres de campo {{...}} usados en el documento, en orden de aparición."""
    seen: list[str] = []
    for el in doc.elements:
        for f in _fields(el):
            for name in PLACEHOLDER_RE.findall(getattr(el, f)):
                if name not in seen:
                    seen.append(name)
    return seen


DELIMITERS: dict[str, str] = {";": "Semicolon (;)", ",": "Comma (,)", "\t": "Tab", "|": "Pipe (|)"}   # tr() al mostrar
SINGLE_COLUMN = ""          # «separador» que indica una sola columna
_NO_SPLIT = "\x1f"          # carácter que nunca aparece en un CSV de texto


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


_PRIORITY = ("\t", ";", "|", ",")      # desempate: tab > ; > | > ,


def _count_outside(line: str, delim: str) -> int:
    """Cuenta `delim` fuera de comillas dobles y de paréntesis/corchetes."""
    n, depth, quoted = 0, 0, False
    for ch in line:
        if ch == '"':
            quoted = not quoted
        elif quoted:
            continue
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == delim and depth == 0:
            n += 1
    return n


def sniff_delimiter(text: str, sample_rows: int = 5) -> str:
    """Separador probable. Regla: en la cabecera y las primeras `sample_rows` filas se
    cuentan los candidatos fuera de comillas y paréntesis; gana el que da el MISMO
    número de columnas (>1) en todas; desempate por prioridad tab > ; > | > ,.
    Si la cabecera no contiene ningún candidato, el archivo es de una sola columna."""
    lines = [ln for ln in text.splitlines() if ln.strip()][: 1 + sample_rows]
    if not lines:
        return SINGLE_COLUMN
    header = lines[0]
    in_header = [d for d in _PRIORITY if _count_outside(header, d) > 0]
    if not in_header:
        return SINGLE_COLUMN
    consistent = [d for d in in_header
                  if len({_count_outside(ln, d) for ln in lines}) == 1]
    if consistent:
        return consistent[0]
    # Ninguno es consistente: el que más filas iguala a la cabecera; luego prioridad.
    def score(d: str) -> int:
        h = _count_outside(header, d)
        return sum(1 for ln in lines[1:] if _count_outside(ln, d) == h)
    return max(in_header, key=lambda d: (score(d), -_PRIORITY.index(d)))


def detect_delimiter(path: str | Path) -> str:
    return sniff_delimiter(_decode(Path(path).read_bytes()))


def read_csv(path: str | Path, delimiter: str | None = None) -> tuple[list[str], list[dict[str, str]]]:
    """Lee un CSV detectando codificación (UTF-8/Latin-1) y separador (, ; tab |).
    `delimiter`: None = automático; SINGLE_COLUMN ("") = una sola columna."""
    text = _decode(Path(path).read_bytes())
    if delimiter is None:
        delimiter = sniff_delimiter(text)
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter or _NO_SPLIT)
    columns = [c.strip() for c in (reader.fieldnames or [])]
    rows: list[dict[str, str]] = []
    for r in reader:
        row = {(k or "").strip(): (v or "").strip() if isinstance(v, str) else "" for k, v in r.items()}
        if any(row.values()):
            rows.append(row)
    return columns, rows


def default_mapping(fields: list[str], columns: list[str]) -> dict[str, str | None]:
    """Asigna cada campo a la columna del mismo nombre (sin distinguir mayúsculas)."""
    lower = {c.lower(): c for c in columns}
    return {f: lower.get(f.lower()) for f in fields}


def fill_document(doc: LabelDocument, row: dict[str, str], mapping: dict[str, str | None]) -> LabelDocument:
    """Copia de `doc` con los {{campo}} sustituidos por los valores de la fila.
    Los campos sin columna asignada se dejan tal cual."""
    out = copy.deepcopy(doc)

    def sub(m: re.Match[str]) -> str:
        col = mapping.get(m.group(1))
        return row.get(col, "") if col else m.group(0)

    for el in out.elements:
        for f in _fields(el):
            setattr(el, f, PLACEHOLDER_RE.sub(sub, getattr(el, f)))
    return out


def build_batch(doc: LabelDocument, rows: list[dict[str, str]],
                mapping: dict[str, str | None]) -> list[LabelDocument]:
    return [fill_document(doc, r, mapping) for r in rows]
