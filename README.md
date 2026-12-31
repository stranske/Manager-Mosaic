# Manager-Mosaic

Every source of manager communication says something about the same investment. This repo holds the model that lets those statements be compared: a **fact** that carries the **evidence** it came from, contradictions that surface on their own, and a written **investment thesis** monitored against what the documents actually say.

Created 2026-09-04 on the owner's decision, after an inventory of the work environment found the nearest existing tool to be phase one only: a hand-edited data file rendered to a single page, with no comparable synthesis view yet.

## Install

`pip install -e .` installs Manager-Mosaic: the store validator, discrepancy and thesis APIs, `mosaic-import`, and the modules those commands call. It does not install the upstream PDF producers.

`mosaic-run` chains those producers with import and (by default) HTML rendering. Install them separately before using `mosaic-run`:

```bash
pip install -r runner-requirements.txt
```

That file pins `stranske/Inv-Man-Intake` (with Doc-Lineage), and `stranske/Deliverable-Render` at fixed commits.

## Manager folder run (`mosaic-run`)

With runner dependencies installed, point `mosaic-run` at a folder of manager PDFs.

**Page generation** — extract fee facts, import per fund, and write one HTML page per fund that has fee facts:

```bash
mosaic-run <manager_dir> --output <dir> [--fund-map <path>]
```

Stdout is one JSON summary line (`documents`, `pages_written`, error counts, …); exit `0` when every fund and document succeeded, `1` when any fund or document error was recorded, or `2` when the folder is missing, has no PDFs, or producer packages from `runner-requirements.txt` are not installed (stderr names that file). Producer or document failures print one stderr line each in the form `<path>: <producer> <status>: <message>`.

**Cross-document fee scan** — extract and count fee disagreements without importing or rendering:

```bash
mosaic-run <manager_dir> --scan [--tree] [--output <dir>]
```

`--tree` treats each immediate subfolder as one manager (requires `--scan`). Stdout is one scan summary line; details land under the output directory (default `mosaic-scan-run`). Exit `2` with the same `runner-requirements.txt` install hint when producer packages are missing.

## Import run folders

Install the package (`pip install -e .`) and run `mosaic-import` across one or more run folders for a single fund:

```bash
mosaic-import <run_a> <run_b> --output <dir>
```

The command prints `{"discrepancies": ..., "facts": ..., "groups": ...}` as one JSON line and exits `0` (or `2` with the error on stderr when input validation fails).

- **Input:** Each run folder holds `facts.json` (`schema_version: "fact-set/v1"`, `dictionary_version: "1"`, a non-empty `producer`, and a `facts` list) plus `source/<file>` whose SHA-256 matches `evidence.source_id` (and `document_id == "document:" + source_id`). Each fact uses `schema_version: "tracked-variable/v1"`. Supported term: `fees.management_fee_rate` (`ratio_per_year`). PDF fee evidence must carry a zero-based non-negative integer `evidence.locator.page` (for example `0` for the first PDF page). **Cross-repo order:** Manager-Mosaic pins Doc-Lineage at `tests/fixtures/upstream/PINS.json` commit `f1988db038b0151eb9c57f925ccfd60eacb2d571` for `doc-lineage-real-documents`; upstream producers must emit zero-based `locator.page` before deploying this importer.
- **Outputs:** Four deterministic outputs under `<dir>` (no absolute paths in the written JSON):
  1. `mosaic-records.jsonl` — `mosaic-core/v1` `fact` records (`asserted` or `superseded`) followed by `discrepancy` records; each line is JSON with sorted keys and the file ends with a trailing newline. When a producer marks a tracked-variable `status` as `inferred`, the importer adds `basis: "inferred"` on that fact row. That provenance field is separate from mosaic lifecycle `status` (`asserted` versus `superseded`), which only records whether the statement is current for the join.
  2. `render-store.json` — `render-store/v1` store with periods, latest-statement mentions, verbatim `evidence` in `src`, thesis summary, and documents; serialized with sorted keys and a trailing newline.
  3. `document-paths.json` — maps each `source_id` to `source/<sha256><suffix>`; sorted keys and a trailing newline.
  4. `source/<sha256><suffix>` — verbatim binary copies of each cited source file (not JSON; byte-for-byte from the run folder).
