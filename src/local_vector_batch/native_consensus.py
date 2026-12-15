"""Independent PDFium reads of source-defined lines; no selected-text rewriting."""
from collections import Counter
from pathlib import Path
import re
import unicodedata


def _glyph_key(char):
    return (char.get('text',''),)+tuple(round(float(char[k]),5) for k in ('x0','top','x1','bottom'))


def _unique_line_glyphs(chars, expected):
    # pdfplumber can report one physical glyph once per codepoint it represents.
    seen = set()
    for char in chars:
        key = _glyph_key(char)
        if key in seen and expected[key] == 1 and len(key[0]) > 1:
            continue
        seen.add(key)
        yield char


def read_source_lines(original: Path, source_page, physical_page: int, secondary_layout_text: str | None = None) -> dict:
    """Geometry orders source lines; PDFium independently reads their contents.

    Every non-space native glyph must occur once in the line geometry. Right-angle
    page rotation uses an explicit metadata inverse; translated frames remain held.
    Bounded reads are not obtained from selected-text strings or matching scores.
    """
    import pypdfium2 as pdfium
    result={'engine':'pdfium_source_lines','status':'unavailable','text':None,'lines':[],'glyph_coverage':False}
    if tuple(source_page.bbox[:2])!=(0,0):
        return {**result,'reason':'unsupported_page_coordinate_system'}
    line_rows=source_page.extract_text_lines(return_chars=True)
    expected=Counter(_glyph_key(c) for c in source_page.chars if c.get('text','').strip())
    line_rows = [{**row, 'chars': list(_unique_line_glyphs(row.get('chars', []), expected))} for row in line_rows]
    actual=Counter(_glyph_key(c) for line in line_rows for c in line.get('chars',[]) if c.get('text','').strip())
    if not expected or actual!=expected:return {**result,'reason':'line_geometry_does_not_cover_every_native_glyph_once'}
    # Superscripts/subscripts can be emitted as separate overlapping text lines.
    # Merge only overlapping physical vertical bands, so a bounded read cannot
    # duplicate the same raised/lowered run in two adjacent source rectangles.
    merged=[]
    for row in sorted(line_rows,key=lambda r:(r['top'],r['x0'])):
        if merged and row['top']<merged[-1]['bottom']-.1:
            group=merged[-1]
            for key in ('x0','top'):group[key]=min(group[key],row[key])
            for key in ('x1','bottom'):group[key]=max(group[key],row[key])
            group['chars'].extend(row.get('chars',[]))
        else:merged.append({k:row[k] for k in ('x0','top','x1','bottom')}|{'chars':list(row.get('chars',[]))})
    with pdfium.PdfDocument(original) as doc:
        page=doc[physical_page-1]
        try:
            if abs(page.get_width()-source_page.width)>.5 or abs(page.get_height()-source_page.height)>.5:
                return {**result,'reason':'independent_page_dimensions_disagree'}
            text_page=page.get_textpage()
            try:
                lines=[]
                for line in merged:
                    box=[max(0,line['x0']-.3),max(0,line['top']-.3),min(source_page.width,line['x1']+.3),min(source_page.height,line['bottom']+.3)]
                    from .native_table_cell_spacing import read_source_box
                    text,source_rectangle=read_source_box(source_page,page,text_page,box)
                    native_line=''.join(c.get('text','') for c in sorted(line.get('chars',[]),key=lambda c:c['x0']))
                    corrected,repairs=repair_control_hyphens(text,native_line,secondary_layout_text)
                    lines.append({'bbox':box,'coordinate_system':'PDF points, top-left','text':corrected,'raw_text':text,'reader_mapping_repairs':repairs,'independent_source_rectangle':source_rectangle})
            finally:text_page.close()
        finally:page.close()
    return {**result,'status':'captured','text':'\n'.join(line['text'] for line in lines),'lines':lines,'glyph_coverage':True}


def agrees(selected: str, witness: str, *, exact_characters=False) -> bool:
    from .quality_gate import WORD,NUMBER,_normalized,_operators,load_policy
    a,b=_normalized(selected),_normalized(witness)
    if WORD.findall(a)!=WORD.findall(b) or NUMBER.findall(a)!=NUMBER.findall(b) or _operators(a,load_policy())!=_operators(b,load_policy()):return False
    if exact_characters and re.sub(r'\s+','',unicodedata.normalize('NFC',selected))!=re.sub(r'\s+','',unicodedata.normalize('NFC',witness)):return False
    return True


