"""Row/column proof for native ruled tables: extracted cells bounded by drawn rules, read back from native words.

A native page with tables passes the layout check only with a proof that its tables' rows and columns are right. For
a ruled native table this module proves it from the page itself, independently of the extractor's own grouping:

1. every extracted cell's four edges lie on lines or rectangle edges the PDF draws (``edge_coverage`` of each edge
   within ``edge_tolerance_pt``; curves are never used);
2. every native word inside the table lies wholly inside exactly one extracted cell (no word crosses a rule);
3. each cell's text equals the native words inside it, token for token, numbers included.

A table that fails any step leaves the page without a proof, so the layout check stays "unknown" as before.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict

SETTINGS = {"edge_tolerance_pt": 2.0, "edge_coverage": 0.9, "word_slack_pt": 1.0, "min_cells": 4}
TOKEN = re.compile(r"[^\W_]+(?:\.\d+)?", re.UNICODE)
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
KIND = "native_ruled_table_grid"


def _tokens(text):
    return Counter(w.casefold() for w in TOKEN.findall(text or ""))


def ruling_edges(source_page):
    """([(y, x0, x1)], [(x, y0, y1)]) from pdfplumber line and rectangle edges, top-left points; no curve edges.

    Invisible rectangles (white fill, no stroke: paragraph shading) draw nothing, so their edges are never rules.
    """
    from .native_tables import invisible_rectangle
    if hasattr(source_page, "filter"):
        visible = source_page.filter(lambda obj: not (obj.get("object_type") == "rect" and invisible_rectangle(obj)))
        edges = [e for e in visible.edges if e.get("object_type") in ("line", "rect_edge")]
    else:
        edges = (getattr(source_page, "line_edges", None) or []) + (getattr(source_page, "rect_edges", None) or [])
    h, v = [], []
    for edge in edges:
        if edge.get("orientation") == "h":
            h.append(((edge["top"] + edge["bottom"]) / 2, edge["x0"], edge["x1"]))
        elif edge.get("orientation") == "v":
            v.append(((edge["x0"] + edge["x1"]) / 2, edge["top"], edge["bottom"]))
    return h, v


def _covered(lines, pos, lo, hi, tol, need):
    spans = sorted((max(a, lo), min(b, hi)) for p, a, b in lines if abs(p - pos) <= tol and b > lo and a < hi)
    covered, end = 0.0, lo
    for a, b in spans:
        if b > end:
            covered += b - max(a, end)
            end = b
    return hi - lo > 0 and covered / (hi - lo) >= need


def prove_table(table, words, h, v, settings=SETTINGS):
    """(ok, detail) for one extracted table; words = [(x0, top, x1, bottom, text)]."""
    tol, need, slack = settings["edge_tolerance_pt"], settings["edge_coverage"], settings["word_slack_pt"]
    if table.get("extraction_basis") != "native_pdf_geometry":
        return False, "not a native table"
    if table.get("unresolved_grid_slots"):
        return False, "unresolved grid slots"
    cells = [c for c in table.get("cell_spans") or [] if c.get("bbox")]
    if len(cells) < settings["min_cells"]:
        return False, "too few cells"
    tx0, ty0, tx1, ty1 = table["bbox"]
    for c in cells:
        x0, y0, x1, y1 = c["bbox"]
        if not (_covered(h, y0, x0, x1, tol, need) and _covered(h, y1, x0, x1, tol, need) and
                _covered(v, x0, y0, y1, tol, need) and _covered(v, x1, y0, y1, tol, need)):
            return False, f"cell r{c['row']}c{c['column']} edge not drawn"
    inside = defaultdict(list)
    in_table = []
    for x0, y0, x1, y1, text in words:
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if not (tx0 - slack <= cx <= tx1 + slack and ty0 - slack <= cy <= ty1 + slack):
            continue
        homes = [i for i, c in enumerate(cells) if c["bbox"][0] - slack <= x0 and x1 <= c["bbox"][2] + slack
                 and c["bbox"][1] - slack <= y0 and y1 <= c["bbox"][3] + slack]
        if len(homes) != 1:
            return False, "a word is not inside exactly one cell"
        inside[homes[0]].append(text)
        in_table.append((y0, x0, text))
    tokens = 0
    for i, c in enumerate(cells):
        native = " ".join(inside[i])
        if _tokens(native) != _tokens(c.get("text")) or Counter(NUMBER.findall(native)) != Counter(
                NUMBER.findall(c.get("text") or "")):
            return False, f"cell r{c['row']}c{c['column']} text differs from native words"
        tokens += sum(_tokens(native).values())
    return True, {"table_id": table.get("id"), "table_geometry_sha256": table.get("table_geometry_sha256"),
                  "rows": table.get("row_count"), "columns": table.get("column_count"), "cells": len(cells),
                  "tokens_checked": tokens,
                  "line_order_text": _line_order(in_table)}


def _line_order(words, tolerance=3.0):
    """The table's native words as a page reader reads them: physical lines top to bottom, left to right."""
    lines = []
    for top, x0, text in sorted(words):
        if lines and top - lines[-1][0] <= tolerance:
            lines[-1][1].append((x0, text))
        else:
            lines.append([top, [(x0, text)]])
    return "\n".join(" ".join(t for _, t in sorted(line)) for _, line in lines)


def native_table_grid_proof(page: dict, tables: list, source_page, source_pdf_sha256: str):
    """A layout proof for every extracted table on this native page, or (None, reason)."""
    if not tables:
        return None, "no extracted table"
    h, v = ruling_edges(source_page)
    words = [(w["x0"], w["top"], w["x1"], w["bottom"], w["text"]) for w in source_page.extract_words()]
    proofs = []
    for table in tables:
        ok, detail = prove_table(table, words, h, v)
        if not ok:
            return None, detail
        proofs.append(detail)
    proof = {"kind": KIND, "source_pdf_sha256": source_pdf_sha256, "physical_page": page["page"],
             "page_text_sha256": page["text_sha256"], "tables": proofs, "settings": SETTINGS}
    proof["proof_sha256"] = hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()
    return proof, None
