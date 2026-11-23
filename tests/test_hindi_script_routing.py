import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from local_vector_batch import ocr as ocr_module
from local_vector_batch.ocr import LocalOCR
from local_vector_batch.ocr_script_routing import devanagari_candidates, merge_script_readings
from local_vector_batch.text_script import legacy_devanagari_route, native_font_script_evidence


def line(text, box, confidence=.95):
    return {"text": text, "confidence": confidence, "bbox": list(box), "baseline_slope": 0.0, "words": []}


def page_image(headline=True):
    image = Image.new("L", (1000, 400), 255)
    draw = ImageDraw.Draw(image)
    for word in range(4):
        left = 100 + word * 200
        if headline:
            draw.rectangle((left, 100, left + 160, 104), fill=0)
        for stem in range(left + 8, left + 160, 26):
            draw.rectangle((stem, 100 if headline else 106, stem + 4, 136), fill=0)
    return image


BOX = (.09, .23, .78, .36)


def test_headline_marks_a_devanagari_line():
    assert devanagari_candidates(page_image(True), [line("x", BOX)]) == [0]


def test_latin_shapes_without_headline_are_not_candidates():
    assert devanagari_candidates(page_image(False), [line("Illinois", BOX)]) == []


def test_underline_below_text_is_not_a_headline():
    image = page_image(False)
    ImageDraw.Draw(image).rectangle((100, 133, 860, 136), fill=0)
    assert devanagari_candidates(image, [line("Underlined heading", BOX)]) == []


def test_merge_keeps_each_script_from_its_own_model():
    english = [line("The Gazette of India", (.1, .1, .5, .15)), line("phnp xq", (.1, .2, .5, .25))]
    hindi = [line("The Gazette of Jrdia", (.1, .1, .5, .15)), line("भारत का राजपत्र", (.1, .2, .5, .25))]
    merged, stats = merge_script_readings(english, hindi)
    assert [item["text"] for item in merged] == ["The Gazette of India", "भारत का राजपत्र"]
    assert stats == {"latin_lines": 1, "devanagari_lines": 1}


def test_merge_keeps_an_english_line_the_hindi_pass_did_not_detect():
    merged, _ = merge_script_readings([line("Order No. 12", (.1, .5, .4, .55))], [line("आदेश", (.1, .1, .3, .15))])
    assert {item["text"] for item in merged} == {"Order No. 12", "आदेश"}


class FakePage:
    width, height = 500, 200

    def __init__(self, image):
        self.image = image
        self.resolutions = []

    def to_image(self, resolution, antialias=True):
        self.resolutions.append(resolution)
        return type("Rendered", (), {"original": self.image.convert("RGB")})


def fake_reader(calls, by_model):
    def read(image, model="en", **_):
        calls.append(model)
        return [dict(item) for item in by_model[model]], 5
    return read


def test_english_page_never_runs_the_devanagari_model(monkeypatch):
    calls = []
    monkeypatch.setattr(ocr_module, "_rapidocr_lines", fake_reader(calls, {"en": [line("Order dated", BOX)], "devanagari": []}))
    with LocalOCR("rapidocr", "eng") as reader:
        result = reader.recognize(FakePage(page_image(False)))
    assert calls == ["en"]
    assert result["text"] == "Order dated" and result["recognition_model"] == "en_PP-OCRv5_rec_mobile"
    assert result["script_routing"]["state"] == "latin_only"


def test_eng_policy_reads_hindi_lines_with_the_devanagari_model(monkeypatch):
    calls = []
    page = FakePage(page_image(True))
    monkeypatch.setattr(ocr_module, "_rapidocr_lines", fake_reader(calls, {"en": [line("phnp", BOX)], "devanagari": [line("भारत सरकार", BOX)]}))
    monkeypatch.setattr(ocr_module, "_rapidocr_crop_texts", lambda crops, model, **_: ["भारत सरकार"] * len(crops))
    with LocalOCR("rapidocr", "eng") as reader:
        result = reader.recognize(page)
    assert calls == ["en", "devanagari"] and result["text"] == "भारत सरकार"
    assert page.resolutions[-1] >= 240
    assert result["script_routing"]["state"] == "routed" and "hi" in result["recognition_languages"]
    assert result["recognition_model"] == "en_PP-OCRv5_rec_mobile+devanagari_PP-OCRv5_rec_mobile"


