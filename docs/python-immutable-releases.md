# Immutable Python releases

Python `0.2.0rc25.post8` republishes the table-cell binding implementation from
`0.2.0rc25.post6` with new package metadata. Runtime source changes are limited
to the version declaration. The separate footer-boundary proposal is excluded.
Existing packages, tags, assets and qualification receipts remain historical.

Enable repository release immutability before creating a new release. Create a
draft at the owning main commit, attach the Python distribution, release
manifest and checksums, then publish. Read back the release through the GitHub
API and require `immutable: true`. Verify downloaded asset hashes, installation,
producer replay and consumer readback before a consumer adopts the new pins.
Checksums alone do not establish GitHub release immutability.

This is a Python-only successor. It does not release or update the npm wrapper;
consumers must install the explicitly pinned wheel. Table-context v2 binds
registered native cells. It does not establish complete table detection, source
quality clearance, legal approval or calculation approval.
