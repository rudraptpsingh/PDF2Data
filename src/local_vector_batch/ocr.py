"""Optional OCR through local macOS Vision or an installed Tesseract binary."""
from __future__ import annotations

import csv
from functools import lru_cache
import io
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import time
import uuid

from .ocr_script_routing import (MAX_CONFIRM_LINES, ROUTING_VERSION, devanagari_candidates, merge_script_readings,
                                 replace_weak_lines, weak_latin_lines,
                                 reads_devanagari)


@lru_cache(maxsize=2)
def _rapidocr_reader(recognition_model: str = "en", cpu_threads: int = 2):
    """Use a real language-specific PP-OCRv5 recognizer, cached per worker."""
    from rapidocr import RapidOCR
    from rapidocr.utils.typings import LangRec, ModelType, OCRVersion
    models = {"en": LangRec.EN, "devanagari": LangRec.DEVANAGARI}
    if recognition_model not in models:
        raise ValueError(f"unsupported RapidOCR recognition model: {recognition_model}")
    if type(cpu_threads)is not int or not 1<=cpu_threads<=8:
        raise ValueError('RapidOCR CPU threads must be1..8')
    return RapidOCR(params={"Rec.lang_type": models[recognition_model],
                            "Rec.ocr_version": OCRVersion.PPOCRV5,
                            "Rec.model_type": ModelType.MOBILE,
                            "EngineConfig.onnxruntime.intra_op_num_threads": cpu_threads})


def _rapidocr_lines(image, recognition_model: str = "en", *,
                    use_angle_classifier: bool | None = None, cpu_threads: int = 2) -> tuple[list[dict], int] | None:
    """Independent candidate reader for visibly nonblank Vision-empty pages.

    RapidOCR output is still unverified OCR. Word boxes preserve source geometry
    for the separate, review-gated ruled-table extractor; they do not establish
    that a cell value or row label is correct.
    """
    started = time.monotonic()
    try:
        reader = (_rapidocr_reader(recognition_model)if cpu_threads==2 else
                  _rapidocr_reader(recognition_model,cpu_threads))
    except ImportError:
        return None
    options = {"return_word_box": True}
    if use_angle_classifier is not None:
        options['use_cls'] = use_angle_classifier
    # RapidOCR stores a per-call use_cls on the reader, which is cached across documents in this worker.
    default_angle = getattr(reader, "use_cls", None)
    try:
        result = reader(image, **options)
    finally:
        if "use_cls" in options and default_angle is not None:
            reader.update_params(use_cls=default_angle)
    lines = []
    polygons = result.boxes if result.boxes is not None else ()
    values = result.txts if result.txts is not None else ()
    scores = result.scores if result.scores is not None else ()
    word_groups = getattr(result, "word_results", ()) or ()
    for index, (polygon, value, score) in enumerate(zip(polygons, values, scores)):
        if not str(value).strip():
            continue
        xs = [float(point[0]) for point in polygon]
        ys = [float(point[1]) for point in polygon]
        words = []
        if index < len(word_groups):
            for candidate in word_groups[index]:
                if not isinstance(candidate, (tuple, list)) or len(candidate) != 3:
                    continue
                word, _word_score, box = candidate
                if not str(word).strip() or box is None:
                    continue
                word_xs = [float(point[0]) for point in box]
                word_ys = [float(point[1]) for point in box]
                words.append({"text": str(word),
                              "bbox": [min(word_xs)/image.width, min(word_ys)/image.height,
                                       max(word_xs)/image.width, max(word_ys)/image.height]})
        # Baseline slope from the detected quadrilateral's top edge, in normalised units: lets reading order
        # straighten a skewed scan (layout_order.page_slope).
        dx = float(polygon[1][0]) - float(polygon[0][0])
        slope = (float(polygon[1][1]) - float(polygon[0][1])) / dx * image.width / image.height if dx > 0 else 0.0
        lines.append({"text": str(value), "confidence": float(score),
                      "bbox": [min(xs)/image.width, min(ys)/image.height,
                               max(xs)/image.width, max(ys)/image.height],
                      "baseline_slope": round(slope, 6), "words": words})
    lines.sort(key=lambda line: (line["bbox"][1], line["bbox"][0]))
    return lines, round((time.monotonic() - started) * 1000)


