import io

import pytest

pdfplumber = pytest.importorskip("pdfplumber")
pymupdf = pytest.importorskip("pymupdf")
Image = pytest.importorskip("PIL.Image")

from local_vector_batch.ocr import LocalOCR
from local_vector_batch.pdf_ingest import extract_pdf
from local_vector_batch.scan_text_layer import hidden_text_layer_evidence

BODY = ["Petition No.4t5/MP /2024 was heard on 24 March 2026 by the Commission.",
        "70. Considering the submissions mode by the leorned counsel for parties,",
        "the tariff of Rs. 4.86 per unit is allowed for the control period."]
READ = ["Petition No. 415/MP/2024 was heard on 24 March 2026 by the Commission.",
        "10. Considering the submissions made by the learned counsel for parties,",
        "the tariff of Rs. 4.86 per unit is allowed for the control period."]


def _png(width=120, height=160, shade=235):
    stream = io.BytesIO()
    Image.new("RGB", (width, height), (shade, shade, shade)).save(stream, "PNG")
    return stream.getvalue()


def _write(page, *, render_mode=0, top=120):
    for offset, line in enumerate(BODY):
        page.insert_text((60, top + offset * 18), line, fontsize=9, render_mode=render_mode)


def _pdf(path, build, rotation=0):
    document = pymupdf.open()
    page = document.new_page(width=595, height=842)
    build(page)
    if rotation:
        page.set_rotation(rotation)
    document.save(path)
    document.close()
    return path


def _scan(page):
    page.insert_image(page.rect, stream=_png(), keep_proportion=False)
    _write(page, render_mode=3)


def _evidence(path):
    with pdfplumber.open(path) as pdf:
        return hidden_text_layer_evidence(pdf.pages[0])


def _reading(lines, confidence=.95):
    rows = [{"text": line, "confidence": confidence, "bbox": [.1, .1 + n * .03, .9, .12 + n * .03], "words": []}
            for n, line in enumerate(lines)]
    return {"engine": "rapidocr", "text": "\n".join(lines), "lines": rows, "mean_confidence": confidence,
            "render_dpi": 180, "recognition_languages": ["en"]}


def _extract(tmp_path, source, monkeypatch, reading, ocr="rapidocr"):
    calls = []
    def recognize(_self, _page, *_args):
        calls.append(1)
        return reading
    monkeypatch.setattr(LocalOCR, "recognize", recognize)
    if ocr == "rapidocr":
        pytest.importorskip("rapidocr")
    extract_pdf(source, tmp_path / "out", ocr=ocr)
    import json
    row = json.loads((tmp_path / "out" / "pages.jsonl").read_text().splitlines()[0])
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    return row, {item["kind"] for item in report["issues"]}, calls


def test_invisible_layer_over_full_page_raster_is_untrusted(tmp_path):
    evidence = _evidence(_pdf(tmp_path / "scan.pdf", _scan))
    assert evidence["untrusted"] is True
    assert evidence["invisible_share"] == 1
    assert evidence["raster_page_fraction"] >= .99


def test_rotated_scan_is_untrusted(tmp_path):
    assert _evidence(_pdf(tmp_path / "rotated.pdf", _scan, rotation=90))["untrusted"] is True


def test_scan_stored_as_image_strips_is_untrusted(tmp_path):
    def strips(page):
        for n in range(4):
            page.insert_image(pymupdf.Rect(0, n * 210.5, 595, (n + 1) * 210.5), stream=_png(120, 40))
        _write(page, render_mode=3)
    assert _evidence(_pdf(tmp_path / "strips.pdf", strips))["untrusted"] is True


def test_digital_page_with_large_logo_stays_trusted(tmp_path):
    def logo(page):
        page.insert_image(pymupdf.Rect(100, 200, 500, 640), stream=_png())
        _write(page)
    evidence = _evidence(_pdf(tmp_path / "logo.pdf", logo))
    assert evidence["untrusted"] is False
    assert evidence["invisible_share"] == 0


def test_digital_page_with_full_background_and_visible_text_stays_trusted(tmp_path):
    def background(page):
        page.insert_image(page.rect, stream=_png(), keep_proportion=False)
        _write(page)
    evidence = _evidence(_pdf(tmp_path / "background.pdf", background))
    assert evidence["untrusted"] is False
    assert evidence["raster_page_fraction"] >= .99


def test_small_hidden_label_on_visible_page_over_background_stays_trusted(tmp_path):
    def mixed(page):
        page.insert_image(page.rect, stream=_png(), keep_proportion=False)
        _write(page)
        page.insert_text((60, 700), "alt", fontsize=6, render_mode=3)
    assert _evidence(_pdf(tmp_path / "mixed.pdf", mixed))["untrusted"] is False