def test_recognizer_identity_names_the_routing():
    with LocalOCR("rapidocr", "eng") as reader:
        assert reader.identity()["script_routing"] == "devanagari-headline.v2"


def glyphs(font, text):
    return [{"text": char, "fontname": font} for char in text]


POLICY = json.loads((Path(__file__).parents[1] / "src/local_vector_batch/quality_policy.json").read_text())


def test_legacy_fonts_route_to_ocr_and_stay_unverified():
    for font in ("ABCDEF+KrutiDev010Bold", "DevLys-010", "DevLys 010", "DV-TTYogesh,Bold", "DVB-TTSurekh"):
        chars = glyphs(font, "dsUæh; fo|qr fofu;ked vk;kxs")
        assert legacy_devanagari_route(chars, POLICY)["route"] is True, font
        assert native_font_script_evidence(chars, POLICY)["required_scripts"] == ["devanagari"], font


def test_unicode_decoded_text_in_a_legacy_font_is_not_routed():
    assert legacy_devanagari_route(glyphs("DevLys 010", "केंद्रीय विद्युत विनियामक आयोग" * 2), POLICY)["route"] is False


def test_a_few_stray_legacy_glyphs_do_not_force_ocr():
    chars = glyphs("KrutiDev010", "ab") + glyphs("Times New Roman", "An English order of the Commission" * 4)
    assert legacy_devanagari_route(chars, POLICY)["route"] is False


def test_english_font_never_routes():
    assert legacy_devanagari_route(glyphs("Times New Roman", "An English order" * 10), POLICY)["route"] is False


def test_detached_vowel_signs_mark_broken_native_hindi():
    from local_vector_batch.text_script import malformed_devanagari
    broken = "अनबु धं िीषचक दजै नक स ेप्रकाजित मत्रं ालय अजधसचू ना " * 3
    assert malformed_devanagari(broken)["route"] is True
    clean = "केंद्रीय विद्युत विनियामक आयोग की अधिसूचना दिनांक को प्रकाशित की गई " * 3
    assert malformed_devanagari(clean)["route"] is False
    assert malformed_devanagari("An English order with no Hindi")["route"] is False


def native(text, box):
    return {"text": text, "bbox": list(box)}


def test_splice_replaces_only_scrambled_hindi_lines():
    from local_vector_batch.ocr_script_routing import splice_devanagari_lines
    text = "No. 312] NEW DELHI\nजिद्यतु मत्रं ालय 2023\nअजधसचू ना 45"
    lines = [native("No. 312] NEW DELHI", (.1, .1, .6, .13)), native("जिद्यतु मत्रं ालय 2023", (.1, .2, .6, .23)),
             native("अजधसचू ना 45", (.1, .3, .6, .33))]
    reading = [line("No. 372] NEW DELHI", (.1, .1, .6, .13)), line("विद्युत मंत्रालय 2023", (.1, .2, .6, .23)),
               line("अधिसूचना 46", (.1, .3, .6, .33))]
    spliced, repairs = splice_devanagari_lines(text, lines, reading)
    assert spliced == "No. 312] NEW DELHI\nविद्युत मंत्रालय 2023\nअजधसचू ना 45"   # a changed number keeps the native line
    assert [item["replacement"] for item in repairs] == ["विद्युत मंत्रालय 2023"]


def test_splice_refuses_a_low_confidence_reading():
    from local_vector_batch.ocr_script_routing import splice_devanagari_lines
    text = "जिद्यतु मत्रं ालय"
    spliced, repairs = splice_devanagari_lines(text, [native(text, (.1, .2, .6, .23))],
                                               [line("विद्युत मंत्रालय", (.1, .2, .6, .23), .4)])
    assert spliced == text and repairs == []


def test_merge_keeps_a_bilingual_line_read_by_the_hindi_model():
    merged, _ = merge_script_readings([line("HT FRcT/ Government of India", (.1, .1, .6, .15))],
                                      [line("भारत सरकार/ Government of India", (.1, .1, .6, .15))])
    assert merged[0]["text"] == "भारत सरकार/ Government of India"


def test_bilingual_setting_keeps_its_single_devanagari_reading(monkeypatch):
    calls = []
    monkeypatch.setattr(ocr_module, "_rapidocr_lines", fake_reader(calls, {"en": [], "devanagari": [line("भारत 12", BOX)]}))
    with LocalOCR("rapidocr", "eng+hin") as reader:
        result = reader.recognize(FakePage(page_image(False)))
        assert "script_routing" not in reader.identity()
    assert calls == ["devanagari"] and result["recognition_model"] == "devanagari_PP-OCRv5_rec_mobile"


