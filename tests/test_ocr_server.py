import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image, ImageDraw

from local_vector_batch import ocr_readings, ocr_server
from local_vector_batch import ocr as ocr_module
from local_vector_batch.ocr import LocalOCR
from local_vector_batch.ocr_server import ServerReadError, parse_blocks

GOOD = ("<PAGE><BLOCK>header[100, 50, 900, 80]<FORK>Order dated 12.03.2026\n"
        "<BLOCK>table[100, 100, 900, 400]<FORK><table><tr><td>Tariff &lt;5 MW</td><td>₹2.49</td></tr></table>\n"
        "<BLOCK>text<LEVEL1>[100, 450, 900, 500]<FORK>Capacity < 5 MW and > 3 MW")


def serve(replies):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            reply = replies[min(len(calls) - 1, len(replies) - 1)]
            if reply == 500:
                self.send_response(500)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            text, finish = reply
            for payload in ({"choices": [{"delta": {"content": text}}]}, {"choices": [{"delta": {}, "finish_reason": finish}]}):
                self.wfile.write(b"data: " + json.dumps(payload).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, calls


def scanned_pdf(tmp_path, pages=2):
    images = []
    for number in range(pages):
        image = Image.new("RGB", (620, 800), "white")
        ImageDraw.Draw(image).text((60, 60), f"Scanned page {number + 1}", fill="black")
        images.append(image)
    path = tmp_path / "scan.pdf"
    images[0].save(path, save_all=True, append_images=images[1:], resolution=72)
    return path


def config(tmp_path, server, **extra):
    path = tmp_path / "server.json"
    path.write_text(json.dumps({"url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                                "model": "stand-in", "timeout_seconds": 10, **extra}))
    return path


@pytest.fixture
def local_reader(monkeypatch):
    def recognize(self, page, page_number=None):
        return {"engine": "rapidocr", "text": "local reading", "render_dpi": 180, "mean_confidence": .9,
                "lines": [{"text": "local reading", "confidence": .9, "bbox": [.1, .1, .5, .2], "words": []}]}
    monkeypatch.setattr(LocalOCR, "recognize", recognize)
    monkeypatch.setattr(LocalOCR, "identity", lambda self: {"engine": "rapidocr"})


def rows(path):
    head, *body = [json.loads(line) for line in path.read_text().splitlines()]
    return head, {row["page"]: row["result"] for row in body}


def test_blocks_keep_printed_comparisons_and_table_values():
    lines = parse_blocks(GOOD)
    assert [line["text"] for line in lines] == ["Order dated 12.03.2026", "Tariff <5 MW | ₹2.49", "Capacity < 5 MW and > 3 MW"]
    assert lines[1]["bbox"] == [.1, .1, .9, .4] and lines[1]["block_kind"] == "table" and lines[0]["confidence"] == 0


@pytest.mark.parametrize("raw", ["plain text", "<BLOCK>text[5, 5, 2, 9]<FORK>bad box", "<BLOCK>image[1, 1, 9, 9]<FORK>"])
def test_unusable_replies_are_refused(raw):
    with pytest.raises(ServerReadError):
        parse_blocks(raw)


def test_a_row_of_many_empty_cells_parses_at_once():
    cells = "<td></td>" * 400
    raw = f"<BLOCK>table[100, 100, 900, 400]<FORK><table><tr><td>Total</td>{cells}<td>₹2.49</td>{cells}</tr></table>"
    started = time.monotonic()
    lines = parse_blocks(raw)
    assert time.monotonic() - started < 1
    assert lines[0]["text"].startswith("Total") and lines[0]["text"].endswith("₹2.49")


def test_server_reading_has_every_local_key_and_loads_for_the_local_run(tmp_path, local_reader):
    server, calls = serve([(GOOD, "stop")])
    try:
        out = tmp_path / "r.jsonl"
        result = ocr_readings.read_pages(scanned_pdf(tmp_path), 1, 2, out, server_config=config(tmp_path, server))
    finally:
        server.shutdown()
    assert result["ocr_server"]["pages_read"] == 2 and result["ocr_server"]["pages_fallback_local"] == []
    head, body = rows(out)
    assert "127.0.0.1" not in json.dumps(head) and calls[0]["stream"] is True
    assert ocr_readings.RESULT_KEYS <= body[1].keys() and body[1]["engine"] == "sglang"
    assert body[1]["ocr_server"]["confidence_basis"] == "not_reported" and body[1]["mean_confidence"] == 0
    loaded, _ = ocr_readings.load([out], result["source_pdf_sha256"], LocalOCR("rapidocr", "eng"))
    assert sorted(loaded) == [1, 2]


@pytest.mark.parametrize("reply", [500, ("<BLOCK>text[1, 1, 9, 9]<FORK>cut", "length"), ("no blocks", "stop")])
def test_a_failed_page_falls_back_to_local_ocr_and_is_recorded(tmp_path, local_reader, reply):
    server, _ = serve([reply, (GOOD, "stop")])
    try:
        out = tmp_path / "r.jsonl"
        result = ocr_readings.read_pages(scanned_pdf(tmp_path), 1, 2, out, server_config=config(tmp_path, server))
    finally:
        server.shutdown()
    _, body = rows(out)
    assert body[1]["engine"] == "rapidocr" and body[1]["ocr_server"]["status"] == "fallback_local"
    assert body[2]["engine"] == "sglang" and [item["page"] for item in result["ocr_server"]["pages_fallback_local"]] == [1]
    assert result["pages_failed"] == []


def test_a_dead_server_stops_being_called_and_every_page_still_reads(tmp_path, local_reader):
    server, calls = serve([500])
    try:
        out = tmp_path / "r.jsonl"
        result = ocr_readings.read_pages(scanned_pdf(tmp_path, 3), 1, 3, out,
                                         server_config=config(tmp_path, server, max_consecutive_failures=2))
    finally:
        server.shutdown()
    assert len(calls) == 2 and result["pages_read"] == 3 and len(result["ocr_server"]["pages_fallback_local"]) == 3


def test_digital_page_is_not_sent_to_the_server(tmp_path, local_reader):
    from test_legal_l1 import source_fixture
    server, calls = serve([(GOOD, "stop")])
    try:
        source = source_fixture(tmp_path)["path"]
        ocr_readings.read_pages(source, 1, 1, tmp_path / "r.jsonl", server_config=config(tmp_path, server))
    finally:
        server.shutdown()
    assert calls == []


def test_config_refuses_a_missing_url_and_overriding_the_request(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"model": "m"}))
    with pytest.raises(ValueError):
        ocr_server.load_config(path)
    path.write_text(json.dumps({"url": "http://x/v1", "model": "m", "extra_body": {"messages": []}}))
    with pytest.raises(ValueError):
        ocr_server.load_config(path)