LINE_REREAD_BELOW_CONFIDENCE = .9
LINE_UPRIGHT_MIN_GAIN = .05
PAGE_ROTATED_CONFIDENCE_GAP = .02
RECOVERED_LINE_MIN_CONFIDENCE = .9


def _weighted_confidence(lines: list[dict]) -> float:
    weight = sum(len(line["text"]) for line in lines)
    return sum(line["confidence"] * len(line["text"]) for line in lines) / weight if weight else 0.0


def _box_overlap(first: list[float], second: list[float]) -> float:
    width = max(0, min(first[2], second[2]) - max(first[0], second[0]))
    height = max(0, min(first[3], second[3]) - max(first[1], second[1]))
    shared = width * height
    union = ((first[2] - first[0]) * (first[3] - first[1]) +
             (second[2] - second[0]) * (second[3] - second[1]) - shared)
    return shared / union if union > 0 else 0.0


def select_line_orientation(classified: list[dict], upright: list[dict]) -> tuple[list[dict], dict]:
    """Choose each line's orientation from the recognizer's confidence in both readings.

    If the classifier reading is clearly stronger across the page, the page is
    rotated and that reading stands. Otherwise a line is taken upright only when
    its upright reading is clearly more confident, so a real upside-down stamp
    stays flipped. Confident upright lines the flipped read lost are restored.
    """
    if _weighted_confidence(classified) > _weighted_confidence(upright) + PAGE_ROTATED_CONFIDENCE_GAP:
        return classified, {"page_orientation": "rotated", "lines_reread_upright": 0, "lines_recovered": 0}
    selected, replaced = [], 0
    for line in classified:
        match = max(upright, key=lambda row: _box_overlap(line["bbox"], row["bbox"]), default=None)
        if (match is not None and _box_overlap(line["bbox"], match["bbox"]) >= .5 and
                match["text"] != line["text"] and match["confidence"] >= line["confidence"] + LINE_UPRIGHT_MIN_GAIN):
            selected.append(match)
            replaced += 1
        else:
            selected.append(line)
    recovered = [row for row in upright if row["confidence"] >= RECOVERED_LINE_MIN_CONFIDENCE and
                 not any(_box_overlap(row["bbox"], line["bbox"]) > .1 for line in classified)]
    return selected + recovered, {"page_orientation": "upright", "lines_reread_upright": replaced,
                                  "lines_recovered": len(recovered)}


def _rapidocr_lines_by_evidence(image, recognition_model: str = "en", *, cpu_threads: int = 2):
    """Default read: a second, classifier-off read runs only when a line is weak."""
    options = {} if cpu_threads == 2 else {"cpu_threads": cpu_threads}
    first = _rapidocr_lines(image, recognition_model, **options)
    if first is None:
        return None
    lines, elapsed = first
    if not any(line["confidence"] < LINE_REREAD_BELOW_CONFIDENCE for line in lines):
        return lines, elapsed, {"page_orientation": "not_reread", "lines_reread_upright": 0, "lines_recovered": 0}
    second = _rapidocr_lines(image, recognition_model, use_angle_classifier=False, **options)
    if second is None:
        return None
    selected, receipt = select_line_orientation(lines, second[0])
    return selected, elapsed + second[1], receipt


def _rapidocr_crop_readings(crops, recognition_model: str, *, cpu_threads: int = 2) -> list[tuple[str, float]]:
    """Recognition only, on line crops that are already located: (text, lowest score) per crop."""
    import numpy as np
    reader = _rapidocr_reader(recognition_model) if cpu_threads == 2 else _rapidocr_reader(recognition_model, cpu_threads)
    # RapidOCR keeps per-call modes on the reader, which is cached across pages and documents.
    modes = {name: getattr(reader, name) for name in ("use_det", "use_cls", "use_rec")}
    readings = []
    try:
        for crop in crops:
            if not crop.width or not crop.height:
                readings.append(("", 0.0))
                continue
            result = reader(np.asarray(crop.convert("RGB")), use_det=False, use_cls=False, use_rec=True)
            scores = getattr(result, "scores", None)
            readings.append((" ".join(str(value) for value in (result.txts or ())),
                             min((float(score) for score in scores), default=0.0) if scores is not None else 0.0))
    finally:
        reader.update_params(**modes)
    return readings


