"""Account for visible ink the PDF itself draws as rules, shading or a reviewed publisher logo.

The native source-render check holds a page while any rendered ink lies outside native glyph boxes. Most of that ink
on held pages is table rules, page borders, shaded bars and the publisher's logo. This module explains a leftover ink
component only from the page's own objects, and only when the evidence is narrow:

- a drawn rule: at least ``inside_share_min`` of the component lies on dark *stroked* lines or rectangle edges, or on
  dark filled rectangles no wider than ``rule_max_width_pt``, and the component is thin (no pixel farther than
  ``rule_half_width_max_px`` from its edge). Curves are never rules, so text drawn as outlines stays unresolved.
- a filled rectangle: the component lies on a filled rectangle that is visible but not near-black (luminance between
  ``fill_min_luminance`` and ``dark_max_luminance``: grey or coloured shading) and is itself solid (``solid_fill_min``
  of its box). A near-black box can be a redaction over text, so it always stays unresolved.
- a registered logo: the component lies inside a placed image whose perceptual hash matches a reviewed logo entry for
  the page's publisher (or ``*``). Repetition alone is never evidence: only reviewed registry entries count.

Anything else stays unresolved. The policy lives in ``source_paint_policy.json``; its SHA-256 and the registry's are
recorded on every page that uses an explanation, so the main quality policy (and existing receipts) are unchanged.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

POLICY_PATH = Path(__file__).with_name("source_paint_policy.json")
REGISTRY_SCHEMA = "powerlex.heldloop.logo-registry.v1"


def load_paint_policy(path: Path | None = None) -> dict:
    raw = Path(path or POLICY_PATH).read_bytes()
    policy = json.loads(raw)
    if policy.get("schema") != "pdf2data.source-paint-policy.v1":
        raise ValueError("unsupported source paint policy")
    return {**policy, "policy_sha256": hashlib.sha256(raw).hexdigest()}


def load_logo_registry(path: Path | None) -> dict | None:
    """Reviewed logos by publisher: {'by_body': {body: [phash, ...]}, 'sha256': ...}; None when no registry."""
    path = path or os.environ.get("PDF2DATA_LOGO_REGISTRY")
    if not path or not Path(os.path.expanduser(str(path))).is_file():
        return None
    raw = Path(os.path.expanduser(str(path))).read_bytes()
    data = json.loads(raw)
    if data.get("schema") != REGISTRY_SCHEMA:
        raise ValueError("unsupported logo registry schema")
    by_body: dict[str, list[int]] = {}
    for entry in data.get("approved", []):
        by_body.setdefault(str(entry["body"]).upper(), []).extend(
            int(h) for h in [entry["phash"], *entry.get("variants", [])])
    return {"by_body": by_body, "sha256": hashlib.sha256(raw).hexdigest()}


def _luminance(colour) -> float:
    """0 = black, 1 = white, from a pdfplumber colour (gray, RGB or CMYK tuple); unset paint is black."""
    if colour is None:
        return 0.0
    if isinstance(colour, (int, float)):
        colour = (colour,)
    try:
        values = [float(v) for v in colour]
    except (TypeError, ValueError):
        return 0.0  # a pattern or named colour: treat as dark, never as invisible
    if len(values) == 1:
        return values[0]
    if len(values) == 3:
        r, g, b = values
        return .299 * r + .587 * g + .114 * b
    if len(values) == 4:
        c, m, y, k = values
        return .299 * (1 - c) * (1 - k) + .587 * (1 - m) * (1 - k) + .114 * (1 - y) * (1 - k)
    return 0.0


def paint_masks(source_page, shape, origin, scale, policy):
    """(rule_mask, fill_mask) as boolean arrays in render pixels, from lines and rectangles only (never curves)."""
    import cv2
    import numpy as np
    h, w = shape
    (ox, oy), (sx, sy) = origin, scale
    rules = np.zeros((h, w), np.uint8)
    fills = np.zeros((h, w), np.uint8)
    dark, thin = policy["dark_max_luminance"], policy["rule_max_width_pt"]

    def px(x, y):
        return int(round((x - ox) * sx)), int(round((y - oy) * sy))

    for line in getattr(source_page, "lines", []) or []:
        if line.get("stroke", True) is False or _luminance(line.get("stroking_color")) >= dark:
            continue
        width = float(line.get("linewidth") or 1)
        if width > thin:
            continue
        pts = line.get("pts") or [(line["x0"], line["top"]), (line["x1"], line["bottom"])]
        pts = [px(x, y) for x, y in pts]
        cv2.polylines(rules, [np.array(pts, np.int32)], False, 1, thickness=max(1, int(round(width * sx))))
    for rect in getattr(source_page, "rects", []) or []:
        x0, y0 = px(rect["x0"], rect["top"])
        x1, y1 = px(rect["x1"], rect["bottom"])
        rw, rh = rect["x1"] - rect["x0"], rect["bottom"] - rect["top"]
        if rect.get("stroke") and _luminance(rect.get("stroking_color")) < dark:
            width = float(rect.get("linewidth") or 1)
            if width <= thin:
                cv2.rectangle(rules, (x0, y0), (x1, y1), 1, thickness=max(1, int(round(width * sx))))
        fill_lum = _luminance(rect.get("non_stroking_color"))
        if rect.get("fill") and fill_lum < dark:
            if min(rw, rh) <= thin:
                rules[max(0, y0):max(0, y1) + 1, max(0, x0):max(0, x1) + 1] = 1
            elif fill_lum >= policy["fill_min_luminance"]:
                # shading; a near-black filled box (a possible redaction) is never explained
                fills[max(0, y0):max(0, y1) + 1, max(0, x0):max(0, x1) + 1] = 1
    k = np.ones((2 * policy["dilate_px"] + 1,) * 2, np.uint8)
    return cv2.dilate(rules, k).astype(bool), cv2.dilate(fills, k).astype(bool)


def phash(gray) -> int | None:
    """64-bit DCT perceptual hash of a grey crop (the same function the reviewed registry was built with)."""
    import cv2
    import numpy as np
    if gray is None or gray.size == 0 or min(gray.shape) < 4:
        return None
    d = cv2.dct(np.float32(cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA)))[:8, :8].flatten()[1:]
    return int("".join("1" if v > np.median(d) else "0" for v in d), 2)


def logo_mask(source_page, gray, origin, scale, registry, publisher, policy):
    """Boolean mask of placed images that match a reviewed logo of this publisher (or '*'); plus the match records."""
    import cv2
    import numpy as np
    h, w = gray.shape
    mask = np.zeros((h, w), np.uint8)
    matches = []
    if not registry or not publisher:
        return mask.astype(bool), matches
    hashes = registry["by_body"].get(str(publisher).upper(), []) + registry["by_body"].get("*", [])
    if not hashes:
        return mask.astype(bool), matches
    (ox, oy), (sx, sy) = origin, scale
    page_area = float(h * w)
    for image in getattr(source_page, "images", []) or []:
        x0, y0 = int((image["x0"] - ox) * sx), int((image["top"] - oy) * sy)
        x1, y1 = int((image["x1"] - ox) * sx) + 1, int((image["bottom"] - oy) * sy) + 1
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
        if x1 <= x0 or y1 <= y0 or (x1 - x0) * (y1 - y0) / page_area > policy["logo_max_page_fraction"]:
            continue
        value = phash(gray[y0:y1, x0:x1])
        if value is None:
            continue
        best = min(bin(value ^ c).count("1") for c in hashes)
        if best <= policy["logo_hash_distance"]:
            mask[y0:y1, x0:x1] = 1
            matches.append({"bbox_pixels": [x0, y0, x1, y1], "phash_distance": best})
    k = np.ones((2 * policy["dilate_px"] + 1,) * 2, np.uint8)
    return cv2.dilate(mask, k).astype(bool), matches


def classify_component(component, rules, fills, logos, policy) -> str | None:
    """Why this leftover ink component is drawn by the page itself, or None. All arrays are the component's box."""
    import cv2
    import numpy as np
    n = int(component.sum())
    if not n:
        return None
    need = policy["inside_share_min"]
    if (component & logos).sum() / n >= need:
        return "registered_publisher_logo"
    if (component & rules).sum() / n >= need:
        # pad with blank pixels: a crop that is all ink has no zero pixel, and its distances would be unbounded
        padded = np.pad(component.astype(np.uint8), 1)
        half = cv2.distanceTransform(padded, cv2.DIST_L2, 3).max()
        if half <= policy["rule_half_width_max_px"]:
            return "drawn_rule"
    if (component & fills).sum() / n >= need and n >= policy["solid_fill_min"] * component.size:
        return "filled_rectangle"
    return None