- **Statement selection.** The importer groups facts by fund and fee key (`entity_ref`, `ontology_key`). Each producer's document supplies a statement with contiguous steps (`0, 1, ...`) or one unstepped fact. Within each producer's group, `supersedes_variable_id` sets the replaced statement aside before the importer selects the greatest remaining `as_of` date. On that date, equal statements collapse into the one with the last `document_id` in sort order. Distinct statements stay `asserted` and appear in the discrepancy, render-store mentions, and thesis as same-date conflicts. The importer marks replaced statements, older statements, and agreeing copies `superseded` and omits them from the render store and discrepancies.
- **Reported amounts.** When present, `as_reported_value` must be a finite number (not a boolean or string) and `as_reported_unit` a non-empty string. Malformed optional reported fields are refused with exit code `2` and no output directory; omitted fields still display from the canonical `value` and `unit`.
- **Comparison modes.** The generic [Mosaic core fact join](docs/contracts/mosaic-core-v1.md#joining-tracked-variables-and-evidence) requires the same normalized period. The importer's latest-statement comparison uses the same fund and fee key and accepts both same-date and cross-date pairs. For example, 1.75% and 1.25% differ whether both were reported on 2025-02-26 or one was reported on 2025-01-23. The importer compares values in their normalized unit using `math.isclose(..., rel_tol=1e-9, abs_tol=1e-12)`, and a difference in the number of steps also counts. Equal statements agree across dates.
- **Discrepancy and thesis summary.** Each group with differing latest statements emits one `numeric_delta` record, including a group where one producer's same-date statements disagree. Its `comparison_bases` lists `same_date`, `cross_date`, or both, according to which pairs differed. Each statement retains its original `as_of` date and fact IDs. The render store names the comparison mode in the thesis, lists each producer's values and date, and retains evidence on the mentions. A group with one producer and no same-date conflict displays `Single producer (uncorroborated).` A group with equivalent latest statements displays `Sources agree.`

## Upstream reference runs

`tests/fixtures/upstream/` holds committed copies of the reference run folders (`facts.json`, `run.json`, `manifest.json`, and `source/`) emitted by `stranske/Doc-Lineage` and `stranske/Inv-Man-Intake` at the commits pinned in `tests/fixtures/upstream/PINS.json`. Offline join tests in `tests/test_join_reference_runs.py` and `tests/test_join_real_documents.py` import these folders directly without network access.

To regenerate the committed folders from their pinned commits (requires network access and Python 3.13+):

```bash
python scripts/refresh_upstream_fixtures.py
```

Pass `--name <name>` to refresh a single producer, or `--name <name> --commit <sha>` to move a pin to another commit.

`interop/joins.json` declares the verified cross-repo joins: `J1`/`J2` for `stranske/Doc-Lineage`/`stranske/Inv-Man-Intake` at stage `fixtures`, and `J1R`/`J2R` for the same producers at stage `real_documents`, linking each upstream producer to its join test.

## What it is and is not

- **It is** the fact, evidence, entity, period, theme, thesis and gap model, its validator, discrepancy detection, and thesis monitoring.
- **It is not** a document reader. Document identity and text extraction with page pointers belong to `stranske/Doc-Lineage`.
- **It is not** a renderer. Hubs, decks and memos belong to `stranske/Deliverable-Render`.

That split is deliberate: the same three concerns are currently solved three times over in the work environment, once per tracker.

The canonical list of user-facing capabilities, entry points, and probes is in
the [product contract](docs/PRODUCT_CONTRACT.md).

## Invariants taken from real failures, not from theory

1. **Silence is weak evidence, never proof.** A position missing from a document is a gap, not an exit. Inferring a removal from an absence has already produced a wrong finding.
2. **Valid is not undamaged.** A structured file can parse cleanly and still be corrupt: a text substitution once turned a dollar figure into a bare suffix, and a single mistyped identifier once made a whole record vanish from a rendered view with no error. `manager_mosaic.validate_payload(raw_mapping)` checks structure and applicable semantics before constructing a Store, reporting path-qualified violations in one pass. `Store.from_dict` rejects malformed structure with one aggregated ValueError; `validate(Store)` remains the typed semantic API.
3. **An inference is labelled as one.** Every fact carries its source, and anything derived rather than observed is marked, so the two can never be read as the same thing.
4. **One-click back to the document.** A fact whose evidence cannot be opened is not usable for a decision.

## Data and hosting

Synthetic and public inputs only in this repository; no proprietary manager material is ever committed or used in tests. Nothing server-hosted or database-backed runs in the target environment today, so the model works as files and a local command. That is a current constraint rather than a permanent one: where a hosted or database-backed component would genuinely serve a goal that files cannot, the design records the goal, why a local shape cannot reach it, and the accommodation the work IT team would need to grant.

## Interoperability

Field names come from the tool already in use rather than being invented here, and the store aligns with the fleet contracts in `docs/contracts/` (run records, artifact manifests, evidence objects, identity conventions).

### Fact provenance in local results

Pass an explicit `basis` to `manager_mosaic.model.FactRecord` when its source supports
observed/inferred classification; legacy facts remain unknown. The existing
`manager_mosaic.discrepancy.FactRecord` import and constructors remain compatible.
Discrepancy and thesis outputs keep
all contributing fact/value/evidence/basis associations, including mixed bases and
repeated evidence IDs, without changing evaluation policy. Both result types also
expose `bases`, `evidence_bases`, and `value_bases` (the `(value, evidence_id,
basis)` association per contributing fact) directly, and `FactRecord`/`FactBasis` are
importable from the top-level `manager_mosaic` package. `FACT_BASES` is the
canonical supported-basis tuple in `manager_mosaic.model` (also top-level);
validation and its rejection message derive from it, and thesis provenance
accessors include only latest-period facts. The product contract
documents this caller boundary. Verified offline: 83 model tests, 120 focused
model/discrepancy/thesis tests, and 245 full-suite tests passed. Temporarily erasing
the caller's explicit basis in `model.py` failed the named regression; restoring
the source passed. Commands and captured outcomes are in the
[delivery evidence](docs/evidence/issue-101/README.md).

This scope excludes extraction, hosting, and method-to-basis inference. Mention
boolean validation is covered by the merged store-validation candidate; shared
interchange contracts retain their existing owners.
