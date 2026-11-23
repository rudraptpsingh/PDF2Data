"""Read many documents' hard pages through an OCR server in one long-running process.

A bounded CPU pool renders pages ahead while a fixed number of threads keep requests in flight, so the GPU never waits
for a process to start or a page to render. Each document gets `<output>/<document>/readings.jsonl`, the file
`read_pages` writes and `legal-l1 --ocr-readings` loads.

Beside it, `readings.journal` holds pages read so far (a run resumes from it) and `receipt.json` records the outcome,
including every local fallback. The local recognizer loads only when a page falls back. When the server stops
answering, the run stops with its work saved rather than reading the rest of the corpus on the CPU.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import multiprocessing
import os
import queue
import re
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path

from . import ocr_readings, ocr_server

RECEIPT_SCHEMA = "pdf2data.ocr-batch-receipt.v1"
READINGS = "readings.jsonl"
JOURNAL = "readings.journal"
RECEIPT = "receipt.json"
_DOCUMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_open_pdfs: OrderedDict = OrderedDict()


def load_jobs(path) -> list[dict]:
    """One JSON object per line: {"input": pdf path, "pages": [physical pages], "document": optional folder name}."""
    jobs, seen = [], set()
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or not row.get("input"):
            raise ValueError(f"job line {number} needs an input")
        pages = row.get("pages")
        if not isinstance(pages, list) or not pages or any(type(p) is not int or p < 1 for p in pages):
            raise ValueError(f"job line {number} needs physical pages")
        document = str(row.get("document") or Path(row["input"]).stem)
        if not _DOCUMENT.match(document):
            raise ValueError(f"job line {number} has an unsafe document name")
        if document in seen:
            raise ValueError(f"document appears twice: {document}")
        seen.add(document)
        jobs.append({"document": document, "input": str(row["input"]), "pages": sorted(set(pages))})
    return jobs


def _worker_setup() -> None:
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[name] = "1"


def _pdf(source: str):
    """Keep a few PDFs open per process: reopening a long PDF for every page is the cost this module removes."""
    from .pdf_ingest import _open_pdf_with_page_recovery
    if source in _open_pdfs:
        _open_pdfs.move_to_end(source)
        return _open_pdfs[source][1]
    while len(_open_pdfs) >= 3:
        context, _ = _open_pdfs.popitem(last=False)[1]
        context.__exit__(None, None, None)
    try:
        from pypdf import PdfReader
        secondary = PdfReader(source).pages
    except Exception:
        secondary = None
    context = _open_pdf_with_page_recovery(Path(source), secondary, [])
    pdf = context.__enter__()
    _open_pdfs[source] = (context, pdf)
    return pdf


def _inspect_task(source: str) -> dict:
    try:
        return {"sha256": ocr_readings._sha(Path(source)), "pages": len(_pdf(source).pages)}
    except Exception as error:
        return {"error": f"{type(error).__name__}: {str(error)[:160]}"}


def _render_task(source: str, number: int, server: dict, max_native_chars: int) -> dict:
    from .pdf_ingest import _release_page_after_use
    try:
        with _release_page_after_use(_pdf(source).pages[number - 1]) as page:
            if not ocr_readings.page_needs_reading(page, max_native_chars, check_hidden_layer=True):
                return {"skip": True}
            png, pixels = ocr_server.render_page(server, page)
            return {"png": png, "pixels": pixels}
    except Exception as error:
        return {"error": f"{type(error).__name__}: {str(error)[:160]}"}


class _Identity:
    """The recognizer binding `ocr_readings.load` checks, without building a recognizer."""

    def __init__(self, value: dict):
        self.value = value

    def identity(self) -> dict:
        return self.value


class _Document:
    def __init__(self, job: dict, root: Path):
        self.job, self.name, self.source = job, job["document"], job["input"]
        self.folder = root / self.name
        self.requested = job["pages"]
        self.lock = threading.Lock()
        self.head: dict | None = None
        self.rows: dict[int, dict] = {}
        self.skipped: set[int] = set()
        self.external: set[int] = set()
        self.failed: dict[int, str] = {}
        self.pending: set[int] = set()
        self.error: str | None = None
        self.resumed = False
        self.journal = None


def _atomic(path: Path, text: str) -> None:
    partial = path.with_name(path.name + ".partial")
    with partial.open("w", encoding="utf-8") as sink:
        sink.write(text)
        sink.flush()
        os.fsync(sink.fileno())
    partial.replace(path)


def _row(page: int, result: dict) -> str:
    return json.dumps({"page": page, "result": result}, ensure_ascii=False, sort_keys=True) + "\n"


def _binding(head: dict) -> dict:
    return {key: head.get(key) for key in ("schema", "source_pdf_sha256", "physical_pages", "max_native_chars",
                                           "recognizer", "ocr_server")}


def _read_journal(path: Path, head: dict) -> tuple[dict[int, dict], set[int]]:
    """Rows of a journal with this binding; a torn last line from a crash is dropped."""
    rows, skipped = {}, set()
    if not path.is_file():
        return rows, skipped
    lines = path.read_text(encoding="utf-8").splitlines()
    try:
        if not lines or _binding(json.loads(lines[0])) != _binding(head):
            return rows, skipped
    except ValueError:
        return rows, skipped
    for line in lines[1:]:
        try:
            row = json.loads(line)
        except ValueError:
            break
        if row.get("skipped"):
            skipped.add(row["page"])
        elif isinstance(row.get("result"), dict):
            rows[row["page"]] = row["result"]
    return rows, skipped


def _complete_receipt(doc: _Document) -> bool:
    try:
        receipt = json.loads((doc.folder / RECEIPT).read_text(encoding="utf-8"))
        output = doc.folder / READINGS
        return receipt.get("status") == "complete" and receipt.get("binding") == _binding(doc.head) and \
            set(doc.requested) <= set(receipt.get("pages_requested") or []) and \
            receipt.get("readings_sha256") == ocr_readings._sha(output)
    except (OSError, ValueError):
        return False


def _prepare(doc: _Document, inspected: dict, recognizer: dict, server_identity: dict, max_native_chars: int) -> None:
    if inspected.get("error"):
        doc.error = inspected["error"]
        return
    if doc.requested[-1] > inspected["pages"]:
        doc.error = f"page {doc.requested[-1]} is after the last physical page ({inspected['pages']})"
        return
    doc.head = {"schema": ocr_readings.SCHEMA, "source_pdf_sha256": inspected["sha256"],
                "physical_pages": inspected["pages"], "first": doc.requested[0], "last": doc.requested[-1],
                "max_native_chars": max_native_chars, "recognizer": recognizer, "ocr_server": server_identity}
    doc.folder.mkdir(parents=True, exist_ok=True)
    others = [path for path in ocr_readings.reading_files([doc.folder]) if path.name != READINGS]
    try:
        # Readings another command left here still count, and are never written twice: load refuses a repeated page.
        doc.external = set(ocr_readings.load(others, inspected["sha256"], _Identity(recognizer))[0]) if others else set()
    except ValueError as error:
        doc.error = str(error)[:200]
        return
    if _complete_receipt(doc):
        doc.resumed = True
        return
    output = doc.folder / READINGS
    if output.is_file():
        doc.rows, _ = _read_journal(output, doc.head)
    journal = doc.folder / JOURNAL
    rows, doc.skipped = _read_journal(journal, doc.head)
    doc.rows.update(rows)
    doc.resumed = bool(doc.rows or doc.skipped)
    doc.rows = {page: result for page, result in doc.rows.items() if page not in doc.external}
    doc.pending = set(doc.requested) - doc.external - set(doc.rows) - doc.skipped
    text = json.dumps(doc.head, sort_keys=True) + "\n" + "".join(_row(p, r) for p, r in sorted(doc.rows.items())) + \
        "".join(json.dumps({"page": p, "skipped": "native"}) + "\n" for p in sorted(doc.skipped))
    _atomic(journal, text)
    if doc.pending:
        doc.journal = journal.open("a", encoding="utf-8")


def _finish(doc: _Document) -> dict:
    """Write what this document has. The readings file is replaced whole; failed pages stay open for the next run."""
    if doc.journal:
        doc.journal.close()
        doc.journal = None
    pages = sorted(doc.rows)
    head = {**doc.head, "first": min([doc.head["first"], *pages]), "last": max([doc.head["last"], *pages])}
    output = doc.folder / READINGS
    _atomic(output, json.dumps(head, sort_keys=True) + "\n" + "".join(_row(p, doc.rows[p]) for p in pages))
    fallback = [{"page": p, "error": doc.rows[p]["ocr_server"].get("error")} for p in pages
                if (doc.rows[p].get("ocr_server") or {}).get("status") == "fallback_local"]
    unrated = [p for p in pages if (doc.rows[p].get("ocr_server") or {}).get("confidence_basis") == "not_reported"]
    status = "complete" if not doc.failed and not doc.pending else "partial"
    receipt = {"schema": RECEIPT_SCHEMA, "document": doc.name, "status": status, "binding": _binding(doc.head),
               "readings_sha256": ocr_readings._sha(output), "pages_requested": doc.requested, "pages_read": len(pages),
               "pages_skipped_native": sorted(doc.skipped), "pages_in_other_files": sorted(doc.external),
               "pages_failed": [{"page": p, "error": e} for p, e in sorted(doc.failed.items())],
               "pages_unread": sorted(doc.pending - set(doc.failed)), "pages_fallback_local": fallback,
               "flags": {"fallback_local": len(fallback), "confidence_not_reported": len(unrated)}}
    _atomic(doc.folder / RECEIPT, json.dumps(receipt, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    if status == "complete":
        (doc.folder / JOURNAL).unlink(missing_ok=True)
    return receipt


_recognizer = None


def _fallback_task(source: str, number: int, engine: str, language: str) -> dict | None:
    global _recognizer
    from .ocr import LocalOCR
    from .pdf_ingest import _release_page_after_use
    if _recognizer is None:
        _recognizer = LocalOCR(engine, language)
    with _release_page_after_use(_pdf(source).pages[number - 1]) as page:
        return _recognizer.recognize(page)


class _Fallback:
    """Local reading of pages the server could not read, off the request threads so the GPU keeps its queue.
    The processes, and the recognizer in each, start only when a page first falls back."""

    def __init__(self, engine: str, language: str, workers: int):
        self.engine, self.language, self.workers, self.pool = engine, language, workers, None
        self.lock = threading.Lock()

    def submit(self, source: str, number: int) -> cf.Future:
        with self.lock:
            if self.pool is None:
                self.pool = cf.ProcessPoolExecutor(self.workers, mp_context=multiprocessing.get_context("spawn"),
                                                   initializer=_worker_setup)
            return self.pool.submit(_fallback_task, source, number, self.engine, self.language)

    def close(self) -> None:
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=True)


def run_batch(jobs_path, output, server_config, *, ocr: str = "rapidocr", language: str = "eng",
              max_native_chars: int = 80, concurrency: int = 12, render_workers: int = 8, render_ahead: int = 16,
              retries: int = 2, retry_seconds: float = 2.0, fallback_workers: int = 4, progress=None, tick_seconds: float = 10.0) -> dict:
    from .ocr import LocalOCR
    for name, value, low in (("concurrency", concurrency, 1), ("render_workers", render_workers, 1),
                             ("render_ahead", render_ahead, 0), ("retries", retries, 0),
                             ("fallback_workers", fallback_workers, 1)):
        if type(value) is not int or value < low:
            raise ValueError(f"{name} must be an integer of at least {low}")
    if type(max_native_chars) is not int or not 1 <= max_native_chars <= 200:
        raise ValueError("max_native_chars must be 1..200")
    server = ocr_server.load_config(server_config)
    server_identity = ocr_server.identity(server)
    with LocalOCR(ocr, language) as probe:  # builds no model: identity hashes the weights file
        recognizer = probe.identity()
    root = Path(output)
    root.mkdir(parents=True, exist_ok=True)
    docs = [_Document(job, root) for job in load_jobs(jobs_path)]

    started = time.monotonic()
    sink = Path(progress).open("a", encoding="utf-8") if progress else None
    log_lock, count_lock = threading.Lock(), threading.Lock()
    counts = {"read": 0, "skipped": 0, "fallback": 0, "failed": 0, "in_flight": 0, "peak_in_flight": 0}

    def emit(event: str, **fields) -> None:
        line = json.dumps({"event": event, "elapsed_seconds": round(time.monotonic() - started, 1), **fields},
                          ensure_ascii=False)
        with log_lock:
            print(line, file=sys.stderr, flush=True)
            if sink:
                sink.write(line + "\n")
                sink.flush()

    def add(key: str, amount: int = 1) -> None:
        with count_lock:
            counts[key] += amount
            counts["peak_in_flight"] = max(counts["peak_in_flight"], counts["in_flight"])

    stop = threading.Event()
    stop_reason: list[str] = []

    def halt(reason: str) -> None:
        with count_lock:
            if not stop_reason:
                stop_reason.append(reason)
        stop.set()

    failures = {"consecutive": 0}

    def server_answered() -> None:
        with count_lock:
            failures["consecutive"] = 0

    def server_failed() -> bool:
        with count_lock:
            failures["consecutive"] += 1
            return failures["consecutive"] >= server["max_consecutive_failures"]

    fallback = _Fallback(ocr, language, fallback_workers)
    fallback_done = threading.Semaphore(0)
    fallback_count = [0]
    receipts: dict[str, dict] = {}

    def settle(doc: _Document, number: int, result: dict | None = None, skipped: bool = False,
               error: str | None = None) -> None:
        with doc.lock:
            if result is not None:
                doc.rows[number] = result
                doc.journal.write(_row(number, result))
            elif skipped:
                doc.skipped.add(number)
                doc.journal.write(json.dumps({"page": number, "skipped": "native"}) + "\n")
            else:
                doc.failed[number] = error or "no reading"
            if result is not None or skipped:
                doc.journal.flush()
                os.fsync(doc.journal.fileno())
                doc.pending.discard(number)
            if doc.pending - set(doc.failed):
                return
            receipts[doc.name] = _finish(doc)
        emit("document", document=doc.name, status=receipts[doc.name]["status"],
             pages_read=receipts[doc.name]["pages_read"], flags=receipts[doc.name]["flags"])

    def read(doc: _Document, number: int, rendered: dict) -> None:
        error = rendered.get("error")
        if rendered.get("skip"):
            add("skipped")
            settle(doc, number, skipped=True)
            return
        if not error:
            for attempt in range(retries + 1):
                if stop.is_set():
                    return
                add("in_flight")
                try:
                    result = ocr_server.read_image(server, rendered["png"], rendered["pixels"])
                except ocr_server.ServerUnavailable as failure:
                    error = f"{type(failure).__name__}: {str(failure)[:160]}"
                    if attempt < retries:
                        time.sleep(retry_seconds * (attempt + 1))
                        continue
                    if server_failed():
                        halt("server_unavailable")
                        return
                except ocr_server.ServerTruncated as failure:  # measured: depends on load, so a retry can read it
                    error = f"{type(failure).__name__}: {str(failure)[:160]}"
                    server_answered()
                    if attempt < min(retries, 1):
                        continue
                    break
                except Exception as failure:  # this page's reply is unusable; asking again would give the same reply
                    error = f"{type(failure).__name__}: {str(failure)[:160]}"
                    server_answered()
                    break
                else:
                    server_answered()
                    add("read")
                    settle(doc, number, result=result)
                    return
                finally:
                    add("in_flight", -1)
        def local_done(future, reason=error) -> None:
            try:
                try:
                    result = future.result()
                except Exception as failure:
                    add("failed")
                    settle(doc, number, error=f"{type(failure).__name__}: {str(failure)[:160]}")
                    return
                if result is None:
                    add("failed")
                    settle(doc, number, error="local recognizer gave no reading")
                    return
                add("read")
                add("fallback")
                settle(doc, number, result={**result, "ocr_server": {"status": "fallback_local", "error": reason}})
            except Exception as failure:
                halt(f"{type(failure).__name__}: {str(failure)[:160]}")
            finally:
                fallback_done.release()

        with count_lock:
            fallback_count[0] += 1
        try:
            future = fallback.submit(doc.source, number)
        except Exception as failure:
            future = cf.Future()
            future.set_exception(failure)
        future.add_done_callback(local_done)

    context = multiprocessing.get_context("spawn")
    ready: queue.Queue = queue.Queue()
    slots = threading.Semaphore(concurrency + render_ahead)
    delivered = threading.Semaphore(0)

    def feed(pool) -> None:
        submitted = 0
        try:
            for doc in docs:
                for number in sorted(doc.pending):
                    while not slots.acquire(timeout=.2):
                        if stop.is_set():
                            return
                    if stop.is_set():
                        slots.release()
                        return
                    try:
                        future = pool.submit(_render_task, doc.source, number, server, max_native_chars)
                    except (cf.BrokenExecutor, RuntimeError):
                        slots.release()
                        halt("render_pool_failed")
                        return
                    submitted += 1

                    def deliver(done, doc=doc, number=number):
                        ready.put((doc, number, done))
                        delivered.release()
                    future.add_done_callback(deliver)
        finally:
            for _ in range(submitted):
                delivered.acquire()
            for _ in range(concurrency):
                ready.put(None)

    def send() -> None:
        while True:
            item = ready.get()
            if item is None:
                return
            doc, number, future = item
            try:
                if stop.is_set():
                    continue
                try:
                    rendered = future.result()
                except cf.BrokenExecutor:
                    halt("render_pool_failed")
                    continue
                read(doc, number, rendered)
            except Exception as error:  # a disk error must stop the run, not lose the thread silently
                halt(f"{type(error).__name__}: {str(error)[:160]}")
            finally:
                slots.release()

    def tick() -> None:
        while not finished.wait(tick_seconds):
            with count_lock:
                snapshot = dict(counts)
            minutes = max(time.monotonic() - started, .001) / 60
            emit("progress", **snapshot, pages_per_minute=round(snapshot["read"] / minutes, 1), rendered_waiting=ready.qsize())

    finished = threading.Event()
    emit("start", documents=len(docs), pages=sum(len(doc.requested) for doc in docs), concurrency=concurrency,
         render_workers=render_workers)
    ticker = threading.Thread(target=tick, daemon=True)
    ticker.start()
    try:
        with cf.ProcessPoolExecutor(render_workers, mp_context=context, initializer=_worker_setup) as pool:
            for doc, inspected in zip(docs, pool.map(_inspect_task, [doc.source for doc in docs])):
                _prepare(doc, inspected, recognizer, server_identity, max_native_chars)
                if doc.error:
                    emit("document", document=doc.name, status="failed", error=doc.error)
                elif not doc.pending:
                    if doc.resumed and _complete_receipt(doc):
                        receipts[doc.name] = json.loads((doc.folder / RECEIPT).read_text(encoding="utf-8"))
                    else:
                        receipts[doc.name] = _finish(doc)
                    emit("document", document=doc.name, status=receipts[doc.name]["status"], resumed=doc.resumed)
            senders = [threading.Thread(target=send, daemon=True) for _ in range(concurrency)]
            for thread in senders:
                thread.start()
            feed(pool)
            for thread in senders:
                thread.join()
            for _ in range(fallback_count[0]):
                fallback_done.acquire()
    finally:
        finished.set()
        ticker.join(timeout=2)
        fallback.close()
    for doc in docs:  # a stopped run still leaves each started document readable and its receipt honest
        if not doc.error and doc.name not in receipts and doc.head is not None:
            with doc.lock:
                receipts[doc.name] = _finish(doc)
    seconds = time.monotonic() - started
    failed_documents = [{"document": doc.name, "error": doc.error} for doc in docs if doc.error]
    incomplete = [name for name, receipt in receipts.items() if receipt["status"] != "complete"]
    status = "stopped" if stop_reason else "partial" if failed_documents or incomplete else "complete"
    summary = {"schema": "pdf2data.ocr-batch.v1", "status": status, "stop_reason": stop_reason[0] if stop_reason else None,
               "output": str(root), "documents": len(docs),
               "documents_complete": sum(r["status"] == "complete" for r in receipts.values()),
               "documents_failed": failed_documents, "documents_incomplete": sorted(incomplete),
               "pages_read": counts["read"], "pages_skipped_native": counts["skipped"],
               "pages_fallback_local": counts["fallback"], "pages_failed": counts["failed"],
               "peak_in_flight": counts["peak_in_flight"], "concurrency": concurrency, "render_workers": render_workers,
               "wall_seconds": round(seconds, 1),
               "pages_per_minute": round(counts["read"] / max(seconds, .001) * 60, 1)}
    emit("end", **{key: value for key, value in summary.items() if key not in {"schema", "output"}})
    if sink:
        sink.close()
    return summary
