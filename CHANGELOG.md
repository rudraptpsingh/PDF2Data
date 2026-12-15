# Changelog

## 0.2.0rc25.post13

Bundled in PowerLex Extract 0.2.1 (not published separately). CERC orders of 20 Nov 2026, 49 native pages: 34 → 47
auto-accepted. Still held: a flowchart, and one table page whose reordered word "No" also sits in a header box.

- Word's per-paragraph white shading is prose, not a table: a raw candidate drawn only by white, unstroked fill (plus
  thin underline bars when single-column) is re-checked from the source page, left out of the layout table count and
  recorded as `invisible_fill_candidates_not_tables`. It must be painted beneath its text (content-stream order), and
  white fills side by side in one row band stay a table. `ruling_edges` ignores invisible rectangles, so they never
  prove a grid.
- Reader disputes, two of three: when pypdf disagrees with the selected text, each disagreement stands only if PDFium
  reads the selected tokens at that aligned place (and the reverse), with word, number and operator counts agreeing
  (`per_dispute_consensus`, basis `pypdf_pdfium_per_dispute_consensus`).
- Order only inside proven tables: same words and numbers in both readers; every disagreement in one stretch that
  reads contiguously in a proven table's native line order (recorded as `line_order_text`) and occurs on the page no
  more often than in the tables; no moved token appears on the page more often than in the tables; all source ink
  accounted for → `order_only_disagreement_inside_proven_native_tables`.

- Cross-page table links: a running footer above the page number no longer counts as body text between a table's two
  pieces; headers that differ only in a number ("Asset-9", "Asset-10") are no longer taken as a repeated header (they
  were joined before); and a table with no total yet, finished overleaf with the same value columns and a total, is
  linked when split rules give the two grids different columns (`matching_value_columns`).

## 0.2.0rc25.post12

- Explain leftover rendered ink only from the page's own objects (`source_paint.py`, policy `source_paint_policy.json`): thin dark stroked rules and rectangle edges, thin filled bars, grey or coloured (never near-black) shading, and reviewed publisher logos matched by perceptual hash (registry via `logo_registry` or `PDF2DATA_LOGO_REGISTRY`). Curves are never rules; a near-black box (a possible redaction) stays unresolved. The main quality policy is unchanged; pages using an explanation record the paint policy and registry SHA-256. `source_paint=False` is the kill switch.
- Prove native ruled tables' rows and columns from the page itself (`native_table_grid.py`): every cell bounded by drawn line or rectangle edges, every native word inside exactly one cell, each cell's text equal to its words. The layout check accepts the proof as `native_tables_bounded_by_drawn_rules_and_native_words`.
- Recognize terminal numbered footer lines by their verified physical centre in the bottom margin. This preserves continuation candidates when a glyph box starts slightly above the margin threshold. The source page and grid cells stay unchanged, and quality and semantic holds remain.

## 0.2.0rc25.post11

- Pin RapidFuzz 3.14.6 for new native source proofs and bind the scorer implementation hash to their receipts. Refuse unsupported proof runtimes before scoring.

## 0.2.0rc25.post10

- Verify native region proofs in canonical JSON so stored colour arrays match fresh reader tuples.

## 0.2.0rc25.post6

- Export table-context v2 with complete cell-to-page spans for interleaved multiline labels and repeated units. Each added span binds the literal cell, physical glyphs, unique complete source lines and selected page offsets. Incomplete or ambiguous witnesses retain their unresolved state.
- Preserve v1 artifacts and all source-quality, row/column review and publication holds. Consumers must explicitly support v2.

## 0.2.0rc25.post5

- Recognize the two source-native issue dividers in the historical Orissa Gazette when their complete raster components match the original strokes and surround the printed issue line. Independent text and uncovered ink checks still apply.

## 0.2.0rc25.post4

- Recover scanned grid candidates when the original bottom ruling joins both sides and the contour padding explains the offset. Keep the prior table IDs and row and column review requirements.

## 0.2.0rc25.post3

- Include attached ordinals such as `30th` in exact numeric comparisons for the quality gate and independent OCR audit.

## 0.2.0rc25.post2

- Route nonblank raster OCR pages with an empty native text layer to independent OCR verification. Existing page holds and source evidence stay intact.

## 0.2.0rc25.post1

- Recognize anchored zero-advance Devanagari combining marks in native PDF
  headings while retaining the visible-ink and source-quality gates.
- Keep malformed zero-area non-combining glyphs held.

## 0.2.0rc25 — 2026-11-20

Everything below "Unreleased" up to here, and the structure and layout readers added on 20 Nov 2026:

