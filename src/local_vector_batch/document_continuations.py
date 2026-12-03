"""Source-bound cross-page candidates, without rewriting fragments or filling cells.

Geometry and lexical cues establish candidates for inspection, never verified
table identity, legal dependency or equivalent accounting periods.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from difflib import SequenceMatcher
from itertools import zip_longest
import re

from .document_blocks import digest, open_continued_sentence
from .table_headers import (
    OPEN_TOP_CONTINUATION_ROW, formula_header_symbols, numeric_continuation_cell,
    table_header_candidate,
)

FURNITURE = {'header', 'footer', 'whitespace', 'alternative_reading'}
CONTINUED = re.compile(r'\s*\(?\s*(?:continued|continuation|contd\.?|जारी)\s*\)?\s*', re.I)
# A short line or cell that says the table carries over; "in continuation of"
# body prose does not match.
MARKER = re.compile(r'\(\s*(?:continued|contd\.?|cont\.|जारी)[^)]{0,30}\)'
                    r'|\b(?:continued|contd)\b[\s.:…]*(?:(?:on|from|to|in|overleaf)\b.{0,30})?$', re.I)
HEADER_SIMILARITY = .9
TOTAL = re.compile(r'^\s*(?:grand\s+total|sub\s*total|total|कुल|योग)\b', re.I)


_VALUE = re.compile(r'\(?[-−]?\s*\d[\d,]*(?:\.\d+)?\s*%?\)?|[-–—]')
_TOTAL_LABEL = re.compile(r'(?:grand\s+|sub\s*)?total\b|कुल|योग', re.I)
VALUE_COLUMN_TOLERANCE = .04


def _line_key(line):
    return re.sub(r'\d+', '#', ' '.join(line.split())).casefold()


def _running_lines(pages):
    """Lines printed at the foot of at least half the pages, and three: a running footer, whatever block it became.
    A line with two or more decimal figures is a table row, not a footer."""
    seen = Counter()
    for page in pages.values():
        lines = [line for line in page.get('text', '').split('\n') if line.strip()]
        seen.update({_line_key(line) for line in lines[-3:] if len(re.findall(r'\d\.\d', line)) < 2})
    return {line for line, count in seen.items() if count >= max(3, len(pages) // 2)}


def _cell(value):
    return ' '.join(str(value or '').split())


def _data_start(table):
    """The first row that prints a worded label and a figure; the rows above it are the header."""
    for index, row in enumerate(table.get('cells', [])):
        values = [_cell(v) for v in row]
        labels = [v for v in values if v and not _VALUE.fullmatch(v)]
        if any(re.search(r'[^\W\d_]{3}', v) for v in labels) and any(v and _VALUE.fullmatch(v) for v in values):
            return index
    return None


def _figure_row(table):
    """Whether the first row is already figures (a fragment that repeats no header)."""
    return _data_start(table) == 0


def _header_words(table, end):
    return {word for row in table.get('cells', [])[:end] for v in row for word in re.findall(r'[\w-]+', _cell(v).casefold())}


def _value_columns(table, width):
    """Horizontal centres of the columns that carry figures, from the data rows' own cell boxes."""
    start = _data_start(table)
    if start is None or not width:
        return None
    centres = sorted((c['bbox'][0] + c['bbox'][2]) / 2 / width for c in table.get('cell_spans', [])
                     if c.get('bbox') and c.get('row', 0) >= start and _VALUE.fullmatch(_cell(c.get('text'))) and c.get('column', 0) > 0)
    columns = []
    for x in centres:
        if columns and x - columns[-1][-1] <= VALUE_COLUMN_TOLERANCE:
            columns[-1].append(x)
        else:
            columns.append([x])
    return [sum(group) / len(group) for group in columns] or None


def _has_total(table):
    return any(_TOTAL_LABEL.match(_cell(v)) for row in table.get('cells', []) for v in row[:3])


def _unfinished_total(a, b, root, widths):
    """A table that has no total yet, finished below by one with the same value columns and a total: split rules can
    give the two grids different raw columns. Returns b's first data row, or None when they are not one table."""
    if _has_total(a) or not _has_total(b):
        return None
    x, y = _value_columns(a, widths[0]), _value_columns(b, widths[1])
    if not x or not y or len(x) != len(y) or max(abs(i - j) for i, j in zip(x, y)) > VALUE_COLUMN_TOLERANCE:
        return None
    start, origin = _data_start(b), _data_start(root)
    if start is None or origin is None:
        return None
    if start and _header_words(b, start) != _header_words(root, origin):
        return None  # b prints a header of its own: only the same words repeat the earlier one
    return start


