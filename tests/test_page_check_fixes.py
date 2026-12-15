"""Page-check fixes from CERC day 1 (20 Nov 2026): invisible paragraph shading, reader disputes, order in tables."""
from collections import Counter

import pytest

fitz = pytest.importorskip("fitz")
pdfplumber = pytest.importorskip("pdfplumber")

from local_vector_batch.native_consensus import per_dispute_consensus
from local_vector_batch.native_table_grid import ruling_edges
from local_vector_batch.native_tables import invisible_fill_candidate
from local_vector_batch import quality_gate as qg

RAW = "unresolved_raw_candidate_no_filtered_ruling_match"


class _Ops:
    """Raw PDF drawing operators, as Word writes them (``re f`` with no closepath), top-left coordinates."""
    H = 842

    def __init__(self, page):
        self.page, self.ops = page, []

    def rect(self, x0, y0, x1, y1, fill=None, stroke=None, width=0.7):
        y = self.H - y1
        paint = []
        if fill is not None:
            paint.append("%g %g %g rg" % fill)
        if stroke is not None:
            paint.append("%g %g %g RG %g w" % (*stroke, width))
        op = "B" if fill is not None and stroke is not None else ("f" if fill is not None else "S")
        self.ops.append(f"q {' '.join(paint)} {x0} {y} {x1 - x0} {y1 - y0} re {op} Q")

    def line(self, x0, y0, x1, y1, width=0.7):
        self.ops.append(f"q 0 0 0 RG {width} w {x0} {self.H - y0} m {x1} {self.H - y1} l S Q")

    def text(self, x, y, value):
        self.page.insert_text((x, y), value)


def _pdf(tmp_path, draw):
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    ops = _Ops(page)
    draw(ops)
    xref = page.get_contents()[-1] if page.get_contents() else None
    stream = ("\n".join(ops.ops) + "\n").encode()
    if xref:
        doc.update_stream(xref, stream + doc.xref_stream(xref))  # shapes first, text on top
    else:
        page.insert_text((0, -10), " ")
        xref = page.get_contents()[-1]
        doc.update_stream(xref, stream + doc.xref_stream(xref))
    path = tmp_path / "page.pdf"
    doc.save(path)
    return path


def _shaded_paragraphs(page, bar=False, short_last=False):
    """Word's per-paragraph white fill behind multi-line paragraphs; optional heading underline bar."""
    for i, y in enumerate((100, 160, 220)):
        width = 120 if short_last and i == 2 else 400
        page.rect(72, y, 72 + width, y + 50, fill=(1, 1, 1))
        page.text(76, y + 15, f"{i + 1}. The Petitioner has filed the amended memo of parties.")
        page.text(76, y + 35, "The Commission directed the respondent to reply.")
    if bar:
        page.rect(72, 95, 300, 96, fill=(0, 0, 0))


def test_white_paragraph_shading_is_prose_not_a_table(tmp_path):
    path = _pdf(tmp_path, _shaded_paragraphs)
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        rec = invisible_fill_candidate(page, {"id": "t1", "bbox": [70, 98, 474, 272], "detection_method": RAW,
                                              "column_count": 1})
    assert rec and rec["white_rectangles"] == 3 and rec["horizontal_bars"] == []


def test_invisible_only_candidate_with_any_column_count_is_prose(tmp_path):
    path = _pdf(tmp_path, lambda p: _shaded_paragraphs(p, short_last=True))
    with pdfplumber.open(path) as pdf:
        rec = invisible_fill_candidate(pdf.pages[0], {"id": "t1", "bbox": [70, 98, 474, 272],
                                                      "detection_method": RAW, "column_count": 2})
    assert rec is not None


def test_underline_bar_allowed_only_for_single_column(tmp_path):
    path = _pdf(tmp_path, lambda p: _shaded_paragraphs(p, bar=True))
    box = [70, 94, 474, 272]
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        assert invisible_fill_candidate(page, {"id": "t", "bbox": box, "detection_method": RAW, "column_count": 1})
        assert invisible_fill_candidate(page, {"id": "t", "bbox": box, "detection_method": RAW,
                                               "column_count": 2}) is None


def test_visible_ruled_table_is_never_treated_as_shading(tmp_path):
    def draw(page):
        _shaded_paragraphs(page)
        page.rect(72, 100, 472, 270, stroke=(0, 0, 0))  # a drawn border
        page.line(272, 100, 272, 270)
    path = _pdf(tmp_path, draw)
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        for cols in (1, 2):
            assert invisible_fill_candidate(page, {"id": "t", "bbox": [70, 98, 474, 272], "detection_method": RAW,
                                                   "column_count": cols}) is None


def test_ruled_detection_is_left_alone(tmp_path):
    path = _pdf(tmp_path, _shaded_paragraphs)
    with pdfplumber.open(path) as pdf:
        assert invisible_fill_candidate(pdf.pages[0], {"id": "t", "bbox": [70, 98, 474, 272],
                                                       "detection_method": "source_rulings", "column_count": 1}) is None


def test_white_rectangle_edges_are_not_rules(tmp_path):
    def draw(page):
        _shaded_paragraphs(page)
        page.line(72, 300, 472, 300)
    path = _pdf(tmp_path, draw)
    with pdfplumber.open(path) as pdf:
        h, v = ruling_edges(pdf.pages[0])
    assert len(h) == 1 and abs(h[0][0] - 300) < 1 and v == []


def test_two_of_three_readers_settle_each_dispute():
    selected = "The amended memo dated 30.06.2025 was filed on the 1st day; the 2nd hearing follows."
    pypdf = "The ame nded memo dated 30.06 2025 was filed on the 1st day; the 2nd hearing follows."
    pdfium = "The amended memo dated 30.06.2025 was filed on the 1 st day; the 2 nd hearing follows."
    assert per_dispute_consensus(selected, pypdf, pdfium)


