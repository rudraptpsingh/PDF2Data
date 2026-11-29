"""Ink the page itself draws (rules, shading, reviewed logos) is explained; anything else keeps the page held."""
import hashlib
import json

import pytest

pdfplumber = pytest.importorskip("pdfplumber")
pytest.importorskip("cv2")
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from local_vector_batch.quality_gate import native_source_raster_evidence
from local_vector_batch.source_paint import load_paint_policy, phash
from local_vector_batch.native_table_grid import prove_table

TEXT = (b"BT /F1 14 Tf 60 320 Td (The charge is 51% for 12 years.) Tj ET\n"
        b"BT /F1 14 Tf 60 60 Td (Approved for FY 2024-25.) Tj ET\n")  # body text near the foot, so rules sit in the body


def _pdf(path, extra: bytes = b""):
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=400)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
        NameObject("/F1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(TEXT + extra)
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _record(text):
    return {"page": 1, "method": "pdf_text", "text": text, "text_sha256": hashlib.sha256(text.encode()).hexdigest()}


def _check(path, sha, paint=None):
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        return native_source_raster_evidence(_record(page.extract_text()), page, sha,
                                             PdfReader(path).pages[0].extract_text(), paint=paint)


# --- explained -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("draw, kind", [
    (b"0 0 0 RG 1 w 60 150 280 40 re S", "drawn_rule"),               # a ruled box (table border)
    (b"0 0 0 RG 0.8 w 40 220 m 360 220 l S", "drawn_rule"),          # a thin stroked rule mid-page
    (b"0 0 0 rg 40 220 320 1.2 re f", "drawn_rule"),                 # a rule drawn as a thin filled bar
    (b"0.3 g 60 150 280 40 re f", "filled_rectangle"),               # grey shading (dark enough to be ink)
])
def test_page_drawn_ink_is_explained(tmp_path, draw, kind):
    sha = _pdf(tmp_path / "p.pdf", draw)
    proof = _check(tmp_path / "p.pdf", sha)
    assert proof["ready"], proof["reason"]
    assert proof["unresolved_visual_regions"] == []
    assert kind in {r.get("classification") for r in proof["decorative_regions"]}
    assert proof["source_paint"]["policy_sha256"] == load_paint_policy()["policy_sha256"]


# --- planted bad pages: must stay held -------------------------------------------------------------------------

@pytest.mark.parametrize("draw", [
    b"0 0 0 rg 60 150 80 30 re f",                                   # a solid black box: possible redaction
    b"0 0 0 RG 4 w 40 100 m 360 100 l S",                            # a thick bar, wider than a rule
    b"0 0 0 rg 60 150 m 120 210 l 180 150 l h f",                    # a filled shape (outlined text, an emblem)
    b"0 0 0 RG 1 w 60 150 m 90 200 120 120 160 170 c S",             # a curve: never a rule
    b"BT /F1 14 Tf 3 Tr 60 200 Td (hidden words) Tj ET 0 0 0 rg 60 196 90 12 re f",  # black box over hidden text
])
def test_planted_bad_pages_stay_held(tmp_path, draw):
    sha = _pdf(tmp_path / "p.pdf", draw)
    proof = _check(tmp_path / "p.pdf", sha)
    assert not proof["ready"]


def test_kill_switch_keeps_the_old_behaviour(tmp_path):
    sha = _pdf(tmp_path / "p.pdf", b"0 0 0 RG 1 w 60 150 280 40 re S")
    proof = _check(tmp_path / "p.pdf", sha, paint={"policy": {"enabled": False}})
    assert not proof["ready"] and proof["reason"] == "source_ink_outside_native_glyphs"


# --- reviewed logos --------------------------------------------------------------------------------------------

def _logo_pdf(path):
    pixels = bytes((0 if (x - 8) ** 2 + (y - 8) ** 2 < 30 else 255) for y in range(16) for x in range(16))
    image = b"q 60 0 0 60 60 140 cm BI /W 16 /H 16 /CS /G /BPC 8 ID " + pixels + b" EI Q\n"
    return _pdf(path, image)


