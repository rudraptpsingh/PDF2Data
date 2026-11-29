"""Retained-export MCP controls use software fixtures, never fake parse jobs."""
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest
pytest.importorskip('jsonschema')
from local_vector_batch import export_mcp as m
from local_vector_batch.l1_export import export_table_contexts, verify_table_contexts
from local_vector_batch.document_continuations import build_continuations
from test_document_continuations import table_fixture


def fixture(root):
    original = root / 'original'; original.write_bytes(b'software-contract-fixture')
    data = table_fixture(); data.update(source_pdf_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),
                                       package_sha256='b' * 64)
    data['document_model'] = {'continuations': build_continuations(data)}
    processed = root / 'processed.json'
    processed.write_text(json.dumps({'schema_version': 'pdf2data.processed.v1', 'documents': [data]}))
    bundle = root / 'bundle'; export_table_contexts(processed, data['source_id'], bundle)
    files = {}
    for role, path in [('processed', processed), ('original', original), ('receipt', bundle / 'receipt.json'),
                       ('source_data', bundle / 'data.json'), ('contexts', bundle / 'table-contexts.jsonl')]:
        files[role] = {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    registry = {'schema_version': m.REGISTRY, 'runtime': m.runtime_identity(), 'entries': [{
        'id': 'sample', 'source_sha256': files['original']['sha256'],
        'package_sha256': data['package_sha256'], 'files': files}]}
    path = root / 'registry.json'; path.write_text(json.dumps(registry))
    reader = m.Reader(path, hashlib.sha256(path.read_bytes()).hexdigest(), [root])
    return reader, registry, path, verify_table_contexts(processed, bundle)


def test_exact_replay_read_context_and_holds(tmp_path):
    reader, registry, path, expected = fixture(tmp_path)
    result = reader.call(m.TOOLS[0], {'artifact_id': 'sample'})
    assert result['state'] == 'ok' and result['data'] == expected
    assert result['review_only'] and not result['source_content_verified'] and not result['legal_approval']
    scoped = reader.call(m.TOOLS[1], {'artifact_id': 'sample', 'page': 2, 'cell_id': 't2:r0:c1'})
    assert scoped['state'] == 'ok'
    assert {c['raw_text'] for c in scoped['data']['table_contexts'][0]['cells']} == {'Plant B', '20'}
    assert 'jobs' not in {p.name for p in tmp_path.iterdir()}


def test_invalid_schema_source_hash_registry_and_scope_refuse(tmp_path):
    reader, registry, path, _ = fixture(tmp_path)
    for args in [{}, {'artifact_id': 'sample', 'path': '/tmp'},
                 {'artifact_id': 'sample', 'max_bytes': True},
                 {'artifact_id': 'sample', 'page': 0}]:
        out = reader.call(m.TOOLS[1], args)
        assert out['state'] == 'refused' and out['data'] is None
    for role in m.FILE_LIMITS:
        file = Path(registry['entries'][0]['files'][role]['path']); raw = file.read_bytes()
        file.write_bytes(raw + b'changed')
        out = reader.call(m.TOOLS[0], {'artifact_id': 'sample'})
        assert out['state'] == 'refused' and out['data'] is None
        file.write_bytes(raw)
    with pytest.raises(ValueError): m.Reader(path, '0' * 64, [tmp_path])
    out = reader.call(m.TOOLS[1], {'artifact_id': 'sample', 'cell_id': 'unknown'})
    assert out['state'] == 'refused'
    registry['runtime']['version'] = 'unqualified'; path.write_text(json.dumps(registry))
    with pytest.raises(ValueError): m.Reader(path, hashlib.sha256(path.read_bytes()).hexdigest(), [tmp_path])


def test_budget_and_midcall_revocation_do_not_deliver_partial_data(tmp_path):
    reader, registry, path, expected = fixture(tmp_path)
    with patch('local_vector_batch.l1_export.verify_table_contexts', return_value={**expected, 'control': 'x' * 10000}):
        out = reader.call(m.TOOLS[0], {'artifact_id': 'sample', 'max_bytes': 4096})
    assert out['state'] == 'requires_scope' and out['data'] is None
    assert len(m.canonical(out).encode()) <= 4096
    with patch('local_vector_batch.l1_export.verify_table_contexts', return_value={**expected, 'publication_eligible': True}):
        out = reader.call(m.TOOLS[0], {'artifact_id': 'sample', 'max_bytes': 128000})
    assert out['error_code'] == 'native_output_schema_invalid' and out['data'] is None
    assert not out['publication_eligible']
    def revoke(*args):
        path.write_text('{}'); return expected
    with patch('local_vector_batch.l1_export.verify_table_contexts', side_effect=revoke):
        out = reader.call(m.TOOLS[0], {'artifact_id': 'sample'})
    assert out['state'] == 'refused' and out['data'] is None and not out['pins']


def test_roots_symlink_and_file_budget(tmp_path):
    root = tmp_path / 'allowed'; root.mkdir()
    other = tmp_path / 'outside'; other.write_bytes(b'bytes')
    alias = root / 'alias'; alias.symlink_to(other)
    spec = {'path': str(alias), 'sha256': hashlib.sha256(b'bytes').hexdigest()}
    with pytest.raises(ValueError): m.checked_file(spec, [root], 100)
    spec['path'] = str(other)
    with pytest.raises(ValueError): m.checked_file(spec, [tmp_path], 4)


def test_cancellation_and_timeout_drain_native_work():
    import asyncio
    anyio = pytest.importorskip('anyio')
    import time
    completed = []
    class Control:
        def call(self, *args): time.sleep(.03); completed.append(True); return {'late': True}
    async def run():
        with anyio.CancelScope() as scope:
            async def cancel(): await anyio.sleep(.005); scope.cancel()
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(cancel)
                await m.execute(Control(), '', {}, anyio.CapacityLimiter(1))
                pytest.fail('cancelled data delivered')
        assert completed == [True]
        with pytest.raises(TimeoutError):
            await m.execute(Control(), '', {}, anyio.CapacityLimiter(1), deadline_seconds=.001)
    asyncio.run(run())
