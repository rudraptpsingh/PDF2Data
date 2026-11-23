"""An additive cell-by-cell reading of a page whose verified ruled tables interleave in the source text.

Page `text` is never changed: quality gates compare it in order with independent readers, and hashes and spans bind
to it. A reading exists only when rulings, glyph ownership and the line partition all hold and neighbouring cells
actually wrap across shared lines. Every character is conserved.
"""
from __future__ import annotations

from collections import Counter
from hashlib import sha256

from .native_tables import OPEN_TOP_CONTINUATION_ROW, table_shape

CONTRACT = "pdf2data.table-page-text.v1"
_CROSS_TOLERANCE = 1.0


def _sha(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def _compact(value: str) -> Counter:
    return Counter(char for char in value if not char.isspace())


def _owner(char: dict, spans: list[dict]):
    x, y = (char["x0"] + char["x1"]) / 2, (char["top"] + char["bottom"]) / 2
    owners = [i for i, cell in enumerate(spans)
              if cell["bbox"][0] <= x <= cell["bbox"][2] and cell["bbox"][1] <= y <= cell["bbox"][3]]
    if len(owners) != 1:
        return None
    box = spans[owners[0]]["bbox"]
    if char["x0"] < box[0] - _CROSS_TOLERANCE or char["x1"] > box[2] + _CROSS_TOLERANCE:
        return None
    return owners[0]


def _verified_block(found, lines: list[dict]):
    """(first line, last line, row texts) for a table that needs and passes rewriting."""
    if getattr(found, "_powerlex_detection", None) not in (None, OPEN_TOP_CONTINUATION_ROW):
        return None
    cells = found.extract()
    if not cells or len(cells[0]) < 2:
        return None
    try:
        shape = table_shape(found, cells, "table")
    except (ValueError, IndexError):
        return None
    if not shape or shape["unresolved_grid_slots"]:
        return None
    spans = sorted(shape["cell_spans"], key=lambda cell: (cell["row"], cell["column"]))
    x0, top, x1, bottom = found.bbox
    inside, owned = [], [Counter() for _ in spans]
    owners_by_line: dict[int, set[int]] = {}
    for number, line in enumerate(lines):
        glyphs = [c for c in line["chars"] if c["text"].strip()]
        hits = [x0 <= (c["x0"] + c["x1"]) / 2 <= x1 and top <= (c["top"] + c["bottom"]) / 2 <= bottom for c in glyphs]
        if not any(hits):
            continue
        if not all(hits):
            return None
        owners = set()
        for char in glyphs:
            owner = _owner(char, spans)
            if owner is None:
                return None
            owned[owner][char["text"]] += 1
            owners.add(owner)
        inside.append(number)
        owners_by_line[number] = owners
    if not inside or inside != list(range(inside[0], inside[-1] + 1)):
        return None
    if any(owned[i] != _compact(cell["text"] or "") for i, cell in enumerate(spans)):
        return None
    # A wrapped cell interleaves when another cell has text on any line of its span.
    interleaved = False
    for owner in range(len(spans)):
        touched = [n for n in inside if owner in owners_by_line[n]]
        if len(touched) > 1 and any(owners_by_line[n] != {owner} for n in range(touched[0], touched[-1] + 1)):
            interleaved = True
            break
    if not interleaved:
        return None
    rows: dict[int, list[str]] = {}
    for cell in spans:
        value = " ".join((cell["text"] or "").split())
        if value:
            rows.setdefault(cell["row"], []).append(value)
    return inside[0], inside[-1], ["\t".join(rows[row]) for row in sorted(rows)]


def table_reading_text(page, found_tables, text: str):
    """Return (reading, receipt), or (None, None) when no verified table needs one."""
    if not text or not found_tables:
        return None, None
    lines = page.extract_text_lines(return_chars=True)
    source = [line["text"] for line in lines]
    if "\n".join(source) != text:
        return None, None
    blocks = []
    for index, found in enumerate(found_tables):
        block = _verified_block(found, lines)
        if block:
            blocks.append((index, found, block))
    blocks.sort(key=lambda item: item[2][0])
    if not blocks or any(a[2][1] >= b[2][0] for a, b in zip(blocks, blocks[1:])):
        return None, None
    output, cursor = [], 0
    for _, _, (first, last, rows) in blocks:
        output += source[cursor:first] + rows
        cursor = last + 1
    output += source[cursor:]
    reading = "\n".join(output)
    if reading == text or _compact(reading) != _compact(text):
        return None, None
    return reading, {"contract_version": CONTRACT, "page_text_sha256": _sha(text), "reading_text_sha256": _sha(reading),
                     "tables": [{"table_index": index, "bbox": [round(float(v), 2) for v in found.bbox],
                                 "source_line_start": block[0], "source_line_end": block[1]}
                                for index, found, block in blocks],
                     "basis": "ruled_grid_glyph_ownership_and_exact_character_conservation"}
