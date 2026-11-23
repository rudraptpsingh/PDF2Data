import unittest

from pdfplumber.utils import extract_text

from local_vector_batch.native_glyphs import glyph_artifacts, overprinted_glyphs, spaces_inside_tokens


def glyph(text, x0, width=5.0, top=100.0, size=10.0, **extra):
    return {'text': text, 'x0': x0, 'x1': x0 + width, 'top': top, 'bottom': top + size, 'size': size,
            'upright': True, 'doctop': top, 'object_type': 'char', **extra}


def run(text, x0=50.0, width=5.0, **extra):
    return [glyph(c, x0 + i * width, width, **extra) for i, c in enumerate(text)]


def cleaned(chars):
    gone = set().union(*glyph_artifacts(chars).values())
    return extract_text([c for i, c in enumerate(chars) if i not in gone])


class OverprintTests(unittest.TestCase):
    def test_run_painted_twice_reads_once(self):
        value = 'CG-DL-E-06112024-258472'
        self.assertEqual(cleaned(run(value) + run(value)), value)

    def test_hindi_header_painted_twice_in_two_subsets_reads_once(self):
        first, second = run('सी.जी.', fontname='AAAAAA+Mangal'), run('सी.जी.', fontname='BBBBBB+Mangal')
        self.assertEqual(len(overprinted_glyphs(first + second)), 6)

    def test_repeated_digits_and_double_letters_stay(self):
        for value in ('1100', '2002', 'committee', '0066'):
            self.assertEqual(cleaned(run(value)), value)

    def test_same_character_with_real_offset_stays(self):
        self.assertFalse(overprinted_glyphs([glyph('1', 50), glyph('1', 51)]))

    def test_different_character_or_size_at_same_position_stays(self):
        self.assertFalse(overprinted_glyphs([glyph('1', 50), glyph('7', 50)]))
        self.assertFalse(overprinted_glyphs([glyph('1', 50), glyph('1', 50, size=12)]))

    def test_zero_advance_font_keeps_every_glyph(self):
        chars = [glyph(c, 50, 0.0) for c in 'Hkkjr 2026']
        self.assertFalse(overprinted_glyphs(chars))

    def test_zero_width_mark_inside_overprinted_run_is_removed(self):
        first = [glyph('स', 50), glyph('ं', 55, 0.0)]
        second = [glyph('स', 50), glyph('ं', 55, 0.0)]
        self.assertEqual(overprinted_glyphs(first + second), {2, 3})

    def test_same_character_on_another_line_stays(self):
        self.assertFalse(overprinted_glyphs([glyph('1', 50), glyph('1', 50, top=120)]))


class TokenSpaceTests(unittest.TestCase):
    def test_space_inside_first_digit_does_not_split_number(self):
        chars = run('2,50,99,696', width=3.7) + [glyph(' ', 50.1, 1.6)]
        self.assertEqual(cleaned(chars), '2,50,99,696')

    def test_space_at_first_glyph_origin_with_higher_baseline(self):
        chars = run('2009', width=6.7) + [glyph(' ', 50.0, 2.8, top=100.7, size=8.0)]
        self.assertEqual(cleaned(chars), '2009')

    def test_real_space_between_words_stays(self):
        chars = run('12', x0=50) + [glyph(' ', 60, 3)] + run('34', x0=63)
        self.assertFalse(spaces_inside_tokens(chars))
        self.assertEqual(cleaned(chars), '12 34')

    def test_adjacent_table_columns_stay_separate(self):
        chars = run('1,70', x0=50) + [glyph(' ', 69.0, 3.0)] + run('2,50', x0=90)
        self.assertFalse(spaces_inside_tokens(chars))
        self.assertEqual(cleaned(chars), '1,70 2,50')

    def test_legacy_font_space_starting_mid_glyph_stays(self):
        chars = run('ab', width=8.0) + [glyph(' ', 52.5, 3.6)]
        self.assertFalse(spaces_inside_tokens(chars))

    def test_space_overhanging_the_next_glyph_stays(self):
        chars = run('ab', width=3.0) + [glyph(' ', 50.1, 3.75)]
        self.assertFalse(spaces_inside_tokens(chars))

    def test_space_on_another_line_is_not_removed(self):
        self.assertFalse(spaces_inside_tokens(run('20') + [glyph(' ', 50.1, 2, top=130)]))


def overprinted_pdf(path):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    page = writer.add_blank_page(612, 792)
    font = writer._add_object(DictionaryObject({NameObject('/Type'): NameObject('/Font'),
        NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')}))
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
    line = b'BT /F1 12 Tf 50 700 Td (CG-DL-E-06112024-258472) Tj ET '
    body = b'BT /F1 12 Tf 50 660 Td (The committee recorded 1100 units in the year 2002 for this page.) Tj ET'
    content = DecodedStreamObject()
    content.set_data(line + line + body)
    page[NameObject('/Contents')] = writer._add_object(content)
    writer.write(path)


def test_overprinted_page_stays_native_with_a_receipt(tmp_path):
    import json
    from local_vector_batch.pdf_ingest import extract_pdf
    source = tmp_path / 'overprint.pdf'
    overprinted_pdf(source)
    extract_pdf(source, tmp_path / 'out', ocr='off', tables=False)
    row = json.loads((tmp_path / 'out' / 'pages.jsonl').read_text().splitlines()[0])
    assert 'CG-DL-E-06112024-258472' in row['text'] and '1100' in row['text'] and '2002' in row['text']
    assert row['method'] == 'pdf_text'
    assert row['native_glyph_view']['overprinted_glyphs_removed'] == 23
    assert row['independent_coverage']['digit_recall'] == 1


if __name__ == '__main__':
    unittest.main()