def test_uniform_line_crop_has_no_headline():
    from local_vector_batch.ocr_script_routing import has_headline
    assert has_headline(np.full((20, 200), 255, dtype=np.uint8)) is False
    assert has_headline(np.zeros((20, 200), dtype=np.uint8)) is False


def test_headline_lookalike_that_reads_latin_skips_the_second_page_pass(monkeypatch):
    calls = []
    monkeypatch.setattr(ocr_module, "_rapidocr_lines", fake_reader(calls, {"en": [line("Ruled heading", BOX)], "devanagari": []}))
    monkeypatch.setattr(ocr_module, "_rapidocr_crop_texts", lambda crops, model, **_: ["Ruled heading"] * len(crops))
    with LocalOCR("rapidocr", "eng") as reader:
        result = reader.recognize(FakePage(page_image(True)))
    assert calls == ["en"] and result["text"] == "Ruled heading"
    assert result["script_routing"]["state"] == "latin_only" and result["script_routing"]["headline_lines"] == 1


def test_crop_reading_restores_the_cached_readers_modes(monkeypatch):
    class Reader:
        use_det, use_cls, use_rec = True, True, True

        def update_params(self, **values):
            for key, value in values.items():
                setattr(self, key, value)

        def __call__(self, image, use_det, use_cls, use_rec):
            self.update_params(use_det=use_det, use_cls=use_cls, use_rec=use_rec)
            return type("Result", (), {"txts": ("भारत",)})

    reader = Reader()
    monkeypatch.setattr(ocr_module, "_rapidocr_reader", lambda *_: reader)
    crops = [Image.new("RGB", (40, 12), "white"), Image.new("RGB", (0, 12), "white")]
    assert ocr_module._rapidocr_crop_texts(crops, "devanagari") == ["भारत", ""]
    assert (reader.use_det, reader.use_cls, reader.use_rec) == (True, True, True)


def test_a_bilingual_masthead_line_confirms_devanagari():
    from local_vector_batch.ocr_script_routing import reads_devanagari
    assert reads_devanagari("भारत सरकार/ Government of India")
    assert not reads_devanagari("Government of India")
    assert not reads_devanagari("Ruled heading क")


def test_weak_masthead_takes_a_confident_devanagari_reading_and_strong_lines_stay(monkeypatch):
    lines = [line("php", (.1, .1, .2, .13), .56), line("Peak demand 247.29 GW", (.1, .2, .8, .23), .99)]
    monkeypatch.setattr(ocr_module, "_rapidocr_lines", fake_reader([], {"en": lines, "devanagari": []}))
    monkeypatch.setattr(ocr_module, "_rapidocr_crop_readings", lambda crops, model, **_: [("सत्यमेव जयते", .95)] * len(crops))
    recognizer = LocalOCR("rapidocr", "eng")
    image = Image.new("RGB", (400, 400), "white")
    read, _, routing, _ = recognizer._read_by_script(None, image, 180, {})
    assert [item["text"] for item in read] == ["सत्यमेव जयते", "Peak demand 247.29 GW"]
    assert routing["weak_lines_replaced"] == 1


def test_weak_line_keeps_its_reading_without_a_confident_devanagari_one():
    from local_vector_batch.ocr_script_routing import replace_weak_lines
    lines = [line("(2 Nov)", BOX, .6), line("abc", BOX, .6)]
    kept, replaced = replace_weak_lines(lines, [0, 1], [("भारत सरकार", .7), ("Latin text", .99)])
    assert replaced == 0 and [item["text"] for item in kept] == ["(2 Nov)", "abc"]


def test_script_routing_keeps_the_evidence_based_line_orientation(monkeypatch):
    receipt = {"page_orientation": "upright", "lines_reread_upright": 1, "lines_recovered": 0}
    monkeypatch.setattr(ocr_module, "_rapidocr_lines_by_evidence", lambda *_, **__: ([line("Order", BOX)], 1, receipt))
    recognizer = LocalOCR("rapidocr", "eng")
    _, _, _, orientation = recognizer._read_by_script(None, Image.new("RGB", (400, 400), "white"), 180, {})
    assert orientation == receipt
