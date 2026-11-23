"""Send Devanagari lines of a page to the Devanagari recognizer and keep Latin lines on the English one.

The English model turns Hindi into confident Latin noise, so its text and confidence cannot reveal a Hindi line. The
printed shape can: Devanagari words hang from a continuous headline (shirorekha) in the upper part of the line. A page
with no such line never loads the second model. The headline only selects a page for a second reading; each line's
script is then decided by what the Devanagari recognizer read there.
"""
from __future__ import annotations

import re
from collections import Counter

import numpy as np

ROUTING_VERSION = "devanagari-headline.v2"
MIN_RUN_HEIGHTS = .8           # a headline run is at least this many text heights long
MIN_HEADLINE_INK = .25         # share of the line's inked width covered by such runs
MAX_HEADLINE_THICKNESS = .3    # of the text height; a solid band is not a headline
MIN_STEM_SHARE = .1            # of the headline's columns continuing into every row just below it
MIN_DEVANAGARI_SHARE = .2   # of a reading's letters: "भारत सरकार/ Government of India" is one printed line
MIN_DEVANAGARI_LETTERS = 3
MIN_SPLICE_CONFIDENCE = .75
MAX_CONFIRM_LINES = 24         # headline lines read to confirm Devanagari before a second page pass
WEAK_LATIN_CONFIDENCE = .8     # an English reading below this may be Hindi the headline test missed (small mastheads)
MIN_WEAK_LINE_CONFIDENCE = .85 # the Devanagari reading must be at least this sure to replace such a line


def _runs(row: np.ndarray) -> list[int]:
    edges = np.flatnonzero(np.diff(np.concatenate(([0], row.astype(np.int8), [0]))))
    return [int(end - start) for start, end in zip(edges[::2], edges[1::2])]


def _otsu(gray: np.ndarray) -> int:
    counts = np.bincount(gray.ravel(), minlength=256).astype(float)
    total, weighted = counts.sum(), np.dot(np.arange(256), counts)
    below = np.cumsum(counts)
    below_sum = np.cumsum(counts * np.arange(256))
    above = total - below
    with np.errstate(divide="ignore", invalid="ignore"):
        between = below * above * (below_sum / below - (weighted - below_sum) / above) ** 2
    return int(np.nanargmax(between))


def has_headline(gray: np.ndarray) -> bool:
    """A long ink row near the top of the text, thin, with stems hanging from it (a table rule has a gap below it)."""
    if gray.shape[0] < 8:
        return False
    if int(gray.min()) == int(gray.max()):
        return False   # no ink contrast, and Otsu's threshold is undefined
    ink = gray <= _otsu(gray)
    columns = np.flatnonzero(ink.any(axis=0))
    rows = np.flatnonzero(ink.any(axis=1))
    if not len(columns) or not len(rows):
        return False
    top, bottom = int(rows[0]), int(rows[-1]) + 1
    text_height = bottom - top
    inked_width = int(columns[-1] - columns[0] + 1)
    if text_height < 6:
        return False
    best_cover, best_row = 0.0, None
    for y in range(top, top + max(1, int(text_height * .5))):
        runs = _runs(ink[y])
        cover = sum(run for run in runs if run >= text_height * MIN_RUN_HEIGHTS) / inked_width
        if cover > best_cover:
            best_cover, best_row = cover, y
    if best_row is None or best_cover < MIN_HEADLINE_INK:
        return False
    mask = ink[best_row]
    thickness = 1
    while best_row + thickness < bottom and (ink[best_row + thickness] & mask).sum() >= .6 * mask.sum():
        thickness += 1
    if thickness / text_height > MAX_HEADLINE_THICKNESS:
        return False
    band = ink[best_row + thickness:best_row + thickness + max(2, int(.3 * text_height))]
    return bool(len(band)) and min((row & mask).sum() / mask.sum() for row in band) >= MIN_STEM_SHARE


def devanagari_candidates(image, lines: list[dict]) -> list[int]:
    gray = np.asarray(image.convert("L"), dtype=np.uint8)
    height, width = gray.shape
    found = []
    for index, line in enumerate(lines):
        left, top, right, bottom = line["bbox"]
        crop = gray[max(0, int(top * height)):min(height, int(bottom * height) + 1),
                    max(0, int(left * width)):min(width, int(right * width) + 1)]
        if crop.size and has_headline(crop):
            found.append(index)
    return found


