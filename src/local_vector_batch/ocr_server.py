"""Read a hard page through an external OCR server, in the same reading shape as local OCR.

The server is named by a JSON config, so a machine without one never needs a code or command change:

    {"url": "http://127.0.0.1:10000/v1/chat/completions", "model": "Unlimited-OCR-2", "extra_body": {...}}

It speaks the OpenAI chat protocol and answers in Baidu's block format, `<BLOCK>kind[x0, y0, x1, y1]<FORK>text`, with
coordinates on a 0-1000 page. A reading that is failed, truncated or not in that format raises ServerReadError, and the
caller reads the page locally instead. The model reports no confidence unless the server returns token log
probabilities, so a page without them carries 0 and its basis, and is never presented as confident.
"""
from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import math
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

ENGINE = "sglang"
DEFAULT_PROMPT = "<PAGE><image>Multi page parsing."
CONFIG_KEYS = {"url", "model", "prompt", "max_tokens", "timeout_seconds", "render_dpi", "max_consecutive_failures",
               "extra_body"}
RESERVED_BODY = {"model", "messages", "stream", "max_tokens"}
_BLOCK = re.compile(r"<BLOCK>([a-z_]+)(?:<LEVEL\d+>)?\[(\d+), ?(\d+), ?(\d+), ?(\d+)\]<FORK>")
# Only the markup the model emits: a printed "<5 MW" or "> 3" is a value and stays.
_MARKUP = re.compile(r"</?(?:table|thead|tbody|tr|td|th|br|sup|sub|b|i|u|span|p|div)(?:\s[^<>]*)?/?>|<MERGE>|<PAGE>|<LEVEL\d+>", re.I)


class ServerReadError(RuntimeError):
    """The server gave no usable reading of this page."""


def load_config(path) -> dict:
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(config, dict) or set(config) - CONFIG_KEYS:
        raise ValueError(f"OCR server config keys must be among {sorted(CONFIG_KEYS)}")
    if not re.match(r"^https?://[^\s/]+", str(config.get("url") or "")):
        raise ValueError("OCR server config needs an http(s) url")
    if not str(config.get("model") or "").strip():
        raise ValueError("OCR server config needs a model")
    extra = config.get("extra_body", {})
    if not isinstance(extra, dict) or RESERVED_BODY & set(extra):
        raise ValueError(f"extra_body must be an object without {sorted(RESERVED_BODY)}")
    settings = {"prompt": DEFAULT_PROMPT, "max_tokens": 8000, "timeout_seconds": 300, "render_dpi": 200,
                "max_consecutive_failures": 3, "extra_body": {}, **config}
    if type(settings["render_dpi"]) is not int or not 72 <= settings["render_dpi"] <= 300:
        raise ValueError("OCR server render_dpi must be 72..300")
    if type(settings["max_consecutive_failures"]) is not int or settings["max_consecutive_failures"] < 1:
        raise ValueError("OCR server max_consecutive_failures must be at least 1")
    if not isinstance(settings["timeout_seconds"], (int, float)) or settings["timeout_seconds"] <= 0:
        raise ValueError("OCR server timeout_seconds must be positive")
    return settings


def identity(config: dict) -> dict:
    """What produced the readings. The URL is where it ran, not what it is, and stays out of the output."""
    settled = {key: value for key, value in config.items() if key != "url"}
    return {"engine": ENGINE, "model": config["model"],
            "config_sha256": hashlib.sha256(json.dumps(settled, sort_keys=True).encode()).hexdigest()}


def _clean(text: str) -> list[str]:
    text = re.sub(r"</tr>", "\n", text, flags=re.I)
    text = re.sub(r"</t[dh]>", " | ", text, flags=re.I)
    text = html.unescape(_MARKUP.sub("", text))
    rows = [re.sub(r"(?:\s*\|\s*)+$", "", row).strip() for row in text.split("\n")]
    return [row for row in rows if row]


def parse_blocks(raw: str, confidence: float = 0.0) -> list[dict]:
    """One line per printed row, each carrying its block's box; the model locates blocks, not rows."""
    marks = list(_BLOCK.finditer(raw or ""))
    if not marks:
        raise ServerReadError("reading is not in the block format")
    lines = []
    for mark, following in zip(marks, marks[1:] + [None]):
        x0, y0, x1, y1 = (int(mark[index]) for index in range(2, 6))
        if not (0 <= x0 < x1 <= 1000 and 0 <= y0 < y1 <= 1000):
            raise ServerReadError("reading has an invalid block box")
        body = raw[mark.end():following.start() if following else len(raw)]
        for row in _clean(body):
            lines.append({"text": row, "confidence": confidence, "bbox": [x0 / 1000, y0 / 1000, x1 / 1000, y1 / 1000],
                          "baseline_slope": 0.0, "words": [], "block_kind": mark[1], "bbox_scope": "block"})
    if not lines:
        raise ServerReadError("reading has no text")
    return lines


def _request(config: dict, png: bytes) -> tuple[str, float | None]:
    image = "data:image/png;base64," + base64.b64encode(png).decode()
    body = {**config["extra_body"], "model": config["model"], "max_tokens": config["max_tokens"], "stream": True,
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": image}},
                                                      {"type": "text", "text": config["prompt"]}]}]}
    request = urllib.request.Request(config["url"], data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # the server is on this machine's network
    limit = time.monotonic() + config["timeout_seconds"]
    chunks, logprobs, finish, ended = [], [], None, False
    try:
        with opener.open(request, timeout=config["timeout_seconds"]) as response:
            for raw in response:
                if time.monotonic() > limit:
                    raise ServerReadError("server exceeded the page time limit")
                line = raw.decode("utf-8").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    ended = True
                    break
                for choice in json.loads(data).get("choices") or []:
                    chunks.append((choice.get("delta") or {}).get("content") or "")
                    finish = choice.get("finish_reason") or finish
                    for token in (choice.get("logprobs") or {}).get("content") or []:
                        logprobs.append(float(token["logprob"]))
    except ServerReadError:
        raise
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as error:
        raise ServerReadError(f"{type(error).__name__}: {str(error)[:120]}") from error
    if finish == "length":
        raise ServerReadError("reading was cut off at the token limit")
    if not ended and finish != "stop":
        raise ServerReadError("stream ended before the reading was complete")
    confidence = math.exp(sum(logprobs) / len(logprobs)) if logprobs else None
    return "".join(chunks), confidence


def read_page(config: dict, page) -> dict:
    """A page reading with every key a local reading has."""
    image = page.to_image(resolution=config["render_dpi"], antialias=True).original
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    started = time.monotonic()
    raw, confidence = _request(config, buffer.getvalue())
    lines = parse_blocks(raw, confidence if confidence is not None else 0.0)
    return {"engine": ENGINE, "device_requested": "server", "cpu_intra_op_threads": None,
            "angle_classifier_requested": None, "angle_classifier_mode": "not_applicable", "device_used": "server",
            "engine_package_version": None, "recognition_model": config["model"], "recognition_model_sha256": None,
            "render_dpi": config["render_dpi"], "render_pixels": image.width * image.height, "render_capped": False,
            "recognition_languages": ["hi", "en"], "queue_wait_ms": 0,
            "execution_ms": round((time.monotonic() - started) * 1000),
            "text": "\n".join(line["text"] for line in lines), "lines": lines,
            "mean_confidence": confidence if confidence is not None else 0.0,
            "bbox_coordinates": "normalized top-left",
            "ocr_server": {"status": "read", "confidence_basis": "token_logprob" if confidence is not None else "not_reported"}}
