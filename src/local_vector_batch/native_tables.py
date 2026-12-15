"""Native table candidates from actual rulings, not text background rectangles."""
from __future__ import annotations
import unicodedata
import re
import hashlib
import json
from collections import Counter
from .table_headers import OPEN_TOP_CONTINUATION_ROW, numeric_continuation_cell, table_header_candidate


def is_ruling_object(obj: dict) -> bool:
    if obj.get('object_type')!='rect':return True
    if obj.get('stroke'):return True
    # PDF producers often emit a filled shading rectangle behind EVERY text
    # line. Its edges are not table borders. Keep thin dark filled rules only.
    color=obj.get('non_stroking_color',0)
    if isinstance(color,(int,float)):dark=color<.35
    elif isinstance(color,(tuple,list)) and len(color)==3:dark=max(color)<.35
    elif isinstance(color,(tuple,list)) and len(color)==4:dark=color[3]>.65
    else:dark=False
    return dark and min(obj.get('width',0),obj.get('height',0))<=2


def find_native_tables(page, *, white_fill_candidates=None):
    filtered=page.filter(is_ruling_object) if hasattr(page,'filter') else page
    found=list(filtered.find_tables())
    if filtered is not page:
        # Preserve a raw candidate if filtering did not explain its region.
        # This prevents a light/colored true grid from silently disappearing.
        for candidate in page.find_tables():
            x0,y0,x1,y1=candidate.bbox
            if not any(t.bbox[0]-.5<=x0 and t.bbox[1]-.5<=y0 and t.bbox[2]+.5>=x1 and t.bbox[3]+.5>=y1 for t in found):
                candidate._powerlex_detection='unresolved_raw_candidate_no_filtered_ruling_match'
                if white_fill_candidates is not None:
                    proof=white_fill_single_column_proof(page,candidate)
                    if proof is not None:white_fill_candidates.append(proof)
                found.append(candidate)
        found = [_recover_open_continuation_row(page, filtered, table) for table in found]
    return found


def _row_columns(row):
    if len(row.cells) < 2 or any(cell is None for cell in row.cells):
        return None
    columns = [(cell[0], cell[2]) for cell in row.cells]
    if any(abs(left[1] - right[0]) > 1.5 for left, right in zip(columns, columns[1:])):
        return None
    return columns


def _recover_open_continuation_row(page, filtered, table):
    """Keep the printed cells above a continuation grid's first horizontal rule."""
    if (getattr(table, '_powerlex_detection', None) or getattr(page, 'page_number', 1) < 2
            or table.bbox[1] > page.height * .12):
        return table
    columns = _row_columns(table.rows[0])
    if not columns:
        return table
    first_row = table.rows[0].cells
    bottom = table.bbox[1]
    row_height = min(cell[3] - cell[1] for cell in first_row)
    boundaries = [columns[0][0], *(right for _, right in columns)]
    # Each visible vertical ruling must extend upward by a comparable amount
    # from the first detected row and reach the same physical top.
    tops = []
    for x in boundaries:
        starts = [edge['top'] for edge in filtered.vertical_edges
                  if abs(edge['x0'] - x) <= 1.5 and edge['bottom'] >= bottom - 1.5
                  and row_height * .65 <= bottom - edge['top'] <= row_height * 1.35]
        if not starts:
            return table
        tops.append(min(starts))
    if max(tops) - min(tops) > 1.5:
        return table
    top = max(tops)
    previous = page.pdf.pages[page.page_number - 2]
    previous_tables = previous.filter(is_ruling_object).find_tables()
    matching = []
    for prior in previous_tables:
        prior_columns = _row_columns(prior.rows[-1])
        if (prior.bbox[3] >= previous.height * .88 and prior_columns
                and len(prior_columns) == len(columns)
                and all(abs(left - prior_left) <= 1.5 and abs(right - prior_right) <= 1.5
                        for (left, right), (prior_left, prior_right) in zip(columns, prior_columns))):
            matching.append(prior)
    if len(matching) != 1:
        return table
    added_cells = [(left, top, right, bottom) for left, right in columns]
    recovered = type(table)(table.page, added_cells + table.cells)
    row = recovered.extract()[0]
    if (any(not value or len(value.splitlines()) != 1 for value in row)
            or not any(numeric_continuation_cell(value) for value in row)):
        return table
    recovered._powerlex_detection = OPEN_TOP_CONTINUATION_ROW
    return recovered