def devanagari_share(text: str) -> float:
    letters = [char for char in text if char.isalpha() or "ऀ" <= char <= "ॿ"]
    return sum("ऀ" <= char <= "ॿ" for char in letters) / len(letters) if letters else 0.0


def reads_devanagari(text: str) -> bool:
    return devanagari_share(text) >= MIN_DEVANAGARI_SHARE and sum("\u0900" <= char <= "\u097f" for char in text) >= MIN_DEVANAGARI_LETTERS


def weak_latin_lines(lines: list[dict]) -> list[int]:
    """Lines the English model was unsure of and that hold no Devanagari yet."""
    return [index for index, line in enumerate(lines) if line["confidence"] < WEAK_LATIN_CONFIDENCE
            and line["text"].strip() and not any("\u0900" <= char <= "\u097f" for char in line["text"])]


def replace_weak_lines(lines: list[dict], indexes: list[int], readings: list[tuple[str, float]]) -> tuple[list[dict], int]:
    """Take the Devanagari reading of a weak line only when it is confident; every other line stays as read."""
    kept, replaced = list(lines), 0
    for index, (text, confidence) in zip(indexes, readings):
        if reads_devanagari(text) and confidence >= MIN_WEAK_LINE_CONFIDENCE and confidence > lines[index]["confidence"]:
            kept[index] = {**lines[index], "text": text, "confidence": confidence, "words": []}
            replaced += 1
    return kept, replaced


def _overlap(first: list[float], second: list[float]) -> float:
    width = min(first[2], second[2]) - max(first[0], second[0])
    height = min(first[3], second[3]) - max(first[1], second[1])
    if width <= 0 or height <= 0:
        return 0.0
    smaller = min((first[2] - first[0]) * (first[3] - first[1]), (second[2] - second[0]) * (second[3] - second[1]))
    return width * height / smaller if smaller > 0 else 0.0


def merge_script_readings(english: list[dict], devanagari: list[dict]) -> tuple[list[dict], dict]:
    """One line per printed line: Devanagari where that model read Devanagari, the English reading elsewhere."""
    hindi = [line for line in devanagari if devanagari_share(line["text"]) >= MIN_DEVANAGARI_SHARE
             and sum("\u0900" <= char <= "\u097f" for char in line["text"]) >= MIN_DEVANAGARI_LETTERS]
    latin = [line for line in english if not any(_overlap(line["bbox"], kept["bbox"]) >= .5 for kept in hindi)]
    # A Latin or numeric line only the second pass detected is still ink on the page.
    extra = [line for line in devanagari if line not in hindi
             and not any(_overlap(line["bbox"], kept["bbox"]) >= .5 for kept in [*hindi, *latin])]
    merged = sorted([*hindi, *latin, *extra], key=lambda line: (line["bbox"][1], line["bbox"][0]))
    return merged, {"latin_lines": len(latin) + len(extra), "devanagari_lines": len(hindi)}


def _numbers(text: str) -> Counter:
    return Counter(re.findall(r"\d+", text.replace(",", "")))


def _devanagari(text: str) -> int:
    return sum("\u0900" <= char <= "\u097f" for char in text)


def splice_devanagari_lines(text: str, native_lines: list[dict], reading: list[dict]) -> tuple[str, list[dict]]:
    """Replace scrambled native Hindi lines with the OCR line at the same place, keeping native English and numbers.

    A line changes only when OCR is confident, keeps the line's numbers exactly and holds most of its Hindi.
    """
    repairs = []
    for source in native_lines:
        if not _devanagari(source["text"]) or source["text"] not in text:
            continue
        matches = sorted((line for line in reading if _overlap(source["bbox"], line["bbox"]) >= .5),
                         key=lambda line: line["bbox"][0])
        if not matches or min(line["confidence"] for line in matches) < MIN_SPLICE_CONFIDENCE:
            continue
        replacement = " ".join(line["text"].strip() for line in matches)
        if (_numbers(replacement) != _numbers(source["text"])
                or _devanagari(replacement) < .7 * _devanagari(source["text"]) or replacement == source["text"]):
            continue
        text = text.replace(source["text"], replacement, 1)
        repairs.append({"native": source["text"], "replacement": replacement,
                        "confidence": round(min(line["confidence"] for line in matches), 4)})
    return text, repairs