def _registry(tmp_path, body, value):
    path = tmp_path / "logos.json"
    path.write_text(json.dumps({"schema": "powerlex.heldloop.logo-registry.v1",
                                "approved": [{"body": body, "phash": value, "variants": []}]}))
    return path


def _logo_hash(path):
    import numpy as np
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        image = page.images[0]
        rendered = page.to_image(resolution=120).original.convert("L")
        s = 120 / 72
        gray = np.asarray(rendered)
        return phash(gray[int(image["top"] * s):int(image["bottom"] * s) + 1,
                          int(image["x0"] * s):int(image["x1"] * s) + 1])


def test_reviewed_logo_of_this_publisher_is_explained(tmp_path):
    from local_vector_batch.source_paint import load_logo_registry
    sha = _logo_pdf(tmp_path / "p.pdf")
    registry = load_logo_registry(_registry(tmp_path, "CERC", _logo_hash(tmp_path / "p.pdf")))
    paint = {"policy": load_paint_policy(), "registry": registry, "publisher": "CERC"}
    proof = _check(tmp_path / "p.pdf", sha, paint=paint)
    assert proof["ready"], proof["reason"]
    assert "registered_publisher_logo" in {r.get("classification") for r in proof["decorative_regions"]}
    assert proof["source_paint"]["logo_registry_sha256"] == registry["sha256"]


def test_logo_of_another_publisher_or_unreviewed_stays_held(tmp_path):
    from local_vector_batch.source_paint import load_logo_registry
    sha = _logo_pdf(tmp_path / "p.pdf")
    registry = load_logo_registry(_registry(tmp_path, "CERC", _logo_hash(tmp_path / "p.pdf")))
    other = _check(tmp_path / "p.pdf", sha, paint={"policy": load_paint_policy(), "registry": registry, "publisher": "SECI"})
    none = _check(tmp_path / "p.pdf", sha, paint={"policy": load_paint_policy(), "registry": None, "publisher": "CERC"})
    assert not other["ready"] and not none["ready"]


# --- native ruled table proof ----------------------------------------------------------------------------------

def _grid(rows=3, cols=3, x=100, y=100, w=100, h=30):
    hs = [(y + h * r, x, x + w * cols) for r in range(rows + 1)]
    vs = [(x + w * c, y, y + h * rows) for c in range(cols + 1)]
    return hs, vs


def _table(texts, x=100, y=100, w=100, h=30, **override):
    cells = [{"row": r, "column": c, "text": t, "bbox": [x + w * c, y + h * r, x + w * (c + 1), y + h * (r + 1)]}
             for r, row in enumerate(texts) for c, t in enumerate(row)]
    return {"id": "t1", "extraction_basis": "native_pdf_geometry", "unresolved_grid_slots": [],
            "bbox": [x, y, x + w * len(texts[0]), y + h * len(texts)], "cell_spans": cells,
            "row_count": len(texts), "column_count": len(texts[0]), **override}


def _words(texts, x=100, y=100, w=100, h=30):
    return [(x + w * c + 5, y + h * r + 8, x + w * c + 60, y + h * r + 20, t)
            for r, row in enumerate(texts) for c, t in enumerate(row)]


TEXTS = [["Year", "Claimed", "Approved"], ["2024-25", "1655.27", "1655.17"], ["2025-26", "1702.10", "1699.00"]]


def test_ruled_table_with_matching_words_is_proven():
    ok, detail = prove_table(_table(TEXTS), _words(TEXTS), *_grid())
    assert ok and detail["cells"] == 9


@pytest.mark.parametrize("mutate", ["no_rules", "wrong_value", "word_crosses_rule", "unresolved_slots"])
def test_table_proof_refuses(mutate):
    table, words, (hs, vs) = _table(TEXTS), _words(TEXTS), _grid()
    if mutate == "no_rules":
        hs, vs = [], []
    elif mutate == "wrong_value":
        table["cell_spans"][5]["text"] = "1655.71"
    elif mutate == "word_crosses_rule":
        words.append((190, 140, 230, 150, "spill"))
    else:
        table["unresolved_grid_slots"] = [[1, 1]]
    assert not prove_table(table, words, hs, vs)[0]