def candidate_source_diagnostic(page, found):
    """Expose the source objects behind a candidate, without approving a table."""
    box=list(found.bbox)
    def intersects(obj):
        return min(box[2],obj['x1'])+.5>=max(box[0],obj['x0']) and min(box[3],obj['bottom'])+.5>=max(box[1],obj['top'])
    def record(obj):
        return {'bbox':[float(obj[k])for k in ('x0','top','x1','bottom')],
                **{k:obj.get(k)for k in ('object_type','stroke','fill','linewidth','stroking_color','non_stroking_color')}}
    rects=[r for r in page.rects if intersects(r)]
    lines=[r for r in page.lines if intersects(r)]
    curves=[r for r in page.curves if intersects(r)]
    return {'contract_version':'pdf2data.native-table-candidate-source-diagnostic.v1',
            'detection_method':getattr(found,'_powerlex_detection','source_rulings_excluding_fill_only_text_shading'),
            'bbox':box,'intersecting_rectangles':[record(r)for r in rects],
            'fill_only_rectangles_excluded_by_ruling_filter':sum(not is_ruling_object(r)for r in rects),
            'retained_ruling_rectangles':sum(is_ruling_object(r)for r in rects),
            'intersecting_lines':[record(r)for r in lines],
            'intersecting_curves':[record(r)for r in curves],
            'source_quality_clearance':False,'semantic_table_proven':False}


def white_paint(color) -> bool:
    """Exact white in grey, RGB or CMYK: paint that is invisible on a white page."""
    if isinstance(color,(int,float)):return color==1
    if isinstance(color,(tuple,list)):
        return (len(color)in(1,3) and all(c==1 for c in color))or(len(color)==4 and all(c==0 for c in color))
    return False


def invisible_rectangle(obj: dict) -> bool:
    """A filled, unstroked, exactly white rectangle: Word's paragraph shading, never a visible table border."""
    return obj.get('object_type','rect')=='rect' and bool(obj.get('fill')) and not obj.get('stroke') and white_paint(
        obj.get('non_stroking_color'))


def invisible_fill_candidate(page, table: dict):
    """Fresh source check that a retained single-column raw candidate is paragraph shading, not a table.

    The detector keeps raw candidates that real rulings do not explain, so a faint true grid is never lost. In a
    candidate drawn only by invisible rectangles, or a single-column candidate whose rectangles are all either invisible (white fill, no stroke: Word's
    per-paragraph shading, which spans several text lines) or thin horizontal bars (heading underlines, the footer
    rule), and which holds no line or curve, nothing draws a column: it is prose read top to bottom. Any vertical
    rule, visible box, line or curve keeps it a table. Cached labels grant nothing; the original page objects decide.
    Returns the record or None.
    """
    if table.get('detection_method')!='unresolved_raw_candidate_no_filtered_ruling_match' or not table.get('bbox'):
        return None
    x0,y0,x1,y1=table['bbox']
    def inside(obj):
        return min(x1,obj['x1'])+.5>=max(x0,obj['x0']) and min(y1,obj['bottom'])+.5>=max(y0,obj['top'])
    rects=[r for r in page.rects if inside(r)]
    white=[r for r in rects if invisible_rectangle(r)]
    bars=[r for r in rects if not invisible_rectangle(r) and horizontal_bar(r)]
    if not white or len(white)+len(bars)!=len(rects):return None
    if bars and table.get('column_count')!=1:return None  # a bar beside columns could be a real table's rule
    if table.get('column_count')!=1 and any(
            min(r['bottom'],q['bottom'])-max(r['top'],q['top'])>1 for i,r in enumerate(white) for q in white[i+1:]):
        return None  # fills side by side in one row band shade cells of a borderless table, not paragraphs
    if any(inside(o) for o in [*page.lines,*page.curves]):return None
    return {'table_id':table.get('id'),'bbox':[float(v)for v in table['bbox']],'white_rectangles':len(white),
            'horizontal_bars':[[round(float(r[k]),2)for k in('x0','top','x1','bottom')]for r in bars],
            'basis':'single_column_paragraph_shading_without_vertical_rules'}


HORIZONTAL_BAR_MAX_HEIGHT_PT=4.0


def horizontal_bar(obj: dict) -> bool:
    """A thin, wide, unstroked bar (underline or footer rule): it separates rows, never columns."""
    height,width=float(obj['bottom'])-float(obj['top']),float(obj['x1'])-float(obj['x0'])
    return not obj.get('stroke') and bool(obj.get('fill')) and height<=HORIZONTAL_BAR_MAX_HEIGHT_PT and width>=10*max(height,.1)


