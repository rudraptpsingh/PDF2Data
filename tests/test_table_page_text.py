"""Page text reads verified table grids cell by cell; anything unverified keeps its source order."""
from collections import Counter
from hashlib import sha256

import pdfplumber
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from local_vector_batch.native_tables import find_native_tables
from local_vector_batch.table_page_text import table_reading_text


def pdf(path, content):
    writer = PdfWriter()
    page = writer.add_blank_page(595, 842)
    font = writer._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                                NameObject("/BaseFont"): NameObject("/Helvetica")}))
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(content.encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    with open(path, "wb") as handle:
        writer.write(handle)
    return path


def text(x, y, value, size=10):
    return f"BT /F1 {size} Tf {x} {y} Td ({value}) Tj ET\n"


def grid(xs, ys, gray=0):
    rules = f"{gray} G 0.8 w\n"
    rules += "".join(f"{x} {ys[-1]} m {x} {ys[0]} l S\n" for x in xs)
    rules += "".join(f"{xs[0]} {y} m {xs[-1]} {y} l S\n" for y in ys)
    return rules


WRAPPED = (grid([60, 300, 540], [700, 670, 610, 580])
           + text(65, 680, "Authority") + text(305, 680, "Function")
           + text(65, 650, "NLDC or RLDC shall") + text(305, 650, "is carried out by")
           + text(65, 635, "periodically review") + text(305, 635, "the respective RLDC")
           + text(65, 620, "the over drawal") + text(305, 620, "for its control area")
           + text(65, 590, "SLDC") + text(305, 590, "State schedule"))


def read(path):
    with pdfplumber.open(path) as doc:
        page = doc.pages[0]
        raw = page.extract_text()
        return raw, table_reading_text(page, find_native_tables(page), raw)


def test_wrapped_neighbouring_cells_read_cell_by_cell(tmp_path):
    raw, (ordered, receipt) = read(pdf(tmp_path / "wrapped.pdf", WRAPPED))
    assert "NLDC or RLDC shall periodically review the over drawal\tis carried out by the respective RLDC for its control area" in ordered
    assert "shall is carried" in " ".join(raw.split())
    assert Counter("".join(ordered.split())) == Counter("".join(raw.split()))
    assert receipt["page_text_sha256"] != receipt["reading_text_sha256"]


def test_value_centred_between_wrapped_lines_is_read_after_its_label(tmp_path):
    content = (grid([60, 300, 540], [700, 670, 625]) + text(65, 680, "Item") + text(305, 680, "Value")
               + text(65, 655, "Net Short Term Loan") + text(305, 647, "12.50") + text(65, 640, "and Advances"))
    _, (ordered, receipt) = read(pdf(tmp_path / "centred.pdf", content))
    assert "Net Short Term Loan and Advances\t12.50" in ordered and receipt


def test_single_line_rows_are_left_byte_identical(tmp_path):
    content = grid([60, 300, 540], [700, 670, 640]) + text(65, 680, "Year") + text(305, 680, "Value") + text(65, 650, "2024") + text(305, 650, "12.50")
    raw, (ordered, receipt) = read(pdf(tmp_path / "plain.pdf", content))
    assert ordered is None and receipt is None


def test_multi_column_prose_without_rulings_is_unchanged(tmp_path):
    content = "".join(text(60, 700 - 15 * n, f"left column line {n}") + text(320, 700 - 15 * n, f"right column line {n}") for n in range(8))
    raw, (ordered, receipt) = read(pdf(tmp_path / "prose.pdf", content))
    assert ordered is None and receipt is None


def test_borderless_aligned_values_are_unchanged(tmp_path):
    content = "".join(text(60, 700 - 15 * n, f"Item {n}") + text(300, 700 - 15 * n, f"{n}.50") + text(450, 700 - 15 * n, f"{n}.75") for n in range(6))
    raw, (ordered, receipt) = read(pdf(tmp_path / "borderless.pdf", content))
    assert ordered is None and receipt is None


def test_unverified_grid_with_glyph_crossing_divider_keeps_source_order(tmp_path):
    content = WRAPPED + text(270, 620, "OVERFLOWING ACROSS RULE")
    raw, (ordered, receipt) = read(pdf(tmp_path / "crossing.pdf", content))
    assert ordered is None and receipt is None


def test_text_beside_table_on_same_line_keeps_source_order(tmp_path):
    raw, (ordered, receipt) = read(pdf(tmp_path / "side.pdf", WRAPPED + text(545, 635, "x")))
    assert ordered is None and receipt is None


def test_receipt_binds_reading_to_unchanged_source_text(tmp_path):
    raw, (reading, receipt) = read(pdf(tmp_path / "receipt.pdf", WRAPPED))
    assert receipt["page_text_sha256"] == sha256(raw.encode()).hexdigest()
    assert receipt["reading_text_sha256"] == sha256(reading.encode()).hexdigest()


def white_cells():
    return "1 g\n" + "".join(f"{x} {y} {w} 30 re f\n" for y in (670, 640) for x, w in ((60, 140), (200, 340))) + "0 g\n"


def test_invisible_fill_grid_over_prose_is_rejected_with_evidence(tmp_path):
    content = white_cells() + text(65, 680, "Damodar Valley") + text(205, 650, "is a statutory body")
    with pdfplumber.open(pdf(tmp_path / "white.pdf", content)) as doc:
        rejected = []
        assert find_native_tables(doc.pages[0], rejected=rejected) == []
    assert rejected[0]["reason"] == "no_visible_column_divider"
    assert rejected[0]["cells"][0][0] == "Damodar Valley"


def test_invisible_fill_grid_with_values_side_by_side_is_kept(tmp_path):
    content = white_cells() + text(65, 680, "Year") + text(205, 680, "12.50")
    with pdfplumber.open(pdf(tmp_path / "side-by-side.pdf", content)) as doc:
        assert len(find_native_tables(doc.pages[0])) == 1


def test_visible_grid_and_shaded_white_rule_grid_are_kept(tmp_path):
    visible = grid([60, 200, 540], [700, 670, 640]) + text(65, 680, "A") + text(205, 680, "B")
    shaded = "0.8 g 60 640 480 60 re f\n" + grid([60, 200, 540], [700, 670, 640], gray=1) + "0 g\n" + text(65, 680, "A") + text(205, 680, "B")
    for name, content in (("v.pdf", visible), ("s.pdf", shaded)):
        with pdfplumber.open(pdf(tmp_path / name, content)) as doc:
            assert len(find_native_tables(doc.pages[0])) == 1


def test_open_top_row_on_first_page_is_kept_from_ruling_evidence(tmp_path):
    xs = [90, 390, 500]
    rules = "0 G 0.8 w\n" + "".join(f"{x} 770 m {x} 640 l S\n" for x in xs) + "".join(f"90 {y} m 500 {y} l S\n" for y in (748, 720, 690, 640))
    content = rules + text(95, 755, "C.5.1 Less Loans and Advances") + text(395, 755, "0.00") + text(95, 730, "C.6 Other") + text(395, 730, "295.70") + text(95, 700, "C.7 Deferred") + text(395, 700, "0.00")
    with pdfplumber.open(pdf(tmp_path / "open.pdf", content)) as doc:
        cells = find_native_tables(doc.pages[0])[0].extract()
    assert cells[0] == ["C.5.1 Less Loans and Advances", "0.00"]