def choose_witness(selected: str, layout_text: str | None, source_lines: dict) -> tuple[str | None,str]:
    """Require exact independent consensus, never choose by a higher score."""
    if layout_text is not None and agrees(selected,layout_text):return layout_text,'pypdf_layout'
    other=source_lines.get('text')
    if source_lines.get('status')=='captured' and source_lines.get('glyph_coverage') is True and isinstance(other,str) and agrees(selected,other,exact_characters=True):
        return other,'pdfium_source_lines_exact_native_consensus'
    if (layout_text is not None and source_lines.get('status')=='captured' and source_lines.get('glyph_coverage') is True
            and isinstance(other,str) and per_dispute_consensus(selected,layout_text,other)):
        return selected,'pypdf_pdfium_per_dispute_consensus'
    return layout_text,'pypdf_layout_disagreement_requires_repair'


def _confirmed(selected:list,reader:list,other:list)->bool:
    """Every place where ``reader`` differs from ``selected`` is read exactly as selected by ``other``.

    Alignment, not context windows: the disputed selected tokens must sit inside a block that ``other`` reads
    identically, and where ``reader`` adds tokens, ``other`` must add none there (two readers adding the same thing
    outvote the selected text).
    """
    from difflib import SequenceMatcher
    agreed=[False]*len(selected);inserts=set()
    for tag,i1,i2,_j1,_j2 in SequenceMatcher(a=selected,b=other,autojunk=False).get_opcodes():
        if tag=='equal':agreed[i1:i2]=[True]*(i2-i1)
        elif tag=='insert':inserts.add(i1)
    for tag,i1,i2,_j1,_j2 in SequenceMatcher(a=selected,b=reader,autojunk=False).get_opcodes():
        if tag=='equal':continue
        if i2>i1 and not (all(agreed[i1:i2]) and not any(i1<b<i2 for b in inserts)):return False
        if i2==i1 and i1 in inserts:return False
    return True


def per_dispute_consensus(selected:str,pypdf_text:str,pdfium_text:str)->bool:
    """Two of three native readers agree at every disputed place.

    pypdf and PDFium make different, independent mistakes (pypdf splits words at kerning gaps and drops characters;
    PDFium separates raised ordinals). The selected text stands only if each disagreement with one reader is read
    exactly as selected, in context, by the other one: words, ordered numbers and operators alike. A token both
    readers dispute, or a disagreement neither confirms, holds the page.
    """
    from .quality_gate import WORD,NUMBER,_normalized,_operators,load_policy
    policy=load_policy();a,b,c=_normalized(selected),_normalized(pypdf_text),_normalized(pdfium_text)
    for split in (WORD.findall,NUMBER.findall,lambda t:list(_operators(t,policy))):
        s,p,f=split(a),split(b),split(c)
        # Counts first: a token both readers hold more often than the selected text (wherever they place it) was
        # dropped from it, and one neither reader holds was invented.
        S,P,F=Counter(s),Counter(p),Counter(f)
        if (P&F)-S or S-(P|F):return False
        if not (_confirmed(s,p,f) and _confirmed(s,f,p)):return False
    return True


