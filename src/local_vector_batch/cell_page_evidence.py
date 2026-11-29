"""Bind complete physical-cell text to exact selected-page glyph positions."""

from hashlib import sha256
import math


def cell_page_spans(text, bbox, layout, page):
    """Return complete visible-text spans, or no binding when alignment is incomplete."""
    if not text or not bbox or len(bbox) != 4:
        return []
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in bbox):
        return []
    selected = page['text']
    if layout.get('page') != page['page'] or layout.get('page_text_sha256') != page['text_sha256']:
        return []
    if sha256(selected.encode()).hexdigest() != page['text_sha256']:
        return []
    glyphs = layout.get('glyphs', [])
    stream = ''.join(g.get('text', '') for g in glyphs)
    if stream != layout.get('glyph_stream_text'):
        return []
    offsets, offset = {}, 0
    for index, glyph in enumerate(glyphs):
        box = glyph.get('bbox', [])
        if len(box) != 4:
            return []
        # A glyph crossing a cell edge cannot disambiguate that cell.
        inside = bbox[0] <= box[0] <= box[2] <= bbox[2] and bbox[1] <= box[1] <= box[3] <= bbox[3]
        for char in glyph.get('text', ''):
            if inside and not char.isspace():
                offsets[offset] = index
            offset += 1
    from .document_blocks import glyph_lines
    import re
    groups = glyph_lines(layout)
    compact = lambda value: ''.join(char for char in value if not char.isspace())
    selected_lines = {}
    for line in re.finditer(r'[^\n]+', selected):
        selected_lines.setdefault(compact(line[0]), []).append(line)
    group_keys = [compact(''.join(g['text'] for g in group)) for group in groups]
    glyph_ids = {id(glyph): index for index, glyph in enumerate(glyphs)}
    glyph_offsets = []
    start = 0
    for glyph in glyphs:
        glyph_offsets.append(start)
        start += len(glyph['text'])
    matched = {}
    for group, key in zip(groups, group_keys):
        if group_keys.count(key) != 1 or len(selected_lines.get(key, [])) != 1:
            continue
        line = selected_lines[key][0]
        visible = [(glyph_ids[id(g)], char_index) for g in group
                   for char_index, char in enumerate(g['text']) if not char.isspace()]
        positions = [line.start() + i for i, char in enumerate(line[0]) if not char.isspace()]
        for (index, char_index), target in zip(visible, positions):
            position = glyph_offsets[index] + char_index
            if position in offsets:
                if target in matched:
                    return []
                matched[target] = (position, index)
    if len(matched) != len(offsets):
        return []
    raw_positions = [i for i, char in enumerate(text) if not char.isspace()]
    page_positions = sorted(matched)
    if not raw_positions or ''.join(text[i] for i in raw_positions) != ''.join(selected[i] for i in page_positions):
        return []
    spans = []
    for raw_pos, page_pos in zip(raw_positions, page_positions):
        glyph_pos, glyph_index = matched[page_pos]
        if spans and spans[-1]['char_start'] + spans[-1]['char_length'] == page_pos and spans[-1]['cell_char_start'] + spans[-1]['char_length'] == raw_pos:
            span = spans[-1]
            span['char_length'] += 1
            span['exact_quote'] += selected[page_pos]
            span['glyph_indexes'].append(glyph_index)
            span['glyph_offsets'].append(glyph_pos)
        else:
            spans.append(dict(char_start=page_pos, char_length=1, exact_quote=selected[page_pos],
                              cell_char_start=raw_pos, offset_encoding='unicode_codepoint',
                              glyph_indexes=[glyph_index], glyph_offsets=[glyph_pos]))
    return spans