def _rapidocr_crop_texts(crops, recognition_model: str, *, cpu_threads: int = 2) -> list[str]:
    return [text for text, _ in _rapidocr_crop_readings(crops, recognition_model, cpu_threads=cpu_threads)]


def _line_crop(image, line: dict):
    left, top, right, bottom = line["bbox"]
    return image.crop((int(left * image.width), max(0, int(top * image.height) - 2),
                       math.ceil(right * image.width), min(image.height, math.ceil(bottom * image.height) + 2)))


def _rapidocr_version() -> str | None:
    try:
        return version("rapidocr")
    except PackageNotFoundError:
        return None


@lru_cache(maxsize=2)
def _rapidocr_model_sha256(recognition_model: str) -> str | None:
    """Bind OCR provenance to the actual local recognition model weights."""
    try:
        import rapidocr
        path = Path(rapidocr.__file__).parent / "models" / f"{recognition_model}_PP-OCRv5_rec_mobile.onnx"
        if not path.is_file():
            return None
        from .hashing import file_sha256
        return file_sha256(path)
    except (ImportError, OSError):
        return None


def _model_label(models: str) -> str:
    return "+".join(f"{model}_PP-OCRv5_rec_mobile" for model in models.split("+"))


def _models_sha256(models: str) -> str | None:
    """The model's own hash, or for a two-model page a hash binding both models in order."""
    hashes = [_rapidocr_model_sha256(model) for model in models.split("+")]
    if len(hashes) == 1 or not all(hashes):
        return hashes[0] if len(hashes) == 1 else None
    return hashlib.sha256("+".join(hashes).encode()).hexdigest()


OCR_BASE_DPI = 180
DEVANAGARI_MIN_DPI = 240
OCR_MAX_PIXELS = 12_000_000


def bounded_ocr_dpi(width_points: float, height_points: float,
                    base_dpi: int = OCR_BASE_DPI, max_pixels: int = OCR_MAX_PIXELS) -> int:
    """Bound an oversized scan's render before it consumes excessive memory.

    The caller records the actual DPI. A reduced render remains subject to
    source review; this function does not imply that its text is complete.
    """
    if width_points <= 0 or height_points <= 0 or base_dpi < 1 or max_pixels < 1:
        raise ValueError("invalid OCR page dimensions or rendering budget")
    dpi = min(base_dpi, max(1, math.floor(72 * math.sqrt(max_pixels / (width_points * height_points)))))
    while math.ceil(width_points * dpi / 72) * math.ceil(height_points * dpi / 72) > max_pixels and dpi > 1:
        dpi -= 1
    if math.ceil(width_points * dpi / 72) * math.ceil(height_points * dpi / 72) > max_pixels:
        raise ValueError("OCR page exceeds render budget even at 1 DPI")
    return dpi


def _run_vision(binary: Path, image_path: Path, device: str,
                languages: tuple[str, ...] = ()) -> tuple[subprocess.CompletedProcess, int, int]:
    """Serialize system-managed Vision work across processes, but not PDF parsing."""
    from filelock import FileLock
    queued = time.monotonic()
    with FileLock(str(binary.parent / "vision-ocr.lock"), timeout=600):
        wait_ms = round((time.monotonic() - queued) * 1000)
        started = time.monotonic()
        command = [str(binary), str(image_path), device]
        if languages:
            command.append(",".join(languages))
        result = subprocess.run(command,
                                capture_output=True, text=True, timeout=120)
        run_ms = round((time.monotonic() - started) * 1000)
    return result, wait_ms, run_ms


def _vision_binary() -> Path:
    """Reuse the versioned local Vision executable for page or crop OCR."""
    if platform.system() != "Darwin" or not shutil.which("swiftc"):
        raise RuntimeError("macOS Vision OCR requires macOS and Xcode command line tools")
    source = Path(__file__).with_name("vision_ocr.swift")
    compiler = Path(shutil.which("swiftc")).resolve()
    key = hashlib.sha256(source.read_bytes() + f"{platform.platform()}:{compiler.stat().st_mtime_ns}".encode()).hexdigest()[:20]
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "local-vector-batch" / "ocr"
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    binary = cache / f"vision-{key}"
    if not binary.is_file() or not os.access(binary, os.X_OK):
        temporary = cache / f".{key}-{uuid.uuid4().hex}.tmp"
        try:
            result = subprocess.run([str(compiler), str(source), "-o", str(temporary)],
                                    capture_output=True, text=True, timeout=120)
            if result.returncode:
                raise RuntimeError(f"Vision OCR compilation failed: {result.stderr[-300:]}")
            temporary.replace(binary)
        finally:
            temporary.unlink(missing_ok=True)
    return binary