def repair_source_lines(original: Path, source_page, physical_page: int, selected: str, layout_text: str) -> tuple[str,list[dict]]:
    """Repair only uniquely source-anchored lines supported by two native engines.

    Reordering raised/lowered glyphs is allowed only when every non-space source
    character is conserved and independently ordered PDFium/pypdf content agrees.
    Repeated lines require equal counts in all three readings in physical order.
    Ambiguous lines, whole tables and unsupported corrections are skipped.
    """
    native_rows=source_page.extract_text_lines(return_chars=True)
    witness=read_source_lines(original,source_page,physical_page)
    if witness.get('status')!='captured':return selected,[]
    flat='';positions=[]
    for i,char in enumerate(layout_text):
        if not char.isspace():flat+=char;positions.append(i)
    bands = []
    for row in witness['lines']:
        box=row['bbox'];text=row['text'].replace('\r\n','\n').strip()
        # A multiline bounded read usually covers a wrapped table cell. Do not
        # flatten that into a legal clause or pretend to have proved its grid.
        if not text or '\n' in text or '\r' in text:continue
        members=[r for r in native_rows if r['top']>=box[1]-.01 and r['bottom']<=box[3]+.01 and r['x0']>=box[0]-.01 and r['x1']<=box[2]+.01]
        group='\n'.join(r['text'] for r in members)
        bands.append((box, text, members, group))
    repairs=[]
    band_counts = Counter((group, ''.join(text.split())) for _, text, _, group in bands)
    occurrences = Counter()
    for box, text, members, group in bands:
        group_matches=list(re.finditer(r'(?m)^'+re.escape(group)+r'$',selected)) if group else []
        needle=''.join(text.split())
        independent_matches = list(re.finditer(re.escape(needle), flat)) if needle else []
        group_key = (group, needle)
        rank = occurrences[group_key]
        occurrences[group_key] += 1
        if len(group_matches) > 1:
            if len(members) < 2 or len(group_matches) != band_counts[group_key] or len(group_matches) != len(independent_matches):
                continue
            match = group_matches[rank]
            intervals = [(match.start(), match.end())]
        else:
            intervals=[(group_matches[0].start(),group_matches[0].end())] if group_matches else []
        for r in ([] if intervals else members):
            value=r['text']
            starts=[m.start() for m in re.finditer(re.escape(value),selected)]
            if len(starts)!=1:intervals=[];break
            intervals.append((starts[0],starts[0]+len(value)))
        if not intervals:continue
        intervals.sort();lo=intervals[0][0];hi=intervals[-1][1]
        if any(selected[a[1]:b[0]].strip() for a,b in zip(intervals,intervals[1:])):continue
        old=selected[lo:hi]
        if agrees(old,text,exact_characters=True):continue
        if Counter(c for c in old if not c.isspace())!=Counter(c for c in text if not c.isspace()):continue
        if len(group_matches) <= 1 and len(independent_matches) != 1:
            continue
        offset=independent_matches[rank if len(group_matches) > 1 else 0].start()
        start=positions[offset];stop=positions[offset+len(needle)-1]+1
        quote=layout_text[start:stop]
        if len(group_matches) > 1:
            line_start = layout_text.rfind('\n', 0, start) + 1
            line_end = layout_text.find('\n', stop)
            line = layout_text[line_start:] if line_end == -1 else layout_text[line_start:line_end]
            if '\n' in quote or line.strip() != quote:
                continue
        if not agrees(text,quote,exact_characters=True):continue
        if any(lo<r['selected_end'] and hi>r['selected_start'] for r in repairs):continue
        repairs.append({'page':physical_page,'selected_start':lo,'selected_end':hi,'original_quote':old,
            'replacement':text,'source_bbox':box,'coordinate_system':'PDF points, top-left',
            'independent_engine':'pypdf_layout','independent_start':start,'independent_end':stop,
            'independent_quote':quote,'reading_engine':'pdfium_source_lines','basis':'two_native_readers_plus_exact_source_character_conservation',
            'legal_review':'not_run'})
    result=selected
    for repair in sorted(repairs,key=lambda r:r['selected_start'],reverse=True):
        result=result[:repair['selected_start']]+repair['replacement']+result[repair['selected_end']:]
    return result,repairs


def repair_control_hyphens(raw: str, native_glyph_text: str, secondary_layout_text: str | None) -> tuple[str,list[dict]]:
    """Repair PDFium's U+0002 hyphen mapping only with two source witnesses.

    All other source characters must match the source-ordered glyphs exactly;
    the entire corrected physical line must occur uniquely in independent
    pypdf layout output. This never changes selected text or invents a word.
    """
    if '\x02' not in raw or secondary_layout_text is None:return raw,[]
    compact=lambda value:re.sub(r'\s+','',unicodedata.normalize('NFC',value))
    candidate=raw.replace('\x02','-')
    key=compact(candidate)
    if not key or compact(native_glyph_text)!=key or compact(secondary_layout_text).count(key)!=1:return raw,[]
    return candidate,[{'kind':'source_bound_pdfium_control_hyphen_mapping','raw_codepoint':'U+0002','replacement':'-','count':raw.count('\x02'),
        'basis':'exact_source_ordered_native_glyph_line_and_unique_independent_pypdf_layout_line','raw_text':raw,'corrected_text':candidate}]
