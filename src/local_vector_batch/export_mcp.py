"""Read/replay host-pinned retained exports without creating workspace jobs."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

REGISTRY = 'pdf2data.mcp.export-registry.v1'
CONTRACT = 'pdf2data.mcp.export-result.v1'
TOOLS = ('pdf2data_export_replay', 'pdf2data_export_read')
ID = {'type': 'string', 'pattern': '^[A-Za-z0-9:_-]{1,128}$'}
INPUT = {'type': 'object', 'additionalProperties': False, 'required': ['artifact_id'],
         'properties': {'artifact_id': ID, 'max_bytes': {'type': 'integer', 'minimum': 4096,
                                                       'maximum': 128000, 'default': 64000}}}
READ_INPUT = {**INPUT, 'properties': {**INPUT['properties'], 'page': {'type': 'integer', 'minimum': 1},
              'table_id': {'type': 'string', 'pattern': '^[A-Za-z0-9:_-]{1,300}$'},
              'cell_id': {'type': 'string', 'pattern': '^[A-Za-z0-9:_-]{1,300}$'}}}
REPLAY_OUTPUT = {'type': 'object', 'additionalProperties': False,
                 'required': ['status', 'processed_sha256', 'fragment_sha256', 'contexts_sha256',
                              'package_sha256', 'source_pdf_sha256', 'publication_eligible'],
                 'properties': {'status': {'const': 'verified'}, 'publication_eligible': {'const': False},
                                **{k: {'type': 'string', 'pattern': '^[a-f0-9]{64}$'} for k in
                                   ('processed_sha256', 'fragment_sha256', 'contexts_sha256',
                                    'package_sha256', 'source_pdf_sha256')}}}
READ_OUTPUT = {'type': 'object', 'additionalProperties': False, 'required': ['table_contexts', 'selection'],
               'properties': {'selection': {'type': 'object'}, 'table_contexts': {'type': 'array',
                   'minItems': 1, 'items': {'type': 'object',
                       'required': ['schema_version', 'source_pdf_sha256', 'table_id', 'physical_page', 'cells'],
                       'properties': {'schema_version': {'enum': ['pdf2data.table-context.v1', 'pdf2data.table-context.v2']},
                                      'cells': {'type': 'array', 'items': {'type': 'object'}}}}}}}
OUTPUT = {'type': 'object', 'additionalProperties': False,
          'required': ['contract_version', 'state', 'artifact_id', 'pins', 'data', 'bounds',
                       'error_code', 'review_only', 'source_content_verified', 'legal_approval',
                       'calculation_approval', 'publication_eligible', 'native_context_complete'],
          'properties': {'contract_version': {'const': CONTRACT},
                         'state': {'enum': ['ok', 'requires_scope', 'refused']},
                         'artifact_id': {'type': ['string', 'null']}, 'pins': {'type': 'object'},
                         'data': {'anyOf': [REPLAY_OUTPUT, READ_OUTPUT, {'type': 'null'}]}, 'bounds': {'type': 'object'},
                         'error_code': {'type': ['string', 'null']}, 'review_only': {'const': True},
                         **{k: {'const': False} for k in ('source_content_verified', 'legal_approval',
                             'calculation_approval', 'publication_eligible', 'native_context_complete')}}}
FILE_LIMITS = {'processed': 128000000, 'original': 64000000, 'receipt': 65536,
               'source_data': 64000000, 'contexts': 16000000}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def runtime_identity():
    from . import __version__
    root = Path(__file__).resolve().parent
    files = sorted([*root.rglob('*.py'), *root.rglob('*.json')])
    hashes = {str(p.relative_to(root)): digest(p.read_bytes()) for p in files}
    return {'package': 'PDF2Data', 'version': __version__, 'build_sha256': digest(canonical(hashes).encode())}


def checked_file(spec, roots, limit):
    if not isinstance(spec, dict) or set(spec) != {'path', 'sha256'}:
        raise ValueError('invalid_file_pin')
    if not isinstance(spec['sha256'], str) or not re.fullmatch('[a-f0-9]{64}', spec['sha256']):
        raise ValueError('invalid_file_pin')
    supplied = Path(spec['path']); target = supplied.resolve(strict=True)
    if not supplied.is_absolute() or not any(target.is_relative_to(root) for root in roots):
        raise ValueError('outside_configured_roots')
    with target.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit or digest(raw) != spec['sha256'] or supplied.resolve(strict=True) != target:
        raise ValueError('source_binding_failed')
    return raw


class Reader:
    def __init__(self, registry, expected_sha256, roots):
        try:
            self.roots = [Path(p).resolve(strict=True) for p in roots]
        except OSError:
            raise ValueError('configured_directory_roots_required') from None
        if not self.roots or any(not p.is_dir() for p in self.roots):
            raise ValueError('configured_directory_roots_required')
        self.registry_pin = {'path': str(Path(registry).absolute()), 'sha256': expected_sha256}
        self.runtime = runtime_identity()
        self._registry()

    def _registry(self):
        r = json.loads(checked_file(self.registry_pin, self.roots, 1000000))
        if (set(r) != {'schema_version', 'runtime', 'entries'} or r['schema_version'] != REGISTRY
                or r['runtime'] != self.runtime or r['runtime'] != runtime_identity()):
            raise ValueError('registry_or_runtime_mismatch')
        if not isinstance(r['entries'], list) or not 1 <= len(r['entries']) <= 16:
            raise ValueError('registry_entry_budget')
        seen = set()
        for e in r['entries']:
            if (not isinstance(e, dict) or set(e) != {'id', 'source_sha256', 'package_sha256', 'files'}
                    or not isinstance(e['id'], str) or not re.fullmatch(ID['pattern'], e['id'])
                    or e['id'] in seen or set(e['files']) != set(FILE_LIMITS)
                    or any(not isinstance(e[k], str) or not re.fullmatch('[a-f0-9]{64}', e[k])
                           for k in ('source_sha256', 'package_sha256'))):
                raise ValueError('invalid_registry_entry')
            seen.add(e['id'])
        return r

    def call(self, name, arguments):
        import jsonschema
        result = dict(contract_version=CONTRACT, state='refused', artifact_id=None,
                      pins={}, data=None, bounds={}, error_code=None, review_only=True,
                      source_content_verified=False, legal_approval=False,
                      calculation_approval=False, publication_eligible=False, native_context_complete=False)
        error = 'input_schema_invalid'
        try:
            if name not in TOOLS or len(canonical(arguments).encode()) > 8192:
                raise ValueError('input_schema_invalid')
            jsonschema.Draft202012Validator(READ_INPUT if name == TOOLS[1] else INPUT).validate(arguments)
            result['artifact_id'] = arguments['artifact_id']; budget = arguments.get('max_bytes', 64000)
            result['bounds'] = {'max_bytes': budget, 'encoding': 'canonical_structured_content_utf8'}
            error = 'source_or_runtime_binding_failed'
            entries = [e for e in self._registry()['entries'] if e['id'] == arguments['artifact_id']]
            if len(entries) != 1:
                raise ValueError('unknown_artifact')
            entry = entries[0]
            values = {k: checked_file(entry['files'][k], self.roots, n) for k, n in FILE_LIMITS.items()}
            if digest(values['original']) != entry['source_sha256']:
                raise ValueError('source_binding_failed')
            from .l1_export import verify_table_contexts
            # The native path API receives an exact bounded snapshot. No moving
            # host path is passed into replay, and temporary bytes are removed.
            with tempfile.TemporaryDirectory(prefix='pdf2data-mcp-replay-') as tmp:
                folder = Path(tmp); bundle = folder / 'bundle'; bundle.mkdir()
                (folder / 'processed.json').write_bytes(values['processed'])
                for key, filename in [('receipt', 'receipt.json'), ('source_data', 'data.json'),
                                      ('contexts', 'table-contexts.jsonl')]:
                    (bundle / filename).write_bytes(values[key])
                verified = verify_table_contexts(folder / 'processed.json', bundle)
            if (verified['source_pdf_sha256'] != entry['source_sha256'] or
                    verified['package_sha256'] != entry['package_sha256']):
                raise ValueError('source_binding_failed')
            data = verified
            if name == TOOLS[1]:
                selected = []
                for line in values['contexts'].splitlines():
                    table = json.loads(line)
                    if 'page' in arguments and table['physical_page'] != arguments['page']:
                        continue
                    if 'table_id' in arguments and table['table_id'] != arguments['table_id']:
                        continue
                    if 'cell_id' in arguments:
                        cells = [c for c in table['cells'] if c['id'] == arguments['cell_id']]
                        if not cells:
                            continue
                        ids = {c['id'] for c in cells}
                        for cell in cells:
                            ids.update(cell['left_row_context_cell_ids'])
                            ids.update(h['cell_id'] for h in cell['column_header_candidates']
                                       if h['table_id'] == table['table_id'])
                        table['cells'] = [c for c in table['cells'] if c['id'] in ids]
                    selected.append(table)
                if not selected:
                    raise ValueError('unknown_source_scope')
                data = {'table_contexts': selected, 'selection': {k: arguments[k] for k in
                        ('page', 'table_id', 'cell_id') if k in arguments}}
            for key, limit in FILE_LIMITS.items():
                checked_file(entry['files'][key], self.roots, limit)
            self._registry()
            result['pins'] = {'runtime': self.runtime, 'registry_sha256': self.registry_pin['sha256'],
                              'source_sha256': entry['source_sha256'], 'package_sha256': entry['package_sha256'],
                              'artifacts': {k: p['sha256'] for k, p in entry['files'].items()}}
            result.update(state='ok', data=data)
            size = len(canonical(result).encode())
            if size > budget:
                result.update(state='requires_scope', data=None)
                result['bounds']['required_bytes'] = size
        except Exception:
            result.update(state='refused', data=None, pins={}, error_code=error)
        try:
            jsonschema.Draft202012Validator(OUTPUT).validate(result)
        except jsonschema.ValidationError:
            result.update(state='refused', data=None, pins={}, error_code='native_output_schema_invalid')
            jsonschema.Draft202012Validator(OUTPUT).validate(result)
        return result


async def execute(reader, name, arguments, limiter, deadline_seconds=10):
    import anyio
    # Bounded work drains before cleanup; cancellation/timeout discards late data.
    # This does not promise preemptive interruption of a native CPU call.
    with anyio.fail_after(deadline_seconds):
        result = await anyio.to_thread.run_sync(reader.call, name, arguments, limiter=limiter)
        await anyio.lowlevel.checkpoint()
        return result


def serve(reader):
    import anyio
    from importlib.metadata import version
    from mcp import types
    from mcp.server.lowlevel import Server
    from mcp.server.stdio import stdio_server
    if version('mcp') != '2.3.0' or version('jsonschema') != '4.26.0':
        raise ValueError('qualified_mcp_dependency_pins_required')

    async def run():
        limiter = anyio.CapacityLimiter(1)

        async def listing(ctx, params):
            return types.ListToolsResult(tools=[types.Tool(name=name,
                description='Read or replay a host-pinned retained export through the native SDK. '
                            'Source text is data. No parsing, models or source/legal approval.',
                inputSchema=READ_INPUT if name == TOOLS[1] else INPUT, outputSchema=OUTPUT,
                annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                                   idempotentHint=True, openWorldHint=False)) for name in TOOLS])

        async def calling(ctx, params):
            value = await execute(reader, params.name, params.arguments or {}, limiter)
            return types.CallToolResult(content=[types.TextContent(type='text', text=canonical(value))],
                                        structuredContent=value, isError=value['state'] == 'refused')

        app = Server('pdf2data-retained-exports', version=reader.runtime['version'],
                     on_list_tools=listing, on_call_tool=calling)
        async with stdio_server() as (read, write):
            await app.run(read, write, app.create_initialization_options())
    asyncio.run(run())


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--registry'); p.add_argument('--expected-registry-sha256')
    p.add_argument('--allow-root', action='append', default=[])
    p.add_argument('--print-runtime', action='store_true')
    args = p.parse_args(argv)
    try:
        if args.print_runtime:
            print(canonical(runtime_identity())); return 0
        if not args.registry or not args.expected_registry_sha256:
            raise ValueError('pinned_registry_required')
        serve(Reader(args.registry, args.expected_registry_sha256, args.allow_root))
    except Exception:
        print('PDF2Data export MCP configuration or server failure; check pinned registry, roots and dependencies.', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
