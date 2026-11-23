"""Recognise a hidden OCR layer laid over a scanned page.

A PDF that draws its text invisibly (render mode 3 or 7) above a raster covering
the page shows the reader the image, not that text: the text is an earlier OCR
result. A logo, stamp or background under visibly drawn text is not such a page.
"""
from __future__ import annotations

MIN_INVISIBLE_SHARE = .9
MIN_RASTER_PAGE_FRACTION = .8
MIN_OCR_CONFIDENCE = .75
MIN_OCR_LAYER_RECALL = .8
_GRID = 100
_INVISIBLE_MODES = (3, 7)


def _raster_page_fraction(page) -> float:
    """Union of exposed image boxes, so strip-encoded scans count as one raster."""
    width, height = float(page.width), float(page.height)
    if width <= 0 or height <= 0:
        return 0.0
    left, top = float(page.bbox[0]), float(page.bbox[1])
    cells = set()
    for image in page.images or []:
        x0 = max(0, int((float(image["x0"]) - left) / width * _GRID))
        x1 = min(_GRID, int(round((float(image["x1"]) - left) / width * _GRID)))
        y0 = max(0, int((float(image["top"]) - top) / height * _GRID))
        y1 = min(_GRID, int(round((float(image["bottom"]) - top) / height * _GRID)))
        cells.update((x, y) for x in range(x0, x1) for y in range(y0, y1))
    return len(cells) / _GRID ** 2


def _character_modes(page) -> tuple[int, int]:
    import pypdfium2
    import pypdfium2.raw as pdfium

    pdf = page.pdf
    document = pypdfium2.PdfDocument(pdf.path if getattr(pdf, "path", None) else pdf.stream)
    try:
        source_page = document[page.page_number - 1]
        try:
            text_page = source_page.get_textpage()
            try:
                total = invisible = 0
                for index in range(pdfium.FPDFText_CountChars(text_page)):
                    code = pdfium.FPDFText_GetUnicode(text_page, index)
                    if code == 0 or chr(code).isspace():
                        continue
                    text_object = pdfium.FPDFText_GetTextObject(text_page, index)
                    if not text_object:
                        continue
                    total += 1
                    invisible += pdfium.FPDFTextObj_GetTextRenderMode(text_object) in _INVISIBLE_MODES
                return total, invisible
            finally:
                text_page.close()
        finally:
            source_page.close()
    finally:
        document.close()


def hidden_text_layer_evidence(page) -> dict:
    """Measure the page; `untrusted` needs both an invisible layer and a covering raster."""
    total, invisible = _character_modes(page)
    share = invisible / total if total else 0.0
    fraction = _raster_page_fraction(page)
    return {"method": "pdf_render_mode_and_raster_union", "text_chars": total, "invisible_chars": invisible,
            "invisible_share": round(share, 4), "raster_page_fraction": round(fraction, 4),
            "untrusted": bool(total and share >= MIN_INVISIBLE_SHARE and fraction >= MIN_RASTER_PAGE_FRACTION)}


def reading_closest_to_layer(recognizer, page, reading: dict | None, layer_text: str) -> dict | None:
    """Undo per-line 180-degree flips: keep the upright read if it recovers more of the layer."""
    from .pdf_ingest import independent_text_coverage

    if (not reading or reading.get("precomputed") or recognizer.engine != "rapidocr" or
            recognizer.use_angle_classifier is not None):
        return reading
    upright = recognizer.recognize_upright(page)
    if not upright or not upright.get("text", "").strip():
        return reading
    recall = lambda row: independent_text_coverage(row["text"], layer_text)["char_recall"] or 0
    return upright if recall(upright) > recall(reading) else reading


def ocr_can_replace_layer(reading: dict | None, layer_text: str) -> bool:
    """OCR must be confident and cover the layer, so a partial read cannot lose text."""
    from .pdf_ingest import independent_text_coverage, text_quality

    if not reading or not reading.get("text", "").strip():
        return False
    if reading.get("mean_confidence", 0) < MIN_OCR_CONFIDENCE or text_quality(reading["text"])["needs_ocr"]:
        return False
    recall = independent_text_coverage(reading["text"], layer_text)["char_recall"]
    return recall is not None and recall >= MIN_OCR_LAYER_RECALL
