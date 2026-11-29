# Retained export MCP

Python `0.2.0rc25.post9` adds the optional `pdf2data-export-mcp` entry point.
It calls the existing `verify_table_contexts` SDK and reads its verified native
sidecar. It creates no Workspace run, reparses no PDF and calls no model. The
existing workspace MCP server remains separate. Install the pinned wheel with
the `mcp` extra (`mcp==2.3.0`, `jsonschema==4.26.0`). No npm wrapper is released.

Run `pdf2data-export-mcp --print-runtime` for the installed version/build pin.
The registry has exactly `schema_version` (`pdf2data.mcp.export-registry.v1`),
`runtime` (that exact identity) and `entries` (one to sixteen). Each entry has
an opaque `id`, `source_sha256`, `package_sha256` and `files`. File roles are
`processed`, `original`, `receipt`, `source_data` and `contexts`; each has an
absolute host path and exact `sha256`. Preserve the native export receipt.
Keep originals and private registries outside Git and release assets.

Launch with `--registry REGISTRY --expected-registry-sha256 SHA256` and one or
more `--allow-root DIRECTORY` options. All resolved files and the registry must
be inside those configured directories. Backend supplies a registry scoped to
the authorized caller; this operator configuration is not user authentication.

The closed tool inputs accept only `artifact_id`, a 4096-to-128000 `max_bytes`
budget, and, for `pdf2data_export_read`, optional `page`, `table_id` and `cell_id`.
`pdf2data_export_replay` returns the native SDK verification result unchanged in
`data`. Read returns native table-context packets with the selected page/table;
cell selection retains local headers and left-row context. Cross-page header
references remain references, not filled or invented cells.

Every call checks exact source/package/runtime/registry/file identities, replays
the retained export from bounded temporary snapshots through the native SDK,
and rechecks the host inputs before delivery. Temporary snapshots and the SDK
reconstruction are removed when work drains. The result contract is
`pdf2data.mcp.export-result.v1`. Unknown IDs, changed hashes, invalid inputs or
runtime drift refuse without evidence. No tool accepts caller-supplied paths.

The budget measures canonical structured-content UTF-8, excluding duplicate
MCP text and framing. Oversized output returns `requires_scope` with no clipped
data. Input limits are 128 MB processed, 64 MB source data/original each, 16 MB
contexts, 65536-byte receipt, 1 MB registry and 8192-byte model arguments.

One native worker runs at a time. Cancellation and timeout drain bounded work
and discard late data. The ten-second check is not preemptive CPU interruption
or a throughput guarantee. Stdout carries MCP only. Registered-cell scope,
missing rows and source-quality holds remain; replay is not source, legal,
publication or calculation approval. Consumers adopt immutable pins explicitly.