def white_fill_beneath_text(page) -> bool:
    """No white fill is painted after (over) a glyph it covers, walking the page's content stream in paint order.

    pdfplumber's layout (opened without laparams, as the gate does) keeps characters and paths in the order the page
    paints them. Any white fill drawn on top of text hides that text while the text layer still reads it, so such a
    page never counts as plain shading.
    """
    from pdfminer.layout import LTChar, LTCurve, LTContainer
    painted = []

    def walk(obj):
        for child in obj:
            if isinstance(child, LTChar):
                if child.get_text().strip():
                    painted.append((child.x0, child.y0, child.x1, child.y1))
            elif isinstance(child, LTCurve):  # rectangles, lines and any other filled path
                if child.fill and not child.stroke and white_paint(child.non_stroking_color):
                    if any(min(child.x1, x1) - max(child.x0, x0) > .5 and min(child.y1, y1) - max(child.y0, y0) > .5
                           for x0, y0, x1, y1 in painted):
                        return False
            elif isinstance(child, LTContainer):
                if walk(child) is False:
                    return False
        return True

    return walk(page.layout)


def white_fill_single_column_proof(page, found):
    """Classify an invisible fill grid, retaining its complete raw evidence.

    This does not classify semantic tables. Multi-column or ambiguous candidates
    and any visible ruling/path evidence retain the ordinary table review gate.
    """
    if getattr(found,'_powerlex_detection',None)!='unresolved_raw_candidate_no_filtered_ruling_match':return None
    rows=getattr(found,'rows',[])
    if len(rows)<2 or any(len(row.cells)!=1 or row.cells[0] is None for row in rows):return None
    boxes=[list(row.cells[0])for row in rows]
    diagnostic=candidate_source_diagnostic(page,found)
    rects=diagnostic['intersecting_rectangles']
    if (len(rects)!=len(boxes) or diagnostic['retained_ruling_rectangles'] or
            diagnostic['intersecting_lines'] or diagnostic['intersecting_curves']):return None
    if any(not r['fill']or r['stroke']or not white_paint(r['non_stroking_color'])for r in rects):return None
    matching=[];used=set();glyph_counts=[]
    for box in boxes:
        matches=[i for i,r in enumerate(rects)if max(abs(a-b)for a,b in zip(box,r['bbox']))<=.5]
        if len(matches)!=1 or matches[0]in used:return None
        used.add(matches[0]);matching.append(matches[0])
        glyphs=[g for g in page.chars if g.get('text','').strip()and
                box[0]<= (g['x0']+g['x1'])/2 <=box[2]and box[1]<=(g['top']+g['bottom'])/2<=box[3]]
        if not glyphs:return None
        # Each white rectangle must cover one physical text baseline, not a
        # multiline cell or a list whose row relationship is still ambiguous.
        if max(g['top']for g in glyphs)-min(g['top']for g in glyphs)>2:return None
        glyph_counts.append(len(glyphs))
    cells=found.extract()
    if len(cells)!=len(boxes)or any(len(row)!=1 or not isinstance(row[0],str)or not row[0].strip()for row in cells):return None
    return {'contract_version':'pdf2data.white-fill-single-column-candidate.v1',
            'bbox':[float(v)for v in found.bbox], 'raw_cells':cells,
            'source_cell_boxes':boxes,'source_rectangle_membership':matching,'nonempty_glyph_counts':glyph_counts,
            'source_object_diagnostic':diagnostic,'bbox_tolerance_points':.5,
            'disposition':'not_a_visible_source_ruling_grid_raw_observation_retained',
            'source_quality_clearance':False,'semantic_table_proven':False}