def _text(block):
    return ''.join(s['exact_quote'] for s in block['spans']).strip()


def _header(table):
    if table_header_candidate(table) is None:
        return None
    return [re.sub(r'\s+', ' ', str(v or '')).strip().casefold() for v in table['cells'][0]]


def _blank(value):
    return value is None or not str(value).strip()


def _is_marker(text):
    text = text.strip()
    return bool(text) and len(text) <= 80 and bool(CONTINUED.fullmatch(text) or MARKER.search(text))


def _header_similarity(origin, later):
    """Mean per-column similarity of two header rows, markers and punctuation ignored."""
    def norm(value):
        return re.sub(r'[\W_]+', '', MARKER.sub('', str(value or '')).casefold())
    if origin is None or later is None or len(origin) != len(later):
        return None
    if any(re.findall(r'\d+', MARKER.sub('', str(x or ''))) != re.findall(r'\d+', MARKER.sub('', str(y or ''))) for x, y in zip(origin, later)):
        return 0.0  # "Asset-9" and "Asset-10", or another year: a different header however alike the letters
    scores = [SequenceMatcher(None, norm(x), norm(y), autojunk=False).ratio() for x, y in zip(origin, later)]
    # One changed column is a different header even when the others agree.
    return round(sum(scores)/len(scores), 4) if scores and min(scores) >= .75 else 0.0


def _row_split(a, b, later_has_header):
    """A row whose leading cells end one page and whose remaining cells open the next.

    Only the complementary form is recognised: the earlier fragment keeps the
    row label, the later one starts with a blank label, and no column has text
    in both. Cells stay where they are; this is a pointer for a consumer.
    """
    rows_a, rows_b = a.get('cells', []), b.get('cells', [])
    index = 1 if later_has_header else 0
    if not rows_a or len(rows_b) <= index:
        return None
    last, first = rows_a[-1], rows_b[index]
    if not last or not first or _blank(last[0]) or not _blank(first[0]):
        return None
    if all(_blank(v) for v in first) or not any(_blank(v) for v in last):
        return None
    if any(not _blank(x) and not _blank(y) for x, y in zip_longest(last, first)):
        return None
    return dict(from_table_id=a['id'], from_row=len(rows_a)-1, to_table_id=b['id'], to_row=index,
                basis=['earlier_row_has_label_and_blank_cells', 'later_row_has_blank_label',
                       'no_column_filled_in_both_fragments'],
                association='row_fragments_referenced_not_merged')


def _columns(table, width):
    boxes = [c['bbox'] for c in table.get('cell_spans', []) if c.get('bbox')]
    if not boxes or not width:
        return None
    return sorted({round(float(x)/width, 5) for b in boxes for x in (b[0], b[2])})


def _formula_table_section(origin, later):
    """A merged section label can precede a numeric continuation row."""
    symbols = formula_header_symbols(origin)
    rows = later.get('cells', [])
    if not symbols or len(rows) < 2 or len(rows[1]) != len(symbols)+1:
        return False
    label, *values = rows[1]
    if _blank(label) or not all(isinstance(value, str) and numeric_continuation_cell(value) for value in values):
        return False
    return any(cell['row']==cell['column']==0 and cell.get('column_span')==len(symbols)+1
               and cell.get('row_span',1)==1 and cell.get('bbox') and not _blank(cell.get('text'))
               for cell in later.get('cell_spans', []))


def _marker(marker):
    value = marker.strip('(). ').casefold()
    if value.isdigit():
        return ('number', int(value))
    if len(value) == 1 and 'a' <= value <= 'z':
        return ('letter', ord(value))
    romans = ['i','ii','iii','iv','v','vi','vii','viii','ix','x']
    if value in romans:
        return ('roman', romans.index(value))
    return ('bullet', marker) if marker in ('•','▪','●','-','–') else None


