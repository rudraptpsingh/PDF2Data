import concurrent.futures as cf
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image, ImageDraw

from local_vector_batch import ocr_batch, ocr_readings
from local_vector_batch.ocr import LocalOCR

GOOD = "<PAGE><BLOCK>text[100, 50, 900, 80]<FORK>Order dated 12.03.2026"


def serve(reply=lambda number: (GOOD, "stop"), delay=0.0):
    state = {"calls": 0, "active": 0, "peak": 0}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            with lock:
                state["calls"] += 1
                number = state["calls"]
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(delay)
            with lock:
                state["active"] -= 1
            answer = reply(number)
            if isinstance(answer, int):
                self.send_response(answer)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            text, finish = answer
            for payload in ({"choices": [{"delta": {"content": text}}]}, {"choices": [{"delta": {}, "finish_reason": finish}]}):
                self.wfile.write(b"data: " + json.dumps(payload).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


def scanned_pdf(folder, name="scan", pages=3):
    images = []
    for number in range(pages):
        image = Image.new("RGB", (620, 800), "white")
        ImageDraw.Draw(image).text((60, 60), f"Scanned page {number + 1}", fill="black")
        images.append(image)
    path = folder / f"{name}.pdf"
    images[0].save(path, save_all=True, append_images=images[1:], resolution=72)
    return path


def setup(tmp_path, server, jobs, **extra):
    config = tmp_path / "server.json"
    config.write_text(json.dumps({"url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                                  "model": "stand-in", "timeout_seconds": 10, "render_dpi": 72, **extra}))
    path = tmp_path / "jobs.jsonl"
    path.write_text("".join(json.dumps(job) + "\n" for job in jobs))
    return path, config


def run(jobs, config, out, **options):
    return ocr_batch.run_batch(jobs, out, config, concurrency=options.pop("concurrency", 2), render_workers=1,
                               retry_seconds=0, **options)


class InlineFallback:
    """The stubbed recognizer cannot cross into a spawned process."""

    def __init__(self, engine, language, workers):
        self.engine, self.language = engine, language

    def submit(self, source, number):
        future = cf.Future()
        try:
            future.set_result(ocr_batch._fallback_task(source, number, self.engine, self.language))
        except Exception as error:
            future.set_exception(error)
        return future

    def close(self):
        ocr_batch._recognizer = None


@pytest.fixture
def local_reader(monkeypatch):
    calls = []
    monkeypatch.setattr(ocr_batch, "_Fallback", InlineFallback)

    def recognize(self, page, page_number=None):
        calls.append(page.page_number)
        return {"engine": "rapidocr", "text": "local reading", "render_dpi": 180, "mean_confidence": .9,
                "lines": [{"text": "local reading", "confidence": .9, "bbox": [.1, .1, .5, .2], "words": []}]}
    monkeypatch.setattr(LocalOCR, "recognize", recognize)
    monkeypatch.setattr(LocalOCR, "identity", lambda self: {"engine": "rapidocr"})
    return calls


def rows(path):
    head, *body = [json.loads(line) for line in path.read_text().splitlines()]
    return head, {row["page"]: row["result"] for row in body}


def test_output_loads_as_ordinary_readings_without_the_local_recognizer(tmp_path, local_reader):
    server, state = serve()
    pdf = scanned_pdf(tmp_path)
    jobs, config = setup(tmp_path, server, [{"input": str(pdf), "pages": [1, 3]}])
    try:
        summary = run(jobs, config, tmp_path / "out")
    finally:
        server.shutdown()
    assert summary["status"] == "complete" and summary["pages_read"] == 2 and state["calls"] == 2 and local_reader == []
    path = tmp_path / "out" / "scan" / "readings.jsonl"
    head, body = rows(path)
    assert (head["first"], head["last"], head["schema"]) == (1, 3, ocr_readings.SCHEMA) and sorted(body) == [1, 3]
    assert "127.0.0.1" not in path.read_text()
    loaded, _ = ocr_readings.load([tmp_path / "out" / "scan"], head["source_pdf_sha256"], LocalOCR("rapidocr", "eng"))
    assert sorted(loaded) == [1, 3] and not (tmp_path / "out" / "scan" / "readings.journal").exists()


def test_keeps_the_target_requests_in_flight(tmp_path, local_reader):
    server, state = serve(delay=.25)
    pdf = scanned_pdf(tmp_path, pages=8)
    jobs, config = setup(tmp_path, server, [{"input": str(pdf), "pages": list(range(1, 9))}])
    try:
        summary = run(jobs, config, tmp_path / "out", concurrency=4)
    finally:
        server.shutdown()
    assert summary["status"] == "complete" and state["peak"] == 4


def test_a_finished_run_makes_no_new_requests(tmp_path, local_reader):
    server, state = serve()
    pdf = scanned_pdf(tmp_path)
    jobs, config = setup(tmp_path, server, [{"input": str(pdf), "pages": [1, 2, 3]}])
    try:
        run(jobs, config, tmp_path / "out")
        before = (tmp_path / "out" / "scan" / "readings.jsonl").read_bytes()
        summary = run(jobs, config, tmp_path / "out")
    finally:
        server.shutdown()
    assert state["calls"] == 3 and summary["pages_read"] == 0 and summary["status"] == "complete"
    assert (tmp_path / "out" / "scan" / "readings.jsonl").read_bytes() == before


def test_resume_reads_only_what_a_crash_left_and_survives_a_torn_line(tmp_path, local_reader):
    server, state = serve()
    pdf = scanned_pdf(tmp_path)
    jobs, config = setup(tmp_path, server, [{"input": str(pdf), "pages": [1, 2, 3]}])
    try:
        run(jobs, config, tmp_path / "out")
        folder = tmp_path / "out" / "scan"
        head, body = rows(folder / "readings.jsonl")
        (folder / "readings.jsonl").unlink()
        (folder / "receipt.json").unlink()
        (folder / "readings.journal").write_text(json.dumps(head) + "\n" + json.dumps({"page": 2, "result": body[2]}) +
                                                 "\n" + '{"page": 3, "res')
        state["calls"] = 0
        summary = run(jobs, config, tmp_path / "out")
    finally:
        server.shutdown()
    assert state["calls"] == 2 and summary["status"] == "complete"
    assert sorted(rows(folder / "readings.jsonl")[1]) == [1, 2, 3]


def test_an_unusable_reply_falls_back_once_and_is_recorded(tmp_path, local_reader):
    server, state = serve(lambda number: ("no blocks", "stop") if number == 1 else (GOOD, "stop"))
    pdf = scanned_pdf(tmp_path)
    jobs, config = setup(tmp_path, server, [{"input": str(pdf), "pages": [1, 2, 3]}])
    try:
        summary = run(jobs, config, tmp_path / "out", concurrency=1)
    finally:
        server.shutdown()
    folder = tmp_path / "out" / "scan"
    receipt = json.loads((folder / "receipt.json").read_text())
    assert state["calls"] == 3 and len(local_reader) == 1 and summary["pages_fallback_local"] == 1
    assert receipt["flags"]["fallback_local"] == 1 and receipt["pages_fallback_local"][0]["page"] == 1
    assert rows(folder / "readings.jsonl")[1][1]["ocr_server"]["status"] == "fallback_local"


def test_a_transient_server_error_is_retried_without_fallback(tmp_path, local_reader):
    server, state = serve(lambda number: 503 if number == 1 else (GOOD, "stop"))
    pdf = scanned_pdf(tmp_path, pages=1)
    jobs, config = setup(tmp_path, server, [{"input": str(pdf), "pages": [1]}])
    try:
        summary = run(jobs, config, tmp_path / "out", concurrency=1)
    finally:
        server.shutdown()
    assert state["calls"] == 2 and summary["pages_fallback_local"] == 0 and local_reader == []


def test_a_reading_cut_off_under_load_is_retried_before_falling_back(tmp_path, local_reader):
    server, state = serve(lambda number: ("<BLOCK>text[1, 1, 9, 9]<FORK>cut", "length") if number == 1 else (GOOD, "stop"))
    pdf = scanned_pdf(tmp_path, pages=1)
    jobs, config = setup(tmp_path, server, [{"input": str(pdf), "pages": [1]}])
    try:
        summary = run(jobs, config, tmp_path / "out", concurrency=1)
    finally:
        server.shutdown()
    assert state["calls"] == 2 and summary["pages_fallback_local"] == 0 and local_reader == []


def test_a_slow_fallback_does_not_hold_a_request_slot(tmp_path, local_reader, monkeypatch):
    release = threading.Event()

    class HeldFallback(InlineFallback):
        def submit(self, source, number):
            future = cf.Future()
            def finish():
                release.wait(20)
                future.set_result(ocr_batch._fallback_task(source, number, self.engine, self.language))
            threading.Thread(target=finish, daemon=True).start()
            return future
    monkeypatch.setattr(ocr_batch, "_Fallback", HeldFallback)

    def reply(number):
        if number == 1:
            return ("no blocks", "stop")
        if number == 3:
            release.set()  # reached only if page 3 was sent while page 1 was still reading locally
        return (GOOD, "stop")
    server, state = serve(reply)
    pdf = scanned_pdf(tmp_path)
    jobs, config = setup(tmp_path, server, [{"input": str(pdf), "pages": [1, 2, 3]}])
    try:
        summary = run(jobs, config, tmp_path / "out", concurrency=1)
    finally:
        server.shutdown()
    assert summary["status"] == "complete" and state["calls"] == 3 and summary["pages_fallback_local"] == 1
    assert release.is_set()


def test_a_dead_server_stops_the_run_and_the_next_run_finishes(tmp_path, local_reader):
    server, state = serve(lambda number: 500)
    pdf = scanned_pdf(tmp_path, pages=6)
    jobs, config = setup(tmp_path, server, [{"input": str(pdf), "pages": list(range(1, 7))}],
                         max_consecutive_failures=2)
    try:
        summary = run(jobs, config, tmp_path / "out", concurrency=1, retries=0)
    finally:
        server.shutdown()
    assert summary["status"] == "stopped" and summary["stop_reason"] == "server_unavailable"
    assert len(local_reader) == 1 and state["calls"] == 2
    receipt = json.loads((tmp_path / "out" / "scan" / "receipt.json").read_text())
    assert receipt["status"] == "partial" and len(receipt["pages_unread"]) == 5

    healthy, _ = serve()
    jobs, config = setup(tmp_path, healthy, [{"input": str(pdf), "pages": list(range(1, 7))}],
                         max_consecutive_failures=2)
    config_data = json.loads(config.read_text())
    config_data["url"] = f"http://127.0.0.1:{healthy.server_port}/v1/chat/completions"
    config.write_text(json.dumps(config_data))
    try:
        again = run(jobs, config, tmp_path / "out")
    finally:
        healthy.shutdown()
    assert again["status"] == "complete" and again["pages_read"] == 5
    assert sorted(rows(tmp_path / "out" / "scan" / "readings.jsonl")[1]) == [1, 2, 3, 4, 5, 6]


def test_pages_in_an_existing_file_are_not_read_or_written_twice(tmp_path, local_reader):
    server, state = serve()
    pdf = scanned_pdf(tmp_path)
    jobs, config = setup(tmp_path, server, [{"input": str(pdf), "pages": [1, 2, 3]}])
    folder = tmp_path / "out" / "scan"
    folder.mkdir(parents=True)
    try:
        ocr_readings.read_pages(pdf, 1, 2, folder / "00001-00002.jsonl", server_config=config)
        state["calls"] = 0
        summary = run(jobs, config, tmp_path / "out")
    finally:
        server.shutdown()
    assert state["calls"] == 1 and summary["status"] == "complete"
    head = rows(folder / "readings.jsonl")[0]
    loaded, _ = ocr_readings.load([folder], head["source_pdf_sha256"], LocalOCR("rapidocr", "eng"))
    assert sorted(loaded) == [1, 2, 3]


def test_a_bad_document_does_not_stop_the_others(tmp_path, local_reader):
    server, _ = serve()
    good = scanned_pdf(tmp_path, "good", pages=1)
    short = scanned_pdf(tmp_path, "short", pages=1)
    jobs, config = setup(tmp_path, server, [{"input": str(short), "pages": [9]}, {"input": str(good), "pages": [1]}])
    try:
        summary = run(jobs, config, tmp_path / "out")
    finally:
        server.shutdown()
    assert summary["status"] == "partial" and summary["documents_complete"] == 1
    assert summary["documents_failed"][0]["document"] == "short"


@pytest.mark.parametrize("line", ['{"pages": [1]}', '{"input": "a.pdf", "pages": []}', '{"input": "a.pdf", "pages": [0]}',
                                  '{"input": "a.pdf", "pages": [1], "document": "../evil"}'])
def test_bad_job_lines_are_refused(tmp_path, line):
    path = tmp_path / "jobs.jsonl"
    path.write_text(line + "\n")
    with pytest.raises(ValueError):
        ocr_batch.load_jobs(path)