def resolve_cached_candidates(page, archived):
    """Recompute exclusions from original objects; cached labels grant no proof."""
    excluded=[]
    find_native_tables(page,white_fill_candidates=excluded)
    resolved=[]
    for table in archived:
        matches=[p for p in excluded if [round(v,2)for v in p['bbox']]==[round(v,2)for v in table['bbox']]
                 and p['raw_cells']==table['cells'] and len(p['source_cell_boxes'])==table.get('row_count')
                 and table.get('column_count')==1
                 and [[round(v,2)for v in box]for box in p['source_cell_boxes']]==[c['bbox']for c in table.get('cell_spans',[])]]
        if len(matches)==1:
            resolved.append({'archived_table_id':table['id'],
                'archived_table_sha256':hashlib.sha256(json.dumps(table,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
                'source_proof':matches[0]})
    return {'contract_version':'pdf2data.source-bound-table-candidate-resolution.v1',
            'raw_candidate_count':len(archived),'layout_gate_table_count':len(archived)-len(resolved),
            'excluded_ruling_candidates':resolved,'archived_tables_modified':False,
            'source_quality_clearance':False,'semantic_table_proven':False}


def glyph_audit(text: str) -> dict:
    issues=[]
    for match in re.finditer(r'\(cid:\d+\)|/g\d{4,6}',text):
        issues.append({'char_start':match.start(),'char_length':len(match.group()),'literal':match.group(),'reason':'unresolved_font_glyph'})
    for index,char in enumerate(text):
        category=unicodedata.category(char)
        if char=='\ufffd' or category in {'Co','Cs'} or (category=='Cc' and char not in '\r\n\t'):
            issues.append({'char_start':index,'char_length':1,'literal':char,'codepoint':f'U+{ord(char):04X}',
                'reason':'replacement_or_unverified_font_mapping'})
    for match in re.finditer(r'[^\W\d_]+',text):
        scripts={next((s for s in ('LATIN','CYRILLIC','GREEK','DEVANAGARI','ARABIC') if s in unicodedata.name(c,'')),None) for c in match.group()}
        scripts.discard(None)
        if 'LATIN' in scripts and scripts.intersection({'CYRILLIC','GREEK'}):
            issues.append({'char_start':match.start(),'char_length':len(match.group()),'literal':match.group(),
                'reason':'mixed_script_word_requires_source_comparison','scripts':sorted(scripts)})
    return {'status':'repair_required' if issues else 'no_invalid_codepoints_detected',
            'issues':issues,'non_ascii_characters':sum(ord(c)>127 for c in text),
            'unicode_policy':'Preserve valid scripts/currency/mathematics; non-ASCII alone is not an error.'}


def table_shape(found, cells: list[list], table_id: str) -> dict:
    """Retain merged-cell geometry without copying values into covered blanks."""
    native_rows=getattr(found,'rows',None)
    if native_rows is None:return {}
    boxes=[box for row in native_rows for box in row.cells if box is not None]
    xs=sorted(set(round(float(x),2) for b in boxes for x in (b[0],b[2])))
    ys=sorted(set(round(float(y),2) for b in boxes for y in (b[1],b[3])))
    spans=[];seen=set()
    detection_method = getattr(found, '_powerlex_detection', 'source_rulings_excluding_fill_only_text_shading')
    header_row=table_header_candidate({'cells': cells, 'detection_method': detection_method})
    # pdfplumber row positions may omit boundaries that occur only inside a
    # vertically merged cell. Place values by physical box coordinates.
    geometry_grid=[[None for _ in range(len(xs)-1)] for _ in range(len(ys)-1)]
    for r,row in enumerate(native_rows):
        for c,box in enumerate(row.cells):
            if box is None:continue
            b=tuple(round(float(v),2) for v in box)
            if b in seen:continue
            seen.add(b);lo=xs.index(b[0]);hi=xs.index(b[2]);top=ys.index(b[1]);bottom=ys.index(b[3])
            value=cells[r][c] if r<len(cells) and c<len(cells[r]) else None
            geometry_grid[top][lo]=value
            spans.append({'id':f'{table_id}:r{top}:c{lo}','row':top,'column':lo,
                'row_span':bottom-top,'column_span':hi-lo,'bbox':list(b),
                'text':value,'role_candidate':('header' if header_row==0 else 'unresolved') if top==0 else 'data',
                'status':'source_cell_candidate','glyph_audit':glyph_audit(value or '')})
    if Counter(str(v) for row in cells for v in row if v not in (None,''))!=Counter(str(c['text']) for c in spans if c['text'] not in (None,'')):
        raise ValueError('native geometry cannot map every populated extracted cell')
    grid_hash=hashlib.sha256(json.dumps({'cells':cells,'geometry_grid':geometry_grid,'mapping_version':2,'cell_geometry':sorted(seen)},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    table_version=f'{table_id}:v{grid_hash[:24]}'
    covered=set()
    for cell in spans:
        cell['id']=f"{table_version}:r{cell['row']}:c{cell['column']}"
        for r in range(cell['row'],cell['row']+cell['row_span']):
            for c in range(cell['column'],cell['column']+cell['column_span']):
                if (r,c) in covered:raise ValueError('overlapping native table cell spans')
                covered.add((r,c))
    unresolved=[{'row':r,'column':c} for r in range(len(ys)-1) for c in range(len(xs)-1) if (r,c) not in covered]
    return {'cells':geometry_grid,'extracted_cells':cells,
        'grid_mapping':'source_box_coordinates; original extractor rows retained in extracted_cells',
        'table_version_id':table_version,'table_geometry_sha256':grid_hash,'unresolved_grid_slots':unresolved,
        'row_count':len(ys)-1,'column_count':len(xs)-1,'cell_spans':spans,
        'structure_status':'source_geometry_candidate_requires_cell_review',
        'detection_method':detection_method,
        'header_associations':'candidate_only','blank_cell_policy':'never_inherit_or_fill'}