def build_continuations(data):
    pages = {p['page']:p for p in data['pages']}
    layouts = {p['page']:p for p in data.get('layout', [])}
    blocks = data.get('document_blocks', {}).get('blocks', [])
    by_page = defaultdict(list)
    for block in blocks:
        if block['kind'] not in FURNITURE:
            for number in {s['page'] for s in block['spans']}:
                by_page[number].append(block)
    running = _running_lines(pages)

    def running_only(block):
        lines = [line for line in _text(block).split('\n') if line.strip()]
        return bool(lines) and all(_line_key(line) in running for line in lines)

    tables = defaultdict(list)
    for table in data.get('tables', []):
        tables[table['page']].append(table)
    links, unresolved, roots = [], [], {}

    def link(kind, before, after, first, second, basis, **extra):
        record = dict(kind=kind, from_id=before, to_id=after, from_page=first,
                      to_page=second, basis=basis, status='unreviewed_candidate',
                      source_pdf_sha256=data['source_pdf_sha256'],
                      page_text_sha256=[pages[first]['text_sha256'],pages[second]['text_sha256']],
                      publication_eligible=False, **extra)
        record['id'] = 'continuation-'+digest(record)[:24]
        links.append(record)

    for number in sorted(pages):
        following = number+1
        if following not in pages:
            continue
        left, right = layouts.get(number, {}), layouts.get(following, {})
        if tables[number] and tables[following]:
            a = max(tables[number], key=lambda t:(t.get('bbox') or [0,0,0,0])[3])
            b = min(tables[following], key=lambda t:(t.get('bbox') or [0,0,0,0])[1])
            reason = None
            ab, bb = a.get('bbox'), b.get('bbox')
            ac, bc = _columns(a,left.get('width')), _columns(b,right.get('width'))
            root = roots.get(a['id'], a)
            header, later_header = _header(root), _header(b)
            similarity = _header_similarity(header, later_header)
            repeated = similarity is not None and similarity >= HEADER_SIMILARITY
            above = [block for block in by_page[following]
                     if len({s['page'] for s in block['spans']})==1
                     and block.get('bbox') and bb and block['bbox'][3] <= bb[1]]
            below = [block for block in by_page[number]
                     if len({s['page'] for s in block['spans']})==1
                     and block.get('bbox') and ab and block['bbox'][1] >= ab[3] and not running_only(block)]
            marker_blocks = [block for block in above+below if _is_marker(_text(block))]
            first_row = b['cells'][0] if b.get('cells') else []
            marker_cells = [i for i, v in enumerate(first_row) if not _blank(v) and MARKER.search(str(v).strip())]
            marker = bool(marker_blocks or marker_cells)
            boundary = bool(ab and bb and left.get('height') and right.get('height')
                            and ab[3]/left['height'] >= .7 and bb[1]/right['height'] <= .25)
            geometry = bool(ac and bc)
            section = bool(boundary and geometry and _formula_table_section(root, b))
            if not ab or not bb or not left.get('height') or not right.get('height'):
                reason = 'source_geometry_unavailable'
            elif not (boundary or repeated or marker):
                reason = 'table_not_at_adjacent_page_boundary'
            elif max(map(len,a.get('cells',[])),default=0)!=max(map(len,b.get('cells',[])),default=0) \
                    or not a.get('cells') or not b.get('cells'):
                reason = 'column_count_differs'
            elif geometry and (len(ac)!=len(bc) or max(abs(x-y) for x,y in zip(ac,bc))>.012):
                reason = 'column_geometry_differs'
            elif any(TOTAL.match(str(v or '')) for v in a['cells'][-1]):
                reason = 'preceding_table_has_terminal_total'
            elif any(block not in marker_blocks for block in above+below):
                reason = 'intervening_body_content_or_new_section'
            if reason is None and header is None:
                reason = 'header_origin_not_established'
            if reason is None and later_header is not None and not (repeated or section):
                reason = 'new_or_conflicting_header'
            by_values = None
            if reason in ('column_count_differs', 'column_geometry_differs', 'new_or_conflicting_header', 'header_origin_not_established') \
                    and boundary and all(block in marker_blocks for block in above+below):
                by_values = _unfinished_total(a, b, root, (left.get('width'), right.get('width')))
                if by_values is not None:
                    reason = None
                    repeated = by_values > 0
            if reason:
                unresolved.append(dict(kind='table_boundary',from_id=a['id'],to_id=b['id'],
                                       from_page=number,to_page=following,reason=reason))
            else:
                roots[b['id']] = root
                first_data = by_values if by_values is not None else 1 if repeated or section else 0
                split = None if by_values is not None else _row_split(a, b, repeated or section)  # compared by raw column
                signals = ['matching_value_columns', 'total_only_on_later_page'] if by_values is not None else ['same_column_count']
                if geometry and by_values is None: signals.append('matching_column_boundaries')
                if repeated: signals.append('repeated_header')
                if section: signals.append('full_width_section_before_formula_table_values')
                if boundary: signals.append('page_foot_to_page_head')
                if marker: signals.append('continuation_marker')
                if b.get('detection_method') == OPEN_TOP_CONTINUATION_ROW:
                    signals.append('open_top_row_with_native_rulings')
                signals.append('no_intervening_body_content')
                basis = ['adjacent_pages']+(['boundary_geometry'] if boundary else [])+\
                        (['matching_column_boundaries'] if geometry else [])+['no_new_body_section']
                link('table_continuation_candidate',a['id'],b['id'],number,following,basis,
                     group_id='table-group-'+digest([data['source_pdf_sha256'],root['id']])[:24],
                     header_context=dict(table_id=root['id'],page=root['page'],row=0,
                                         table_version_id=root.get('table_version_id'),
                                         raw_cells=deepcopy(root['cells'][0]),
                                         association='source_reference_only_not_copied_into_fragment'),
                     repeated_header_candidate=repeated,
                     from_bbox=deepcopy(ab),to_bbox=deepcopy(bb),
                     continues_table_id=a['id'],origin_table_id=root['id'],
                     case='row_split' if split else 'header_repeated' if repeated else 'no_header',
                     signals=signals,header_similarity=similarity,
                     first_data_row=first_data,row_split=split,
                     continuation_markers=[dict(location='source_block',block_id=block['id'],
                                                page=block['spans'][0]['page'],text=_text(block))
                                           for block in marker_blocks]+
                                          [dict(location='first_row_cell',table_id=b['id'],row=0,column=i,
                                                text=str(first_row[i])) for i in marker_cells])

        if not by_page[number] or not by_page[following]:
            continue
        a, b = by_page[number][-1], by_page[following][0]
        if a['id']==b['id']:
            # Existing continuous paragraphs retain separate exact source spans.
            if a['kind'] in ('paragraph','list_item'):
                link('paragraph_continuation_candidate',a['id'],b['id'],number,following,
                     ['existing_source_parent_with_exact_spans'],
                     evidence=[deepcopy(s) for s in a['spans'] if s['page'] in (number,following)])
            continue
        ab, bb = a.get('bbox'), b.get('bbox')
        if not ab or not bb or not left.get('height') or not right.get('height'):
            continue
        if ab[3]/left['height']<.7 or bb[1]/right['height']>.25:
            continue
        if not a.get('parent_unit_ids') or a['parent_unit_ids']!=b.get('parent_unit_ids'):
            continue
        if abs(ab[0]-bb[0])>12 or a.get('quote_id')!=b.get('quote_id'):
            continue
        if a['kind']=='list_item' and b['kind']=='list_item':
            am, bm = _marker(a.get('marker','')), _marker(b.get('marker',''))
            romans=['i','ii','iii','iv','v','vi','vii','viii','ix','x']
            av,bv=(v.get('marker','').strip('(). ').casefold() for v in (a,b))
            if av in romans and bv in romans and romans.index(bv)==romans.index(av)+1:
                am,bm=('roman',romans.index(av)),('roman',romans.index(bv))
            if not am or not bm or am[0]!=bm[0]:
                continue
            if not (am[0]=='bullet' and am==bm or am[0]!='bullet' and bm[1]==am[1]+1):
                continue
            kind='list_continuation_candidate'
        elif a['kind'] in ('paragraph','list_item') and b['kind']=='paragraph':
            before, after = _text(a), _text(b)
            numbered=any(u['id'] in a['parent_unit_ids'] and re.fullmatch(r'\d+(?:\.\d+)*',str(u.get('label','')))
                         for u in data.get('structure',{}).get('units',[]))
            if not open_continued_sentence(before,after,numbered):
                continue
            kind='list_item_continuation_candidate' if a['kind']=='list_item' else 'paragraph_continuation_candidate'
        else:
            continue
        link(kind,a['id'],b['id'],number,following,
             ['adjacent_pages','shared_candidate_parent','boundary_geometry','compatible_indent_and_markers'],
             evidence=deepcopy(a['spans']+b['spans']))
    return dict(schema_version='pdf2data.continuations.v1',source_pdf_sha256=data['source_pdf_sha256'],
                links=links,unresolved_boundaries=unresolved,publication_eligible=False,
                policy='candidate links only; original fragments, headers, blanks and text unchanged')
