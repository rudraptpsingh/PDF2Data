from copy import deepcopy
from hashlib import sha256

import pytest
from local_vector_batch.table_contexts import text_evidence
from local_vector_batch.table_headers import secondary_unit_header_rows


def geometry():
    lines = ['As claimed by As approved by', 'Description Units', 'the Petitioner the Commission',
             'Other % 1 2', 'Rate of Discounting: Discount', '% 9.80 9.05', 'Factor for each year']
    text = '\n'.join(lines)
    glyphs = []
    for row, line in enumerate(lines):
        left = 100 if row in (0, 2) else 0
        for col, char in enumerate(line):
            glyphs.append({'text': char, 'bbox': [left + col * 5, row * 12, left + col * 5 + 4, row * 12 + 8]})
    page = {'page': 1, 'text': text, 'text_sha256': sha256(text.encode()).hexdigest()}
    return page, {'page': 1, 'page_text_sha256': page['text_sha256'], 'glyphs': glyphs,
                  'glyph_stream_text': ''.join(g['text'] for g in glyphs)}


def test_interleaved_header_is_bound_completely_without_borrowing_neighbor_words():
    page, layout = geometry()
    result = text_evidence('As claimed by\nthe Petitioner', page['text'], bbox=[100, 0, 169, 32], layout=layout, source_page=page)
    evidence = result['selected_page_evidence']
    assert evidence['status'] == 'exact_cell_geometry'
    assert ''.join(s['exact_quote'] for s in evidence['spans']) == 'AsclaimedbythePetitioner'
    assert all(page['text'][s['char_start']:s['char_start'] + s['char_length']] == s['exact_quote'] for s in evidence['spans'])


def test_repeated_unit_is_bound_by_its_complete_unique_physical_line():
    page, layout = geometry()
    result = text_evidence('%', page['text'], bbox=[0, 60, 4, 68], layout=layout, source_page=page)
    assert result['selected_page_evidence']['status'] == 'exact_cell_geometry'
    assert result['selected_page_evidence']['spans'][0]['char_start'] == page['text'].index('% 9.80')


def test_merged_role_headers_keep_the_secondary_unit_row_and_stop_at_values():
    table = {'cells': [['Description', 'Claimed', None, 'Approved', None],
                      ['Item', 'Cost (Rs.)', 'Rs. Lakh/MW', 'Cost (Rs.)', 'Rs. Lakh/MW'],
                      ['Assets', '10', '20', '9', '18']],
             'cell_spans': [{'row': 0, 'column': 1, 'column_span': 2}]}
    assert secondary_unit_header_rows(table) == [1]
    table['cells'][1][1] = '123'
    assert secondary_unit_header_rows(table) == []


@pytest.mark.parametrize('mode', ['partial', 'wrong_page', 'wrong_hash', 'ambiguous_line', 'extra_glyph'])
def test_incomplete_or_ambiguous_geometry_keeps_the_unresolved_state(mode):
    page, layout = geometry()
    box = [100, 0, 169, 32]
    if mode == 'partial':
        box[3] = 20
    elif mode == 'wrong_page':
        layout['page'] = 2
    elif mode == 'wrong_hash':
        layout['page_text_sha256'] = '0' * 64
    elif mode == 'ambiguous_line':
        page['text'] += '\nAs claimed by As approved by'
        page['text_sha256'] = sha256(page['text'].encode()).hexdigest()
        layout['page_text_sha256'] = page['text_sha256']
    else:
        layout = deepcopy(layout)
        layout['glyphs'].append({'text': 'X', 'bbox': [100, 0, 104, 8]})
        layout['glyph_stream_text'] += 'X'
    result = text_evidence('As claimed by\nthe Petitioner', page['text'], bbox=box, layout=layout, source_page=page)
    assert result['selected_page_evidence']['status'] == 'not_in_selected_text'
    assert result['selected_page_evidence']['spans'] == []
