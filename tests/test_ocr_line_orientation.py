import pytest

from local_vector_batch import ocr as ocr_module
from local_vector_batch.ocr import select_line_orientation

Image = pytest.importorskip("PIL.Image")


def line(text, confidence, top):
    return {"text": text, "confidence": confidence, "bbox": [.1, top, .9, top + .02], "words": []}


BODY = [("The Commission approved the tariff for the year", .99), ("Petition No. 415/MP/2024 was heard", .98)]


def page(rows):
    return [line(text, confidence, .1 + n * .05) for n, (text, confidence) in enumerate(rows)]


def test_upright_page_takes_upright_reading_of_a_flipped_line():
    classified = page(BODY + [("%E'O2", .74)])
    upright = page(BODY + [("20.3%", .98)])
    selected, receipt = select_line_orientation(classified, upright)
    assert [row["text"] for row in selected][-1] == "20.3%"
    assert receipt == {"page_orientation": "upright", "lines_reread_upright": 1, "lines_recovered": 0}


def test_genuinely_rotated_page_keeps_classifier_reading_even_for_ambiguous_digits():
    classified = page([("Date: 9th April 2026", .98), ("Place: Gurugram", .99), ("6", .99)])
    upright = page([("970ट'udv 'प6 :}eा", .62), ("एuH परny :d", .55), ("9", .999)])
    selected, receipt = select_line_orientation(classified, upright)
    assert selected == classified
    assert receipt["page_orientation"] == "rotated"


def test_single_real_upside_down_line_on_upright_page_stays_rotated():
    classified = page(BODY + [("Certified true copy", .96)])
    upright = page(BODY + [("hdoo ant paiinao", .61)])
    selected, receipt = select_line_orientation(classified, upright)
    assert selected[-1]["text"] == "Certified true copy"
    assert receipt["lines_reread_upright"] == 0


def test_small_confidence_difference_does_not_change_a_line():
    classified = page(BODY + [("Rs. 4.86", .90)])
    upright = page(BODY + [("Rs. 4.36", .92)])
    assert select_line_orientation(classified, upright)[0][-1]["text"] == "Rs. 4.86"


def test_confident_line_dropped_after_a_wrong_flip_is_recovered():
    extra = line("भाग I—खण्ड 3", .95, .5)
    selected, receipt = select_line_orientation(page(BODY), page(BODY) + [extra])
    assert selected[-1]["text"] == extra["text"] and receipt["lines_recovered"] == 1


def test_weak_unmatched_upright_line_is_not_added():
    selected, receipt = select_line_orientation(page(BODY), page(BODY) + [line("speck", .6, .5)])
    assert len(selected) == 2 and receipt["lines_recovered"] == 0


def test_confident_page_needs_no_second_read(monkeypatch):
    calls = []
    def fake(_image, _model="en", *, use_angle_classifier=None, cpu_threads=2):
        calls.append(use_angle_classifier)
        return page(BODY), 5
    monkeypatch.setattr(ocr_module, "_rapidocr_lines", fake)
    lines, _, receipt = ocr_module._rapidocr_lines_by_evidence(Image.new("RGB", (9, 9)), "en")
    assert calls == [None] and receipt["page_orientation"] == "not_reread"
    assert [row["text"] for row in lines] == [text for text, _ in BODY]


def test_weak_line_triggers_one_upright_read(monkeypatch):
    calls = []
    def fake(_image, _model="en", *, use_angle_classifier=None, cpu_threads=2):
        calls.append(use_angle_classifier)
        return page(BODY + [("%E'O2", .74)] if use_angle_classifier is None else BODY + [("20.3%", .98)]), 5
    monkeypatch.setattr(ocr_module, "_rapidocr_lines", fake)
    lines, elapsed, receipt = ocr_module._rapidocr_lines_by_evidence(Image.new("RGB", (9, 9)), "en")
    assert calls == [None, False] and lines[-1]["text"] == "20.3%" and elapsed == 10


@pytest.mark.parametrize("degrees", [0, 180])
def test_real_engine_reads_upright_and_rotated_pages(degrees):
    pymupdf = pytest.importorskip("pymupdf")
    pytest.importorskip("rapidocr")
    document = pymupdf.open()
    sheet = document.new_page(width=420, height=300)
    rows = ["Petition No. 415 of 2024 was heard", "The approved tariff is Rs. 4.86 per unit",
            "Order dated 24 March 2026 by the Commission"]
    for n, row in enumerate(rows):
        sheet.insert_text((30, 70 + n * 45), row, fontsize=15)
    pixels = sheet.get_pixmap(dpi=200)
    image = Image.frombytes("RGB", (pixels.width, pixels.height), pixels.samples).rotate(degrees, expand=True)
    document.close()
    lines, _, _ = ocr_module._rapidocr_lines_by_evidence(image, "en")
    text = " ".join(row["text"] for row in lines)
    assert "415" in text and "4.86" in text and "2026" in text
