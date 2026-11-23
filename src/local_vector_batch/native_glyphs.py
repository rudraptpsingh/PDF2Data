"""One canonical view of a page's native glyphs, decided from glyph geometry only.

Two source artefacts corrupt pdfplumber's text. A run painted twice at the same
position reads as doubled characters. A space whose box lies inside the previous
glyph sorts between two touching glyphs and splits their token. Clean pages are
returned unchanged, so their text and hashes stay byte-identical.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict

MAX_DUPLICATE_OFFSET_POINTS = .2
MAX_DUPLICATE_OFFSET_WIDTH = .1
ZERO_WIDTH_OFFSET_POINTS = .01
MIN_LINE_OVERLAP = .5
MAX_SPACE_ORIGIN_OFFSET_POINTS = .3
MAX_SPACE_ORIGIN_OFFSET_WIDTH = .1
MAX_TOKEN_GAP_EM = .1


def _visible(char) -> bool:
    return bool(str(char.get('text', '')).strip())


def _same_line(a, b) -> bool:
    height = min(a['bottom'] - a['top'], b['bottom'] - b['top'])
    return height > 0 and min(a['bottom'], b['bottom']) - max(a['top'], b['top']) >= MIN_LINE_OVERLAP * height


def _is_overprint(kept, char) -> bool:
    if kept.get('upright') != char.get('upright') or abs(float(kept['size']) - float(char['size'])) > .01:
        return False
    width = min(kept['x1'] - kept['x0'], char['x1'] - char['x0'])
    limit = ZERO_WIDTH_OFFSET_POINTS if width <= 0 else min(MAX_DUPLICATE_OFFSET_POINTS, MAX_DUPLICATE_OFFSET_WIDTH * width)
    return all(abs(kept[key] - char[key]) <= limit for key in ('x0', 'x1', 'top', 'bottom'))


def overprinted_glyphs(chars) -> set[int]:
    """Indexes of later copies of the same character painted at the same position."""
    groups = defaultdict(list)
    for index, char in enumerate(chars):
        if _visible(char):
            groups[char['text']].append(index)
    duplicates = set()
    for indexes in groups.values():
        kept = []
        for index in sorted(indexes, key=lambda i: (chars[i]['x0'], i)):
            char = chars[index]
            while kept and char['x0'] - chars[kept[0]]['x0'] > MAX_DUPLICATE_OFFSET_POINTS:
                kept.pop(0)
            if any(_is_overprint(chars[other], char) for other in kept):
                duplicates.add(index)
            else:
                kept.append(index)
    # Equal boxes prove nothing for a zero-advance glyph: a font without widths stacks
    # every character at one origin. Trust one only inside a proven overprinted run.
    proven = {i for i in duplicates if chars[i]['x1'] > chars[i]['x0']}
    for index in sorted(duplicates - proven):
        previous = next((i for i in range(index - 1, -1, -1) if _visible(chars[i])), None)
        if previous in proven:
            proven.add(index)
    return proven


def spaces_inside_tokens(chars, ignored=frozenset()) -> set[int]:
    """Indexes of spaces at the origin of, and inside, a glyph touching the next glyph."""
    visible = sorted((c for i, c in enumerate(chars) if _visible(c) and i not in ignored), key=lambda c: c['x0'])
    starts = [c['x0'] for c in visible]
    widest = max((c['x1'] - c['x0'] for c in visible), default=0)
    found = set()
    for index, space in enumerate(chars):
        width = space['x1'] - space['x0']
        if _visible(space) or width <= 0 or not space.get('upright', True):
            continue
        stop = bisect_right(starts, space['x0'])
        for left in reversed(visible[:stop]):
            if space['x0'] - left['x0'] > widest:
                break
            if space['x0'] >= left['x1'] or not _same_line(left, space):
                continue
            # The space must sit at the glyph's own origin and end inside it. Legacy-font
            # word spaces also overlap glyphs, but start mid-glyph or overhang the next one.
            offset = space['x0'] - left['x0']
            if offset > min(MAX_SPACE_ORIGIN_OFFSET_POINTS, MAX_SPACE_ORIGIN_OFFSET_WIDTH * (left['x1'] - left['x0'])):
                continue
            if space['x1'] > left['x1'] + .01:
                continue
            following = (c for c in visible[stop:] if c['x0'] >= left['x1'] - MAX_TOKEN_GAP_EM * float(left['size'])
                         and _same_line(left, c))
            right = next(following, None)
            if right is not None and abs(right['x0'] - left['x1']) <= MAX_TOKEN_GAP_EM * min(float(left['size']), float(right['size'])):
                found.add(index)
                break
    return found


def glyph_artifacts(chars) -> dict[str, set[int]]:
    duplicates = overprinted_glyphs(chars)
    return {'overprinted': duplicates, 'token_spaces': spaces_inside_tokens(chars, duplicates)}


def canonical_native_page(page):
    """Return `page` itself when clean, otherwise a filtered view without the artefacts."""
    chars = page.chars
    artifacts = glyph_artifacts(chars)
    removed = {id(chars[index]) for group in artifacts.values() for index in group}
    if not removed:
        return page
    return page.filter(lambda item: item.get('object_type') != 'char' or id(item) not in removed)
