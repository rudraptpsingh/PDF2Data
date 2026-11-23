import json
import pytest
from local_vector_batch.cli import main
from local_vector_batch.l1_export import COMPACT_LAYOUT, export_processed, export_table_contexts
from local_vector_batch.legal_l1 import extract_document, verify_document
from local_vector_batch.package_store import LEDGER, pack_packages, unpack_packages
from test_legal_l1 import source_fixture


def package(tmp_path):
    root = tmp_path / 'packages'
    extract_document(source_fixture(tmp_path), root / 'example')
    return root


def test_compact_export_changes_only_layout_and_keeps_reader_fields(tmp_path):
    root = package(tmp_path)
    export_processed(root, tmp_path / 'full.json')
    export_processed(root, tmp_path / 'compact.json', compact=True)
    full_packet = json.loads((tmp_path / 'full.json').read_text())
    packet = json.loads((tmp_path / 'compact.json').read_text())
    scope = packet.pop('layout_scope')
    assert scope['kept'] == COMPACT_LAYOUT and len(scope['full_layout_sha256']['example']) == 64
    full, small = full_packet['documents'][0], packet['documents'][0]
    assert set(small) == set(full), 'a new document key would become a Map component'
    kept, whole = small.pop('layout'), full.pop('layout')
    assert small == full
    assert [row['page'] for row in kept] == [row['page'] for row in whole]
    tables = {int(t['page']) for t in full['tables']}
    for row, source in zip(kept, whole):
        assert row['height'] == source['height'] and row['page_text_sha256'] == source['page_text_sha256']
        if row['page'] not in tables:
            assert 'glyphs' not in row and 'alignment' not in row
            continue
        assert [(g.get('text'), g['bbox']) for g in row['glyphs']] == [(g.get('text'), g['bbox']) for g in source['glyphs']]
        assert all(set(g) <= {'text', 'bbox'} for g in row['glyphs'])
        equal = [b for b in source.get('alignment') or [] if b.get('kind') == 'equal']
        assert [(b['glyph_start'], b['glyph_end'], b['selected_start']) for b in row['alignment']] == [(b['glyph_start'], b['glyph_end'], b['selected_start']) for b in equal]


def test_table_contexts_refuse_a_compact_export(tmp_path):
    root = package(tmp_path)
    export_processed(root, tmp_path / 'compact.json', document_model=True, compact=True)
    with pytest.raises(ValueError, match='full layout'):
        export_table_contexts(tmp_path / 'compact.json', 'example', tmp_path / 'contexts')


def test_pack_restores_exact_bytes_and_verification_needs_unpack(tmp_path):
    root = package(tmp_path)
    folder = root / 'example'
    names = ['layout.jsonl', 'extraction/presentation/layout.jsonl']
    present = [n for n in names if (folder / n).exists()]
    before = {n: (folder / n).read_bytes() for n in present}
    checked = verify_document(folder)
    result = pack_packages(root)
    assert result['packages'] == 1 and result['bytes_after'] < result['bytes_before']
    assert (folder / LEDGER).exists() and not any((folder / n).exists() for n in present)
    with pytest.raises(ValueError, match='unpack'):
        verify_document(folder)
    unpack_packages(root)
    assert {n: (folder / n).read_bytes() for n in present} == before
    assert not (folder / LEDGER).exists() and not list(folder.rglob('*.gz'))
    assert verify_document(folder) == checked


def test_pack_refuses_a_changed_layout(tmp_path):
    root = package(tmp_path)
    (root / 'example/layout.jsonl').write_text('{}\n')
    with pytest.raises(ValueError, match='differs'):
        pack_packages(root)
    assert not (root / 'example' / LEDGER).exists()


def test_unpack_finishes_after_a_stop_part_way(tmp_path):
    root = package(tmp_path)
    folder = root / 'example'
    before = (folder / 'layout.jsonl').read_bytes()
    pack_packages(root)
    (folder / 'layout.jsonl').write_bytes(before)  # a stop after this file was restored
    unpack_packages(root)
    assert (folder / 'layout.jsonl').read_bytes() == before and not (folder / LEDGER).exists()


def test_cli_compact_and_pack(tmp_path, capsys):
    root = package(tmp_path)
    assert main(['export-l1-data', '--packages', str(root), '--output', str(tmp_path / 'c.json'), '--portable', '--compact', '--json']) == 0
    assert json.loads((tmp_path / 'c.json').read_text())['layout_scope']['kept'] == COMPACT_LAYOUT
    assert main(['pack-l1-packages', '--packages', str(root), '--json']) == 0
    assert main(['unpack-l1-packages', '--packages', str(root), '--json']) == 0
