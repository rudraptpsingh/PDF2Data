import time

from pypdf import PdfWriter

from local_vector_batch import pdf_batch
from local_vector_batch import pdf_ingest


def test_page_level_handler_cannot_absorb_the_document_deadline(tmp_path, monkeypatch):
    source = tmp_path / "a.pdf"
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.write(source)
    finished = []

    def extract(*_args, **_kwargs):
        try:
            time.sleep(5)
        except Exception:  # what extract_pdf does around each page's OCR
            pass
        finished.append(True)
        time.sleep(5)

    monkeypatch.setattr(pdf_ingest, "extract_pdf", extract)
    row = {"document_id": "a", "path": str(source)}
    started = time.monotonic()
    result = pdf_batch.extract_one(row, tmp_path / "out", resume=False, ocr="off", ocr_device="auto",
                                   ocr_language="eng", tables=False, document_timeout=.1)
    assert result["status"] == "retry_required" and not finished and time.monotonic() - started < 2