def test_hidden_text_over_partial_image_is_not_a_scan(tmp_path):
    def partial(page):
        page.insert_image(pymupdf.Rect(100, 100, 400, 400), stream=_png())
        _write(page, render_mode=3)
    assert _evidence(_pdf(tmp_path / "partial.pdf", partial))["untrusted"] is False


def test_scan_page_is_read_by_ocr_and_keeps_layer_as_evidence(tmp_path, monkeypatch):
    source = _pdf(tmp_path / "scan.pdf", _scan)
    row, kinds, calls = _extract(tmp_path, source, monkeypatch, _reading(READ))
    assert calls and row["method"] == "rapidocr"
    assert "Petition No. 415/MP/2024" in row["text"]
    assert "4t5" in row["native_text"]
    assert row["text_layer"]["untrusted"] is True
    assert "hidden_text_layer_replaced_by_ocr" in kinds
    assert row["status"] == "review_required"


def test_upright_read_replaces_reading_with_a_flipped_line(tmp_path, monkeypatch):
    source = _pdf(tmp_path / "scan.pdf", _scan)
    flipped = _reading([READ[0], READ[1], "tinu rep 68.4 .sR fo ffirat eht"])
    monkeypatch.setattr(LocalOCR, "recognize_upright", lambda _self, _page: _reading(READ))
    row, _, _ = _extract(tmp_path, source, monkeypatch, flipped)
    assert row["text"] == "\n".join(READ)


def test_upright_read_is_not_used_when_it_recovers_less(tmp_path, monkeypatch):
    source = _pdf(tmp_path / "scan.pdf", _scan)
    monkeypatch.setattr(LocalOCR, "recognize_upright", lambda _self, _page: _reading(READ[:2]))
    row, _, _ = _extract(tmp_path, source, monkeypatch, _reading(READ))
    assert row["text"] == "\n".join(READ)


def test_explicit_angle_option_does_not_leak_into_the_cached_reader(monkeypatch):
    from local_vector_batch import ocr as ocr_module

    class Result:
        boxes = txts = scores = None

    class Reader:
        use_cls = True
        seen = []
        def update_params(self, **values):
            self.use_cls = values["use_cls"]
        def __call__(self, _image, *, return_word_box, use_cls=None):
            if use_cls is not None:
                self.use_cls = use_cls
            self.seen.append(self.use_cls)
            return Result()

    reader = Reader()
    monkeypatch.setattr(ocr_module, "_rapidocr_reader", lambda _model: reader)
    image = Image.new("RGB", (10, 10))
    ocr_module._rapidocr_lines(image, use_angle_classifier=False)
    ocr_module._rapidocr_lines(image)
    assert reader.seen == [False, True]


def test_partial_ocr_does_not_replace_hidden_layer(tmp_path, monkeypatch):
    source = _pdf(tmp_path / "scan.pdf", _scan)
    row, kinds, _ = _extract(tmp_path, source, monkeypatch, _reading(READ[:1]))
    assert row["method"] == "pdf_text" and "4t5" in row["text"]
    assert "hidden_text_layer_unverified" in kinds
    assert row["status"] == "review_required"


def test_low_confidence_ocr_does_not_replace_hidden_layer(tmp_path, monkeypatch):
    source = _pdf(tmp_path / "scan.pdf", _scan)
    row, kinds, _ = _extract(tmp_path, source, monkeypatch, _reading(READ, confidence=.5))
    assert row["method"] == "pdf_text"
    assert "hidden_text_layer_unverified" in kinds


def test_ocr_off_holds_hidden_layer_for_review(tmp_path, monkeypatch):
    source = _pdf(tmp_path / "scan.pdf", _scan)
    row, kinds, calls = _extract(tmp_path, source, monkeypatch, None, ocr="off")
    assert row["method"] == "pdf_text" and row["status"] == "review_required"
    assert "hidden_text_layer_unverified" in kinds


def test_digital_background_page_never_invokes_ocr(tmp_path, monkeypatch):
    def background(page):
        page.insert_image(page.rect, stream=_png(), keep_proportion=False)
        _write(page)
    row, kinds, calls = _extract(tmp_path, _pdf(tmp_path / "bg.pdf", background), monkeypatch, _reading(READ))
    assert not calls and row["method"] == "pdf_text"
    assert not kinds & {"hidden_text_layer_replaced_by_ocr", "hidden_text_layer_unverified"}