def vision_crop_lines(image) -> list[dict]:
    """Read an exact source crop through a distinct macOS Vision recognizer."""
    with tempfile.TemporaryDirectory(prefix="lvb-vision-crop-") as directory:
        path = Path(directory) / "crop.png"
        image.save(path)
        result, _, _ = _run_vision(_vision_binary(), path, "auto")
        if result.returncode:
            raise RuntimeError(f"Vision crop OCR failed: {result.stderr[-300:]}")
        return json.loads(result.stdout)["lines"]


class LocalOCR:
    def __init__(self, engine: str = "auto", language: str = "eng", device: str = "auto",
                 render_dpi: int = OCR_BASE_DPI, *, use_angle_classifier: bool | None = None,
                 cpu_threads: int = 2):
        # Page readings computed ahead of time by `pdf-ocr-pages` for this source and this exact recognizer
        # (ocr_readings.load checks the binding). A page with a reading is not rendered or read again.
        self.readings: dict[int, dict] = {}
        self.precomputed_pages = 0
        if engine not in {"auto", "off", "vision", "tesseract", "rapidocr"}:
            raise ValueError("OCR engine must be auto, off, vision, tesseract, or rapidocr")
        if not language.replace("+", "").replace("_", "").isalnum():
            raise ValueError("invalid OCR language")
        if device not in {"auto", "cpu", "gpu"}:
            raise ValueError("OCR device must be auto, cpu, or gpu")
        if type(render_dpi) is not int or not 72 <= render_dpi <= 300:
            raise ValueError("OCR render DPI must be 72..300")
        if use_angle_classifier is not None and type(use_angle_classifier)is not bool:
            raise ValueError('OCR angle classifier must be an explicit boolean or None')
        self.use_angle_classifier = use_angle_classifier
        if type(cpu_threads)is not int or not 1<=cpu_threads<=8:
            raise ValueError('OCR CPU threads must be1..8')
        self.cpu_threads=cpu_threads
        vision = platform.system() == "Darwin" and shutil.which("swiftc")
        tesseract = shutil.which("tesseract")
        self.engine = ("vision" if vision else "tesseract" if tesseract else "off") if engine == "auto" else engine
        self.engine_requested = engine
        if self.engine == "vision" and not vision:
            raise RuntimeError("macOS Vision OCR requires macOS and Xcode command line tools")
        if self.engine == "tesseract" and not tesseract:
            raise RuntimeError("Tesseract OCR is not installed or is not on PATH")
        if self.engine == "rapidocr":
            if language not in {"eng", "en", "hin", "hi", "eng+hin", "hin+eng"}:
                raise ValueError("RapidOCR supports eng, hin, or eng+hin with the configured PP-OCRv5 recognizers")
            try:
                import rapidocr  # noqa: F401
            except ImportError as error:
                raise RuntimeError("RapidOCR is not installed; install local-vector-batch[ocr]") from error
        if device == "gpu":
            raise ValueError("forced GPU OCR is unsupported: Vision does not report which accelerator ran the request")
        self.language = language
        self.render_dpi_requested = render_dpi
        self.rapidocr_model = ("devanagari" if language in {"hin", "hi", "eng+hin", "hin+eng"} else "en")
        # The English setting sends lines printed in Devanagari to the Devanagari model (ocr_script_routing).
        # eng+hin already reads the whole page with that model, which also reads digits better on measured scans.
        self.script_routing = self.engine == "rapidocr" and language in {"eng", "en"}
        # Vision uses BCP-47 language identifiers. Keep the historical English
        # default on system automatic detection; opt into bilingual recognition
        # only when requested. Other Tesseract packs are not assumed supported
        # by Vision and must fail clearly rather than silently becoming English.
        vision_languages = {"eng": (), "en": (), "hin": ("hi-IN", "en-IN"),
                            "hi": ("hi-IN", "en-IN"),
                            "eng+hin": ("hi-IN", "en-IN"),
                            "hin+eng": ("hi-IN", "en-IN")}
        if self.engine == "vision" and language not in vision_languages:
            raise ValueError(f"Vision OCR language {language!r} is unsupported; use eng, hin or eng+hin")
        self.recognition_languages = (vision_languages.get(language, ()) if self.engine == "vision" else
                                      ("hi", "en") if self.engine == "rapidocr" and self.rapidocr_model == "devanagari" else
                                      ("en",) if self.engine == "rapidocr" else ())
        self.device_requested = device
        self.device_used = ("none" if self.engine == "off" else
                            "cpu" if self.engine in {"tesseract", "rapidocr"} else
                            "cpu_requested_unverified" if device == "cpu" else
                            "system_managed_unreported")
        self.workspace = tempfile.TemporaryDirectory(prefix="lvb-ocr-")
        self.binary: Path | None = None
        self.last_queue_wait_ms = 0
        self.last_rendered_image = None
        self.fallback_pages = 0

    def close(self) -> None:
        self.workspace.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def identity(self) -> dict:
        """Everything that decides a page reading besides the page itself."""
        return {"engine": self.engine, "language": self.language,
                "recognition_languages": list(self.recognition_languages),
                "recognition_model": (f"{self.rapidocr_model}_PP-OCRv5_rec_mobile" if self.engine == "rapidocr" else None),
                "recognition_model_sha256": (_rapidocr_model_sha256(self.rapidocr_model) if self.engine == "rapidocr" else None),
                "engine_package_version": _rapidocr_version() if self.engine == "rapidocr" else None,
                "render_dpi_requested": self.render_dpi_requested, "cpu_threads": self.cpu_threads,
                "angle_classifier_requested": self.use_angle_classifier,
                **({"script_routing": ROUTING_VERSION} if self.script_routing else {})}

    def _read_lines(self, image, model: str, options: dict) -> tuple[list[dict], int, dict | None]:
        """One page reading; line orientation is chosen by evidence unless the caller fixed the angle classifier."""
        if self.use_angle_classifier is None:
            reading = _rapidocr_lines_by_evidence(image, model, cpu_threads=self.cpu_threads)
        else:
            reading = _rapidocr_lines(image, model, **options)
        if reading is None:
            raise RuntimeError("RapidOCR is not installed; install local-vector-batch[ocr]")
        return reading[0], reading[1], reading[2] if len(reading) > 2 else None

    def _read_by_script(self, page, image, render_dpi: int, options: dict) -> tuple[list[dict], int, dict, dict | None]:
        """Script routing, then a Devanagari reading of any line the English model was unsure of."""
        lines, execution_ms, routing, orientation = self._route_by_headline(page, image, render_dpi, options)
        weak = weak_latin_lines(lines)
        if not weak:
            return lines, execution_ms, routing, orientation
        started = time.monotonic()
        readings = _rapidocr_crop_readings([_line_crop(image, lines[i]) for i in weak], "devanagari",
                                           cpu_threads=self.cpu_threads)
        lines, replaced = replace_weak_lines(lines, weak, readings)
        execution_ms += round((time.monotonic() - started) * 1000)
        return lines, execution_ms, {**routing, "weak_lines_read": len(weak), "weak_lines_replaced": replaced}, orientation

    def _route_by_headline(self, page, image, render_dpi: int, options: dict) -> tuple[list[dict], int, dict, dict | None]:
        """English reading first; the Devanagari model reads the page only when it prints headline Devanagari."""
        lines, execution_ms, orientation = self._read_lines(image, "en", options)
        candidates = devanagari_candidates(image, lines)
        if not candidates:
            return lines, execution_ms, {"version": ROUTING_VERSION, "state": "latin_only", "headline_lines": 0}, orientation
        # A ruled heading can look like a headline: read those few lines before paying for a second page pass.
        widest = sorted(candidates, key=lambda i: lines[i]["bbox"][0] - lines[i]["bbox"][2])[:MAX_CONFIRM_LINES]
        crops = [_line_crop(image, lines[i]) for i in widest]
        started = time.monotonic()
        readings = _rapidocr_crop_texts(crops, "devanagari", cpu_threads=self.cpu_threads)
        execution_ms += round((time.monotonic() - started) * 1000)
        if not any(reads_devanagari(text) for text in readings):
            return lines, execution_ms, {"version": ROUTING_VERSION, "state": "latin_only",
                                         "headline_lines": len(candidates)}, orientation
        hindi_image = image
        if render_dpi < DEVANAGARI_MIN_DPI:
            hindi_dpi = bounded_ocr_dpi(float(page.width), float(page.height), base_dpi=DEVANAGARI_MIN_DPI)
            if hindi_dpi > render_dpi:
                hindi_image = page.to_image(resolution=hindi_dpi, antialias=True).original
        hindi_lines, hindi_ms, _ = self._read_lines(hindi_image, "devanagari", options)
        merged, counts = merge_script_readings(lines, hindi_lines)
        state = "routed" if counts["devanagari_lines"] else "latin_only"
        return merged, execution_ms + hindi_ms, {"version": ROUTING_VERSION, "state": state,
                                                 "headline_lines": len(candidates), **counts}, orientation

    def recognize_upright(self, page) -> dict | None:
        """Read with the per-line angle classifier off; its receipt records that mode."""
        requested = self.use_angle_classifier
        self.use_angle_classifier = False
        try:
            return self.recognize(page)
        finally:
            self.use_angle_classifier = requested

    def recognize(self, page, page_number: int | None = None) -> dict | None:
        if self.engine == "off":
            return None
        if page_number is not None and page_number in self.readings:
            self.last_rendered_image = None
            self.last_queue_wait_ms = 0
            self.precomputed_pages += 1
            return {**self.readings[page_number], "precomputed": True}
        # Devanagari matras and conjuncts need more pixels than Latin: at 180 dpi the recogniser garbled lines a
        # 240 dpi render reads exactly. English keeps the requested resolution.
        base = (max(self.render_dpi_requested, DEVANAGARI_MIN_DPI)
                if self.engine == "rapidocr" and self.rapidocr_model == "devanagari" else self.render_dpi_requested)
        render_dpi = bounded_ocr_dpi(float(page.width), float(page.height), base_dpi=base)
        # Antialiased: downsampling a scan without it drops thin strokes and the detector skips whole lines.
        image = page.to_image(resolution=render_dpi, antialias=True).original
        self.last_rendered_image = image
        image_path = Path(self.workspace.name) / "page.png"
        image.save(image_path)
        queue_wait_ms = 0
        fallback = None
        line_orientation = None
        routing = None
        if self.engine == "vision":
            if self.binary is None:
                self.binary = _vision_binary()
            result, queue_wait_ms, execution_ms = _run_vision(
                self.binary, image_path, self.device_requested, self.recognition_languages)
            self.last_queue_wait_ms = queue_wait_ms
            if result.returncode:
                raise RuntimeError(f"Vision OCR failed: {result.stderr[-300:]}")
            lines = json.loads(result.stdout)["lines"]
            if (not lines and self.engine_requested == "auto" and
                    self.language in {"eng", "en"} and
                    image.convert("L").getextrema()[0] < 250):
                angle_options = ({'use_angle_classifier':self.use_angle_classifier}
                                 if self.use_angle_classifier is not None else {})
                if self.cpu_threads!=2:angle_options['cpu_threads']=self.cpu_threads
                alternative = _rapidocr_lines(image, "en", **angle_options)
                if alternative is not None and alternative[0]:
                    lines, alternate_ms = alternative
                    self.fallback_pages += 1
                    alternate_text = "\n".join(line["text"] for line in lines)
                    fallback = {"primary_engine": "vision", "primary_text": "",
                                "primary_text_sha256": hashlib.sha256(b"").hexdigest(),
                                "primary_line_count": 0, "alternate_engine": "rapidocr",
                                "alternate_text_sha256": hashlib.sha256(alternate_text.encode()).hexdigest(),
                                "alternate_package_version": _rapidocr_version(),
                                "alternate_recognition_model": "en_PP-OCRv5_rec_mobile",
                                "numeric_agreement_verified": False,
                                "requires_source_review": True,
                                "trigger": "vision_empty_visible_ink",
                                "primary_execution_ms": execution_ms,
                                "alternate_execution_ms": alternate_ms}
                    execution_ms += alternate_ms
        elif self.engine == "rapidocr":
            angle_options = ({'use_angle_classifier':self.use_angle_classifier}
                             if self.use_angle_classifier is not None else {})
            if self.cpu_threads!=2:angle_options['cpu_threads']=self.cpu_threads
            if self.script_routing:
                lines, execution_ms, routing, line_orientation = self._read_by_script(page, image, render_dpi, angle_options)
            else:
                lines, execution_ms, line_orientation = self._read_lines(image, self.rapidocr_model, angle_options)
        else:
            started = time.monotonic()
            result = subprocess.run(["tesseract", str(image_path), "stdout", "-l", self.language, "tsv"],
                                    capture_output=True, text=True, timeout=120)
            execution_ms = round((time.monotonic() - started) * 1000)
            if result.returncode:
                raise RuntimeError(f"Tesseract OCR failed: {result.stderr[-300:]}")
            groups: dict[tuple, list[dict]] = {}
            for row in csv.DictReader(io.StringIO(result.stdout), delimiter="\t"):
                if row.get("level") != "5" or not row.get("text", "").strip():
                    continue
                key = tuple(row[field] for field in ("block_num", "par_num", "line_num"))
                groups.setdefault(key, []).append(row)
            lines = []
            for words in groups.values():
                left = min(int(word["left"]) for word in words)
                top = min(int(word["top"]) for word in words)
                right = max(int(word["left"])+int(word["width"]) for word in words)
                bottom = max(int(word["top"])+int(word["height"]) for word in words)
                lines.append({"text": " ".join(word["text"] for word in words),
                              "confidence": sum(float(word["conf"]) for word in words)/len(words)/100,
                              "bbox": [left/image.width, top/image.height, right/image.width, bottom/image.height],
                              "words": [{"text": word["text"],
                                         "bbox": [int(word["left"])/image.width,
                                                  int(word["top"])/image.height,
                                                  (int(word["left"])+int(word["width"]))/image.width,
                                                  (int(word["top"])+int(word["height"]))/image.height]}
                                        for word in words]})
        from .layout_order import order_ocr_lines
        lines = order_ocr_lines(lines)   # reading order: rows by overlap, proven columns left then right
        selected_engine = "rapidocr" if fallback else self.engine
        routed = bool(routing and routing["state"] == "routed")
        page_model = ("en+devanagari" if routed else "en" if routing else self.rapidocr_model)
        return {"engine": selected_engine, "device_requested": self.device_requested,
                "cpu_intra_op_threads":self.cpu_threads if selected_engine=='rapidocr'else None,
                "angle_classifier_requested": self.use_angle_classifier,
                "angle_classifier_mode": ("provider_default" if self.use_angle_classifier is None else
                                          "enabled" if self.use_angle_classifier else "disabled"),
                "device_used": "cpu" if fallback else self.device_used,
                "engine_package_version": _rapidocr_version() if selected_engine == "rapidocr" else None,
                "recognition_model": (_model_label(page_model) if self.engine == "rapidocr" else
                                      "en_PP-OCRv5_rec_mobile" if fallback else None),
                "recognition_model_sha256": (_models_sha256("en" if fallback else page_model)
                                               if selected_engine == "rapidocr" else None),
                "render_dpi": render_dpi, "render_pixels": image.width * image.height,
                "render_capped": render_dpi < self.render_dpi_requested,
                "recognition_languages": (["en"] if fallback else list(self.recognition_languages)) if self.engine == "vision" else
                (["hi", "en"] if routed or (not routing and self.rapidocr_model == "devanagari") else ["en"])
                if self.engine == "rapidocr" else [self.language],
                "queue_wait_ms": queue_wait_ms, "execution_ms": execution_ms,
                "text": "\n".join(line["text"] for line in lines), "lines": lines,
                "mean_confidence": sum(line["confidence"] for line in lines)/len(lines) if lines else 0,
                "bbox_coordinates": "normalized top-left",
                **({"line_orientation": line_orientation} if line_orientation else {}),
                **({"script_routing": routing} if routing else {}),
                **({"fallback": fallback} if fallback else {})}