def test_dispute_both_readers_reject_holds_the_page():
    selected = "The amended memo dated 30.06.2025 was filed."
    pypdf = "The amended memo dated 30.06.2026 was filed."
    pdfium = "The amended memo dated 30.06.2026 was filed."
    assert not per_dispute_consensus(selected, pypdf, pdfium)


def test_dispute_neither_reader_confirms_holds_the_page():
    selected = "The amended memo dated 30.06.2025 was filed on the 1st day."
    pypdf = "The ame nded memo dated 30.06.2025 was filed on the 1st day."
    pdfium = "The amen ded memo dated 30.06.2025 was filed on the 1st day."
    assert not per_dispute_consensus(selected, pypdf, pdfium)


def _order_case(selected, independent, tokens, **overrides):
    geometry = {"reason": "independent_order_or_numbers_disagree", "unaccounted_ink_pixels": 0,
                "unresolved_visual_regions": [], "rendered_image_sha256": "a" * 64}
    proof = {"kind": "native_ruled_table_grid", "tables": [{"line_order_text": tokens}]}
    components = {"layout": {"state": "pass", "basis": "native_tables_bounded_by_drawn_rules_and_native_words"},
                  "ordered_operators": {"state": "pass"},
                  "source_render": {"state": "fail", "reason": "independent_order_or_numbers_disagree"}}
    geometry.update(overrides.pop("geometry", {}))
    components.update(overrides.pop("components", {}))
    return qg._order_only_inside_proven_tables(selected, independent, geometry, proof, components)


SEL = "Sl Applicant\n1 Zenataris 66 MW\nRenewable\n2 Ayana 171.6 MW\nEnergy"
IND = "Sl Applicant\n1 Zenataris Renewable 66 MW\n2 Ayana Energy 171.6 MW"
CELLS = "1 Zenataris 66 MW\nRenewable\n2 Ayana 171.6 MW\nEnergy"


def test_order_only_inside_proven_table_cells_passes():
    disputed = _order_case(SEL, IND, CELLS)
    pieces = set(qg.WORD.findall(qg._normalized(CELLS)))
    assert disputed and "renewable" in disputed and set(disputed) <= pieces


def _disputed(a, b):
    from difflib import SequenceMatcher
    x, y = qg.WORD.findall(qg._normalized(a)), qg.WORD.findall(qg._normalized(b))
    out = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(a=x, b=y, autojunk=False).get_opcodes():
        if tag != "equal":
            out += x[i1:i2] + y[j1:j2]
    return out


def test_order_only_needs_the_tokens_inside_proven_cells():
    assert _order_case(SEL, IND, CELLS.replace("Renewable", "Wind")) is None


def test_order_only_needs_identical_words():
    assert _order_case(SEL, IND.replace("Renewable", "Renewables"), CELLS) is None


def test_order_only_needs_all_ink_accounted_and_a_grid_proof():
    assert _order_case(SEL, IND, CELLS, geometry={"unaccounted_ink_pixels": 40}) is None
    assert _order_case(SEL, IND, CELLS, components={"layout": {"state": "unknown"}}) is None
    assert _order_case(SEL, IND, CELLS, geometry={"reason": "source_ink_outside_native_glyphs"}) is None
    assert Counter(qg.WORD.findall(SEL)) == Counter(qg.WORD.findall(IND))


def test_token_both_readers_hold_but_selected_dropped_is_held():
    assert not per_dispute_consensus("a 5 b", "a 5 b 7", "7 a 5 b")
    assert not per_dispute_consensus("a b c", "a Y b c", "a Y c")


def test_swapped_prose_values_that_also_occur_in_a_table_are_held():
    sel, ind = "Rs 10 penalty and Rs 20 fee", "Rs 20 penalty and Rs 10 fee"
    assert _order_case(sel, ind, "10 20") is None
    # the reviewer's cases: a prose copy of the table's own words, and values interleaved with table words
    prose = "Rs 10 penalty and Rs 20 fee. T: Rs 10 penalty and Rs 20"
    assert _order_case(prose, prose.replace("Rs 10 penalty and Rs 20 fee", "Rs 20 penalty and Rs 10 fee"),
                       "Rs 10 penalty and Rs 20") is None
    # the page holds the table's own words too, so a prose copy is outnumbered and cannot claim the table
    assert _order_case("pay 10 within 20 days. 10 within 20", "pay 20 within 10 days. 10 within 20",
                       "10 within 20") is None


def test_receipt_provenance_failure_is_never_overridden():
    assert _order_case(SEL, IND, CELLS, components={
        "source_render": {"state": "fail", "reason": "source_geometry_receipt_provenance_mismatch"}}) is None


def test_side_by_side_white_cells_stay_a_table(tmp_path):
    def draw(page):
        for y in (100, 140):
            for x in (72, 272):
                page.rect(x, y, x + 200, y + 40, fill=(1, 1, 1))
                page.text(x + 4, y + 20, "Cell value 42")
    path = _pdf(tmp_path, draw)
    with pdfplumber.open(path) as pdf:
        assert invisible_fill_candidate(pdf.pages[0], {"id": "t", "bbox": [70, 98, 474, 182],
                                                       "detection_method": RAW, "column_count": 2}) is None


def test_prose_copy_of_a_table_line_read_in_cell_order_is_held():
    table = "Payer\nbuyer pays seller"
    assert _order_case("Here the buyer pays seller. Payer seller buyer pays",
                       "Here the seller pays buyer. Payer seller buyer pays", table) is None