- **Reading order:** two-column native pages read column by column (#32). OCR lines are ordered by rows with skew
  straightened, renders are antialiased, and Devanagari is read at 240 dpi or more (#33).
- **Headings:** styled headings by type size, weight, capitals or a closing colon, with OCR size estimated from glyph
  widths (#34, #36, #39). Bold headings that open a paragraph become `run_in_heading` candidates (#40). Running headers
  are dropped, but a larger heading repeated on every page is kept (#41).
- **Layout:** `extraction/lines.jsonl`, every printed line with its box, size, weight, slant, face, alignment, indent and
  exact span of the page text (#35).
- **Tables:** tilted ruled tables are straightened by the page slope (#36). Tables without rulings are found from
  column alignment (#37), with cells that wrap kept in their row (#38).
- Page text (`pages.jsonl`) is unchanged on CERC 545/TD/2026 by every change above.

### Also in 0.2.0rc25

- Source-paint visibility (`native_paint_visibility.capture`) reads pages with
  pypdfium2 instead of PyMuPDF, so no runtime path imports AGPL code. Paint order,
  clips, transparency and glyph ink come from pdfium page objects; the BT..ET text
  paints and single-`re` rectangles the rules were written against are read from
  the content stream. 36 fixture pages (30 rule edges and the six pages of CERC
  545/TD/2026) match the PyMuPDF goldens, except reviewed differences listed in
  `tests/goldens/paint_visibility.differences.json`, all of which are equal or more
  conservative. The `[proof]` extra no longer installs PyMuPDF.

- Page readings made ahead of a run (`pdf-ocr-pages`, `legal-l1 --ocr-readings`),
  first released as 0.2.0rc20.post1 (rc20 plus this only). See that entry.

## 0.2.0-rc.22 — 2026-11-15

- Preserve each symbolic table assignment in its own hashed physical cell.
  Emit cell-anchored records in `pdf2data.formulas.v2` where applicable and
  retain verification of the earlier page-anchored schema.
- Reopen the original column labels, symbols and units for sectioned table
  continuations. Keep source cells and review holds intact.

## 0.2.0-rc.21 — 2026-11-15

- Retain a native table row at the top of a continued page when the printed
  vertical rulings share a top and align with the preceding page's grid.
  The added cells remain candidates for source review. The GNA reference
  retains the literal `<132kV` on page 21 and the separate `132 kV` row on page 22.
- Preserve comparison operators as source literals. Treat a clipped numeric
  fragment of a symbolic equation, comparison or longer result as unresolved.
  Keep exact rational checks for complete supported numeric equalities.
- Cross-page table continuation links now say which case they are
  (`header_repeated`, `no_header`, `row_split`), which signals established
  them, and which table they continue. A repeated header is matched by
  similarity, and a "(continued)" marker or a repeated header can join
  fragments that are not at the page edge. Table-context records carry the same
  facts in a new `continuation` object. Cells, grids and table IDs are
  unchanged; continuation link IDs change because the record has new fields.
  This changes processing output. Reprocess affected sources with a new pin.

## 0.2.0rc20.post1 — 2026-11-20

- rc20 plus page readings made ahead of a run, and nothing else. `pdf-ocr-pages`
  reads one page range of a source PDF (pages that would be offered to OCR on
  their native text) with the recognizer `legal-l1` builds, into a JSONL file
  bound to the source PDF and that recognizer. `legal-l1 --ocr-readings` takes
  those readings instead of reading the pages again; any page without one is read
  in the run. Several machines can read the ranges of one long scan at once.
  The extracted text is the same; the report's `ocr_compute` records
  `precomputed_pages` and the readings files when used.

## 0.2.0-rc.19 — 2026-11-03

- Retain complete fact and structure candidates in processed exports, with exact
  artifact hashes and page witnesses. The additive inventory describes the new
  export snapshot; it never reseals an older package.
- Show package source-quality outcomes separately from extraction selection in
  readable documents, page HTML/Markdown and overlay data. Repair holds remain.
- Retain the exact rc18 custody decoder for existing supported operations.
  Existing extraction jobs and consumer pins require explicit adoption.

## 0.2.0-rc.18 — 2026-11-03

- Route exact KrutiDev010 source fonts to Hindi glyph-map review and retain
  known font/inventory holds through capture, assessment and machine decisions.
  Preserve source text; native agreement does not decode or approve language.
- Retain the exact released rc17 decoder for registered custody operations,
  with changed-code refusals and an independently replayed frozen table proof.
  Existing jobs, quality policies and consumer pins require explicit adoption.

## 0.2.0-rc.17 — 2026-11-02

- Give custody, targeted proof and native table review workers isolated Python
  processes with fresh private cache prefixes and bounded cleanup. Keep cache
  writes disabled; environment-only settings do not establish this boundary.
- Retain the exact released rc16 decoder as a historical proof epoch, alongside
  rc12/rc13/rc14 and current code. Changed code and unsupported operations remain
  refused under the existing source, parent and dependency checks.
- Preserve originals, frozen quality proofs, failed receipts and consumer pins.
  Proof reconstruction does not grant semantic, legal or publication acceptance.

## 0.2.0-rc.16 — 2026-11-02

- Bind native grouping strokes and adjacent text blocks to exact independent
  paths, transforms, paint, source rectangles and layout witnesses. Keep group
  and header relationships as candidates; preserve blank cells without filling.
- Account for literal frames, separators and footnote rules using isolated
  original-object raster pixels. Bounding bands grant no ink ownership;
  foreign adjacent paint and genuine glyph intersections remain held.
- Give font traces sharing a paint operation distinct glyph keys and require
  complete paint cardinality before claiming individual-character ink bounds.
- Retain component diagnostics, original packages and failed receipts. Source
  quality repairs create separate immutable successors with fresh registered
  decoder checks; they do not repin jobs or grant legal/publication acceptance.

## 0.2.0-rc.15 — 2026-11-02

- Add bounded named local image-reading candidates with exact original/prompt/profile receipts. Preserve older readings, retain incomplete output and all source-quality holds, and leave selected L1s unchanged.
- Add scoped native source-object/raster accounting without transcription,
  language, layout or page-quality clearance.
- Compare configured multiword operators across explicit layout spacing while
  preserving raw spans, separate numeric checks and frozen quality outcomes.
- Retain the exact released rc14 proof decoder alongside rc12/rc13; require all
  new command modules in distributable-wheel checks.

## 0.2.0-rc.14 — 2026-11-02

- Add explicit bounded English cardinal and printed-percent quantity modes.
  Preserve literal/source spans, comparison context and quality holds; keep
  configured unit hints separate from anchored printed units.
- Add exact rational/null quantity assertions to field checks and enforce the
  quantity-only normalization boundary in the public extraction-rule schema.
- Retain exact released rc12 and rc13 custody decoder compatibility alongside
  current code, with the existing operation, source, dependency and hash gates.
- Qualify seven retained real-source word quantities and separate printed-unit
  witnesses. This does not establish legal, calculation or pipeline acceptance.

## 0.2.0-rc.13 — 2026-11-02

- Replay frozen native proofs with explicit hash-checked custody bindings and an exact captured decoder closure; preserve captured provenance and reject substituted parents or external review inputs.

- Support native table source proofs from installed wheels by requiring all
  proof modules to share the actual current package directory. Mixed modules
  remain refused; captured extraction origins stay data rather than import paths.
- Refuse proof outputs overlapping source packages, extraction runtimes or input
  receipts. Keep incomplete cell review as an explicit terminal hold without
  creating a quality version.
- Qualify the installed route on bounded source cases with existing independent
  cell/region decoders. Preserve raw grids, source text, numeric/operator holds
  and all frozen consumer artifacts; no source acceptance rules are relaxed.

## 0.2.0-rc.12 — 2026-11-02

- Expose `native-whitefill-prose-reproof` over the existing registered source
  proof route. Extend its closed predicates to account for thin, long footer
  rules disjoint from glyphs, alongside exact white paragraph backgrounds.
- Require exact single-column candidate/cell/rectangle ownership, fresh paint
  visibility, independent source lines and all eight ordinary source gates.
  Native table previews include the underlying original-object diagnostics.
- Keep every raw table, selected text, frozen quality ledger and consumer pin.
  Passing proof produces a separate immutable L1 version and re-runs its
  registered decoder. Real grids and ambiguous candidates remain held.
- Bounded source cases and mechanical refusal controls do not establish general
  table accuracy, semantic interpretation or legal/publication acceptance.

## 0.2.0-rc.11 — 2026-11-02

- Add `admit-cached-l1` to verify and copy a pinned legacy `pdf-extract` reading
  into an immutable native package without PDF text extraction, OCR or models.
- Preserve original and cached file hashes, page text/status, table geometry and
  historical receipts; expose cached page dimensions and explicit missing facets.
- Re-derive admission artifacts during ordinary native verification. Configured
  fields can read exact cached spans while every page retains a current source
  proof hold. Migration integrity grants no source or legal acceptance.

## 0.2.0-rc.10 — 2026-11-01

- Add `semantic-fields prepare/run/validate` over verified native multipart
  fields using AskMill's opt-in request/result v2 contract. Models select IDs and
  configured roles; PDF2Data projects exact source parts and retains quality holds.
- Require complete schema-valid responses, selected-atom accounting and pinned
  source/profile/request re-derivation. Runs verify AskMill receipts and settlement;
  failed raw output stays available without repair or provider fallback.
- Include the CERC Sharing supplementary-draft field rules and JSON checks.
  The real-source development run covers seven fields and eight source parts;
  role membership/coverage checks do not establish general semantic accuracy,
  legal acceptance, eligibility or financial correctness.

## 0.2.0-rc.9 — 2026-11-01

- Opt-in fields v3 matches within retained native source units and preserves
  ordered value/capture parts across physical pages. Parent identity, full quality
  observations and page seams remain explicit; separate parents are never joined.
- Native re-derivation rejects modified multipart evidence. Exact source labels
  and JSON check rules evaluate v3; MCP page filtering retains complete records.
- Three development cases cover October COD/GNA, July deviation wording and July
  procedure continuation. These do not establish corpus, legal or formula accuracy.
- V1/v2 interpretation stays page-local. Existing bundles keep captured runtimes;
  consumers explicitly adopt the new wire. Source-image witnesses remain v2-only.

## 0.2.0-rc.8 — 2026-11-01

- Add `fields check` with versioned JSON assertions for field counts, literals,
  source pages, capture bindings and forbidden fragments. New cases require no
  Python changes; source re-derivation remains mandatory.
- Freeze check configuration and report per-assertion expected/actual results,
  uncovered fields and source/rule/evaluator identities. Passing checks does not
  grant source, formula, legal or calculation approval.
- Include the source-main field captures and source-image witness work developed
  after rc.1. Older bundles retain their captured runtimes; adoption requires
  explicit compatibility validation.

- Versioned JSON extraction rules: initialize, catalog, extract, search and evaluate
  new fields across document categories without per-field parser changes.
- Exact source/ruleset provenance, typed date/quantity candidates and bounded regex
  workers; reviewed-reference evaluation reports precision, recall and errors.
- Optional `--rules` / `PDF2DATA_RULES` integration in readable exports, workspace
  processing and MCP `fields` reads. No additional runtime dependency.

## 0.2.0-rc.1 — 2026-10-31

First packaged release candidate of PDF2Data. Existing `local_vector_batch` imports
and the legacy CLI entry point remain compatible.

- Full-document Markdown, HTML, JSON, optional Word and source-linked layout views.
- Compact local upload/workspace with live stages and artifact downloads.
- Source-linked document roles, headers/footers, bilingual metadata and worked-formula candidates.
- Complete physical source-location export, including empty and whitespace readings.
- Native raster evidence and nested-table geometry safeguards; prior outputs remain snapshots.
- Optional MCP server: parse, status and bounded source reads over the same CLI pipeline.
- An agent skill and a small npm launcher, with no automatic AI-model downloads.
- Optional DuckDB/NetworkX profiling example and Cytoscape-compatible graph export.

This is a prerelease. Parsing quality and legal/factual review remain separate.
See the benchmark receipts for the scope of measured results; this release does
not claim a new OCR accuracy score.

## Earlier development notes


- Added resumable source-bound page repair queues, explicit worker-crash retry
  states, model/policy-version attempt keys, and current-page status separate
  from historical attempt counts.
- Replaced fixed OCR worker groups with configurable small page jobs and
  persistent recognizers per process; completion counts unique source/page/text
  receipts and validates full requested coverage.
- Added atomic multi-page repair commits with fresh source quality checks,
  original-version checks, source-review precedence and untouched-page checks.
  Committing local evidence does not declare a remote search index ready.
- Added optional local PDF extraction and a loopback-only drop/review/configure/
  embed/export webpage, including every-page review and bounded advanced
  encoder controls.
- Added local macOS Vision / installed Tesseract OCR, cached Vision compilation,
  garbled native-text detection, retained native/OCR evidence, and explicit
  unreadable/low-confidence blockers.
- Preserved source/page/text hashes, table bounding boxes and blank cells, and
  exact spans for unverified value candidates.
- Added exact pre-windowed `passages` input with owning-chunk offsets and a new
  vector-ID namespace.
- Replaced silent tokenizer truncation with overflow errors in both encoders;
  added effective tokenizer receipts and input-record coverage audits.
- Added local typed-candidate evidence validation / CLI for page hashes, exact
  or explicit whitespace-normalized quote spans, units and role enums. Table
  relationships and semantic roles require review; no facts are auto-verified.
- Added optional tokenizer-offset overflow splitting (default in PDF web jobs),
  bounded token overlap, tokenizer hashes and stable child IDs; safe windows and
  legacy error-policy fingerprints remain unchanged.
- Fixed the module entry point for spawned CPU workers; validated real two-worker
  CPU and Mac GPU runs. Added tests for offset fidelity, coverage gaps, garbled
  text recovery, low-confidence OCR, token overflow and invalid web controls.

Remaining: scanned table row/column reconstruction, institution/date role
validation, clause hierarchy, Windows/Tesseract runtime validation, and broader
extraction/retrieval quality benchmarks. OCR confidence and file integrity do
not establish factual accuracy.
