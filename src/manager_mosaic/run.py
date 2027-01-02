"""One command from a manager PDF folder to a run folder and one HTML page per fund."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from manager_mosaic import scan
from manager_mosaic.documents import find_pdfs, fund_slug, load_fund_map, resolve_fund, sha256_file
from manager_mosaic.extract_folder import (
    _is_legacy_documents_dir,
    _is_legacy_documents_manifest,
    _is_legacy_extract_output_dir,
    _NoPdfsFoundError,
    extract_folder,
)
from manager_mosaic.importer import _latest_distinct_statements, _values_differ

_MANAGEMENT_FEE_KEY = "fees.management_fee_rate"
_PRODUCER_DIRS = ("dl", "imi")
_FUNDS_DIR = "funds"
_EXTRACTION_FAILURES = {"error", "worker_crash", "timeout"}
_DEFAULT_SCAN_OUTPUT = Path("mosaic-scan-run")
_RUNNER_REQUIREMENTS = "runner-requirements.txt"
_RUNNER_IMPORTS: tuple[tuple[str, str], ...] = (
    ("doc_lineage", "doc_lineage.ingest"),
    ("doc_lineage", "doc_lineage.emit.reference_run"),
    ("inv_man_intake", "inv_man_intake.cli.ingest"),
    ("deliverable_render", "deliverable_render.cli.render_html"),
)


def _missing_runner_packages() -> list[str]:
    """Return upstream producer package names that are not importable."""
    missing: list[str] = []
    seen: set[str] = set()
    for package, module in _RUNNER_IMPORTS:
        try:
            importlib.import_module(module)
        except ImportError:
            if package not in seen:
                missing.append(package)
                seen.add(package)
    return missing


def _runner_preflight_message() -> str | None:
    """Actionable stderr text when runner producer packages are missing."""
    missing = _missing_runner_packages()
    if not missing:
        return None
    names = ", ".join(missing)
    return (
        f"error: mosaic-run requires {names}; "
        f"install producer packages with: pip install -r {_RUNNER_REQUIREMENTS}"
    )


def _would_extract_pdfs(manager_dir: Path, *, tree: bool) -> bool:
    """Return whether ``mosaic-run`` would launch per-PDF workers for this folder."""
    if tree:
        return any(sub.is_dir() and find_pdfs(sub) for sub in sorted(manager_dir.iterdir()))
    return bool(find_pdfs(manager_dir))


_SCAN_OUTPUT_MARKER = ".mosaic-scan-output"
_EXTRACT_OUTPUT_MARKER = ".mosaic-extract-output"
_SCAN_ROOT_MANIFEST = ".mosaic-scan-outputs.json"
_EXTRACT_ROOT_MANIFEST = ".mosaic-extract-outputs.json"
_SCAN_ROOT_OUTPUT_FILES: tuple[str, ...] = (
    "documents.json",
    "scan-detail.csv",
    "scan-errors.csv",
)


def _read_fee_facts(run_dir: Path) -> tuple[str | None, list[dict[str, Any]]]:
    """Read a producer's facts if it emitted a run folder."""
    facts_path = run_dir / "facts.json"
    try:
        payload = json.loads(facts_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if not run_dir.exists():
            return None, []
        raise
    facts = payload.get("facts") if isinstance(payload, dict) else None
    if not isinstance(facts, list) or any(
        not isinstance(fact, dict) or not isinstance(fact.get("ontology_key"), str)
        for fact in facts
    ):
        raise ValueError("expected a facts array of objects with ontology keys")
    producer = payload.get("producer")
    fee_facts = [fact for fact in facts if fact["ontology_key"] == _MANAGEMENT_FEE_KEY]
    return (producer if isinstance(producer, str) else None), fee_facts


def _statements_differ(stmt_a: dict[str, Any], stmt_b: dict[str, Any]) -> bool:
    """Compare fee values as the importer does; values it cannot compare count as different."""
    values_a = stmt_a.get("values")
    values_b = stmt_b.get("values")
    if not isinstance(values_a, list) or not isinstance(values_b, list):
        return True
    if any(
        isinstance(value, bool) or not isinstance(value, (int, float))
        for value in [*values_a, *values_b]
    ):
        return True
    return _values_differ(values_a, values_b)


def _latest_by_producer(
    statements: list[dict[str, Any]],
) -> dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """Split each producer's statements into ``(shown, hidden)`` as the importer does.

    Shown statements have distinct values at the latest date after explicit replacements.
    Replaced statements, older statements, and agreeing same-date copies are hidden.
    """
    by_producer: dict[str, list[dict[str, Any]]] = {}
    for statement in statements:
        by_producer.setdefault(statement["producer"], []).append(statement)
    result: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
    for producer in sorted(by_producer):
        candidates = by_producer[producer]
        shown = _latest_distinct_statements(candidates, differ=_statements_differ)
        hidden = [stmt for stmt in candidates if not any(stmt is kept for kept in shown)]
        result[producer] = (shown, hidden)
    return result


def _statements_not_shown(statements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return fee statements hidden behind a producer's latest statement."""
    hidden: list[dict[str, Any]] = []
    for producer, (shown, not_shown) in _latest_by_producer(statements).items():
        for statement in not_shown:
            hidden.append(
                {
                    "sha256": statement["sha256"],
                    "producer": producer,
                    "as_of": statement["as_of"],
                    "shown_instead": shown[0]["sha256"],
                }
            )
    hidden.sort(key=lambda item: (item["producer"], item["as_of"], item["sha256"]))
    return hidden


def _same_date_conflicts(statements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return producers whose latest-date fee statements disagree with each other."""
    conflicts: list[dict[str, Any]] = []
    for producer, (shown, _) in _latest_by_producer(statements).items():
        if len(shown) > 1:
            conflicts.append(
                {
                    "producer": producer,
                    "as_of": shown[0]["as_of"],
                    "documents": sorted(stmt["sha256"] for stmt in shown),
                }
            )
    return conflicts


def _run_stage(command: list[str]) -> tuple[int, str, str]:
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    stderr = (completed.stderr or "").strip()
    last_line = stderr.splitlines()[-1] if stderr else ""
    return completed.returncode, completed.stdout or "", last_line


def _parse_counts(stdout: str) -> dict[str, Any] | None:
    lines = [line for line in stdout.splitlines() if line.strip()]
    if not lines:
        return None
    try:
        payload = json.loads(lines[-1])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _run_fund(
    *,
    fund_name: str,
    entity_ref: str,
    statements: list[dict[str, Any]],
    output_path: Path,
    document_errors: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Import and render one fund. Return ``(summary, error or None)``."""
    slug = entity_ref.split(":", 1)[-1]
    fund_dir = output_path / _FUNDS_DIR / slug
    fund_dir.mkdir(parents=True, exist_ok=True)
    mosaic_dir = fund_dir / "mosaic"
    page_path = fund_dir / f"{slug}.html"
    # A page left by an earlier run must not stand in for this run's result.
    page_path.unlink(missing_ok=True)
    run_dirs = sorted({str(statement["run_dir"]) for statement in statements})

    summary: dict[str, Any] = {
        "fund": fund_name,
        "entity_ref": entity_ref,
        "documents": sorted({statement["sha256"] for statement in statements}),
        "producers": sorted({statement["producer"] for statement in statements}),
        "importer_counts": None,
        "statements_not_shown": _statements_not_shown(statements),
        "same_date_conflicts": _same_date_conflicts(statements),
        "page": None,
    }
    if document_errors:
        summary["document_errors"] = document_errors
    if not statements:
        _write_json(fund_dir / "summary.json", summary)
        return summary, None

    error: dict[str, Any] | None = None

    import_code, import_stdout, import_last = _run_stage(
        [sys.executable, "-m", "manager_mosaic.importer", *run_dirs, "--output", str(mosaic_dir)]
    )
    if import_code != 0:
        error = {"stage": "import", "exit_code": import_code, "message": import_last}
    else:
        summary["importer_counts"] = _parse_counts(import_stdout)
        render_code, _, render_last = _run_stage(
            [
                sys.executable,
                "-m",
                "deliverable_render.cli.render_html",
                "--store",
                str(mosaic_dir / "render-store.json"),
                "--document-paths",
                str(mosaic_dir / "document-paths.json"),
                "--document-root",
                str(mosaic_dir),
                "--out",
                str(page_path),
                "--title",
                fund_name,
            ]
        )
        if render_code != 0:
            page_path.unlink(missing_ok=True)
            error = {"stage": "render", "exit_code": render_code, "message": render_last}
        elif page_path.is_file():
            summary["page"] = page_path.relative_to(output_path).as_posix()
        else:
            error = {"stage": "render", "exit_code": 0, "message": "no page written"}

    if error is not None:
        summary["error"] = error
        error = {"fund": fund_name, "entity_ref": entity_ref, **error}
    _write_json(fund_dir / "summary.json", summary)
    return summary, error


def run_manager(
    manager_dir: Path,
    out_dir: Path,
    *,
    fund_map: dict[str, Any] | None = None,
    workers: int | None = None,
    timeout_seconds: int = 300,
) -> dict[str, Any]:
    """Extract every PDF, then import and render each fund with fee facts."""
    manager_path = manager_dir.expanduser().resolve()
    output_path = out_dir.expanduser().resolve()
    extract_counts = extract_folder(
        manager_path,
        output_path,
        fund_map=fund_map,
        workers=workers,
        timeout_seconds=timeout_seconds,
    )

    records = json.loads((output_path / "documents.json").read_text(encoding="utf-8"))
    funds: dict[str, dict[str, Any]] = {}
    document_errors: list[dict[str, Any]] = []
    documents_without_fee_facts: list[dict[str, Any]] = []

    def note_document_error(fund: dict[str, Any], row: dict[str, Any]) -> None:
        document_errors.append(row)
        fund["document_errors"].append(row)
        fund["has_document_errors"] = True

    for record in records:
        entity_ref = record["entity_ref"]
        fund = funds.get(entity_ref)
        if fund is None:
            fund_name, _, _ = resolve_fund(Path(record["paths"][0]), manager_path.name, fund_map)
            fund = {
                "name": fund_name,
                "statements": [],
                "has_document_errors": False,
                "document_errors": [],
            }
            funds[entity_ref] = fund
        document = {key: record[key] for key in ("sha256", "paths", "entity_ref")}
        status = record["status"]
        if status in _EXTRACTION_FAILURES:
            note_document_error(fund, {**document, "stage": "extract", "status": status})
            continue
        if status == "no_text_layer":
            continue

        doc_dir = output_path / "documents" / record["sha256"]
        errors_before = len(document_errors)
        statements_before = len(fund["statements"])
        producers_meta: dict[str, Any] | None = None
        result_path = doc_dir / "result.json"
        if result_path.is_file():
            result_error: str | None = None
            result_payload: Any = None
            try:
                result_payload = json.loads(result_path.read_text(encoding="utf-8"))
            except OSError as exc:
                result_error = str(exc)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                result_error = f"invalid JSON in result.json ({exc})"
            else:
                if not isinstance(result_payload, dict):
                    result_error = "result.json is not a JSON object"
            if result_error is not None:
                # Without a readable result, nothing ties the cached facts to this fund.
                note_document_error(
                    fund, {**document, "stage": "read_facts", "message": result_error}
                )
                continue
            if isinstance(result_payload.get("producers"), dict):
                producers_meta = result_payload["producers"]
        for sub, sub_status, message in scan.iter_producer_errors(
            producers_meta, entity_ref=entity_ref
        ):
            note_document_error(
                fund,
                {
                    **document,
                    "stage": "extract",
                    "producer": sub,
                    "status": sub_status,
                    "message": message,
                },
            )
        for sub in _PRODUCER_DIRS:
            if scan.producer_has_error_status(producers_meta.get(sub) if producers_meta else None):
                continue
            run_dir = doc_dir / sub
            try:
                producer, fee_facts = _read_fee_facts(run_dir)
            except (OSError, ValueError) as exc:
                note_document_error(
                    fund,
                    {**document, "stage": "read_facts", "producer": sub, "message": str(exc)},
                )
                continue
            if not fee_facts:
                continue
            first = fee_facts[0]
            fee_facts = sorted(
                fee_facts,
                key=lambda fact: fact["step"] if isinstance(fact.get("step"), int) else 0,
            )
            fund["statements"].append(
                {
                    "sha256": record["sha256"],
                    "run_dir": run_dir,
                    "producer": producer or sub,
                    "as_of": str(first.get("as_of", record["as_of"])),
                    "document_id": str(first.get("document_id", "")),
                    "facts": fee_facts,
                    "values": [fact.get("value") for fact in fee_facts],
                }
            )
        if len(document_errors) == errors_before and len(fund["statements"]) == statements_before:
            documents_without_fee_facts.append(document)

    pages_written = 0
    fund_errors: list[dict[str, Any]] = []
    funds_without_fee_facts: list[str] = []
    funds_with_fee_facts = 0
    for entity_ref in sorted(funds):
        fund = funds[entity_ref]
        if fund["statements"]:
            funds_with_fee_facts += 1
        elif not fund["has_document_errors"]:
            funds_without_fee_facts.append(fund["name"])
        summary, error = _run_fund(
            fund_name=fund["name"],
            entity_ref=entity_ref,
            statements=fund["statements"],
            output_path=output_path,
            document_errors=fund["document_errors"] or None,
        )
        if error is not None:
            fund_errors.append(error)
            print(
                f"{fund['name']}: {error['stage']} exited {error['exit_code']}: {error['message']}",
                file=sys.stderr,
            )
        if summary["page"] is not None:
            pages_written += 1
        hidden = summary["statements_not_shown"]
        if hidden:
            print(
                f"{fund['name']}: {len(hidden)} statement(s) with fee facts not shown "
                "(not the latest of their producer)",
                file=sys.stderr,
            )
        for conflict in summary["same_date_conflicts"]:
            print(
                f"{fund['name']}: {conflict['producer']} gave "
                f"{len(conflict['documents'])} conflicting fee statements dated "
                f"{conflict['as_of']}; all are shown as a discrepancy",
                file=sys.stderr,
            )

    run_summary = {
        "manager_dir": str(manager_path),
        "documents": extract_counts["documents"],
        "no_text_layer": extract_counts["no_text_layer"],
        "funds_with_fee_facts": funds_with_fee_facts,
        "pages_written": pages_written,
        "fund_errors": fund_errors,
        "funds_without_fee_facts": funds_without_fee_facts,
        "document_errors": document_errors,
        "documents_without_fee_facts": documents_without_fee_facts,
    }
    _write_json(output_path / "run-summary.json", run_summary)
    return run_summary


def _is_regular_file(path: Path) -> bool:
    return not path.is_symlink() and path.is_file()


def _validate_regular_output_file(path: Path) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"output file path is not a regular file: {path}")


def _is_generated_scan_dir(path: Path) -> bool:
    return _is_regular_file(path / _SCAN_OUTPUT_MARKER) or _is_regular_file(
        path / _EXTRACT_OUTPUT_MARKER
    )


def _is_reusable_output_dir(path: Path, *, allow_legacy: bool = False) -> bool:
    if path.is_symlink():
        return False
    if not path.exists():
        return True
    if not path.is_dir():
        return False
    if _is_generated_scan_dir(path):
        return True
    if allow_legacy and _is_legacy_extract_output_dir(path):
        return True
    return not any(path.iterdir())


def _write_scan_marker(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    marker = path / _SCAN_OUTPUT_MARKER
    _validate_regular_output_file(marker)
    marker.write_text("mosaic-scan-output/v1\n", encoding="utf-8")


def _read_manifest_digests(manifest_path: Path) -> dict[str, str]:
    if manifest_path.is_symlink() or not manifest_path.is_file():
        return {}
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict) or payload.get("version") != 1:
        return {}
    files = payload.get("files")
    if not isinstance(files, dict):
        return {}
    return {
        name: digest
        for name, digest in files.items()
        if isinstance(name, str) and isinstance(digest, str)
    }


def _read_owned_root_outputs(generated_subdir: Path) -> dict[str, str]:
    """Return recorded SHA-256 digests for root report files owned by Mosaic."""
    if (
        generated_subdir.is_symlink()
        or not generated_subdir.is_dir()
        or not _is_generated_scan_dir(generated_subdir)
    ):
        return {}
    recorded: dict[str, str] = {}
    extract_digests = _read_manifest_digests(generated_subdir / _EXTRACT_ROOT_MANIFEST)
    if "documents.json" in extract_digests:
        recorded["documents.json"] = extract_digests["documents.json"]
    scan_digests = _read_manifest_digests(generated_subdir / _SCAN_ROOT_MANIFEST)
    for name in _SCAN_ROOT_OUTPUT_FILES:
        if name in scan_digests:
            recorded[name] = scan_digests[name]
    return recorded


def _write_owned_root_outputs(generated_subdir: Path, output_path: Path) -> None:
    """Record SHA-256 digests of root report files written by ``run_scan``."""
    generated_subdir.mkdir(parents=True, exist_ok=True)
    recorded: dict[str, str] = {}
    for name in _SCAN_ROOT_OUTPUT_FILES:
        dest = output_path / name
        if dest.is_file() and not dest.is_symlink():
            recorded[name] = sha256_file(dest)
    manifest_path = generated_subdir / _SCAN_ROOT_MANIFEST
    _validate_regular_output_file(manifest_path)
    manifest_path.write_text(
        json.dumps({"version": 1, "files": recorded}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _validate_root_output_files(
    output_path: Path,
    generated_subdir: Path,
    *,
    allow_legacy_documents_manifest: bool = False,
) -> None:
    """Reject overwriting unowned or non-file destinations for scan root reports."""
    output_owned = _is_generated_scan_dir(output_path)
    owned_hashes = {} if output_owned else _read_owned_root_outputs(generated_subdir)
    legacy_docs_dir = (
        allow_legacy_documents_manifest
        and not output_owned
        and not _is_generated_scan_dir(generated_subdir)
        and _is_legacy_documents_dir(generated_subdir)
    )
    for name in _SCAN_ROOT_OUTPUT_FILES:
        dest = output_path / name
        if not dest.exists() and not dest.is_symlink():
            continue
        if dest.is_symlink() or not dest.is_file():
            raise ValueError(f"output file path is not a regular file: {dest}")
        if output_owned:
            continue
        if legacy_docs_dir and name == "documents.json" and _is_legacy_documents_manifest(dest):
            continue
        expected_hash = owned_hashes.get(name)
        if expected_hash is None or sha256_file(dest) != expected_hash:
            raise ValueError(f"output path {output_path} collides with existing file {dest}")


def _validate_scan_output_base(target_path: Path, output_path: Path, *, tree: bool) -> None:
    if output_path.exists() and not output_path.is_dir():
        raise ValueError(f"output path is not a directory: {output_path}")
    for ancestor in output_path.parents:
        if ancestor.exists():
            if not ancestor.is_dir():
                raise ValueError(f"output path ancestor is not a directory: {ancestor}")
            break
    generated_subdir = output_path / ("managers" if tree else "documents")
    if generated_subdir.is_symlink() or (
        generated_subdir.exists() and not generated_subdir.is_dir()
    ):
        raise ValueError(f"output path subdirectory is not a directory: {generated_subdir}")
    if tree and target_path.is_relative_to(output_path / "managers"):
        raise ValueError(f"output path {output_path} collides with scan target {target_path}")
    if not tree and target_path.is_relative_to(output_path / "documents"):
        raise ValueError(f"output path {output_path} collides with scan target {target_path}")
    if (
        output_path != target_path
        and output_path.is_relative_to(target_path)
        and not _is_reusable_output_dir(output_path, allow_legacy=not tree)
    ):
        raise ValueError(
            f"output path collides with existing folder inside scan target: {output_path}; "
            "pass an empty or new --output directory"
        )


def _validate_scan_output_ownership(
    target_path: Path,
    output_path: Path,
    *,
    tree: bool,
    manager_dirs: Sequence[Path],
) -> None:
    generated_subdir = output_path / ("managers" if tree else "documents")
    if output_path != target_path:
        _validate_regular_output_file(output_path / _SCAN_OUTPUT_MARKER)
    _validate_regular_output_file(generated_subdir / _SCAN_ROOT_MANIFEST)
    _validate_regular_output_file(generated_subdir / _EXTRACT_ROOT_MANIFEST)
    if tree:
        _validate_regular_output_file(generated_subdir / _SCAN_OUTPUT_MARKER)
        for manager_path in manager_dirs:
            manager_out = output_path / "managers" / manager_path.name
            if manager_out.is_symlink() or (manager_out.exists() and not manager_out.is_dir()):
                raise ValueError(f"output path subdirectory is not a directory: {manager_out}")
            manager_docs = manager_out / "documents"
            if manager_docs.is_symlink() or (manager_docs.exists() and not manager_docs.is_dir()):
                raise ValueError(f"output path subdirectory is not a directory: {manager_docs}")
            _validate_regular_output_file(manager_out / "documents.json")
            _validate_regular_output_file(manager_out / _EXTRACT_OUTPUT_MARKER)
            _validate_regular_output_file(manager_docs / _EXTRACT_OUTPUT_MARKER)
            _validate_regular_output_file(manager_docs / _EXTRACT_ROOT_MANIFEST)
    else:
        _validate_regular_output_file(generated_subdir / _EXTRACT_OUTPUT_MARKER)
    if not _is_reusable_output_dir(generated_subdir, allow_legacy=not tree):
        raise ValueError(
            f"output path {output_path} collides with existing folder {generated_subdir}; "
            "pass an empty or new --output directory"
        )
    _validate_root_output_files(
        output_path,
        generated_subdir,
        allow_legacy_documents_manifest=not tree,
    )
    if tree:
        for manager_path in manager_dirs:
            manager_out = output_path / "managers" / manager_path.name
            if not _is_reusable_output_dir(manager_out):
                raise ValueError(
                    f"output path {output_path} collides with existing folder {manager_out}"
                )
            manager_docs = manager_out / "documents"
            if not _is_reusable_output_dir(manager_docs):
                raise ValueError(
                    f"output path {output_path} collides with existing folder {manager_docs}"
                )


def _missing_target_ancestors(target_path: Path, output_path: Path) -> list[Path]:
    """Return missing directories strictly between ``target_path`` and ``output_path``."""
    if not output_path.is_relative_to(target_path) or output_path == target_path:
        return []
    ancestors: list[Path] = []
    current = output_path.parent
    while current != target_path:
        if not current.exists():
            ancestors.append(current)
        current = current.parent
    return ancestors


def _tree_manager_dirs(root: Path, *, exclude: Path | None = None) -> list[Path]:
    resolved_root = root.expanduser().resolve()
    excluded: set[Path] = set()
    if exclude is not None:
        resolved_exclude = exclude.expanduser().resolve()
        if resolved_exclude == resolved_root:
            managers_dir = resolved_exclude / "managers"
            if managers_dir.exists() and _is_reusable_output_dir(managers_dir):
                excluded.add(managers_dir)
        elif _is_reusable_output_dir(resolved_exclude):
            excluded.add(resolved_exclude)
    return sorted(
        entry
        for entry in root.iterdir()
        if entry.is_dir()
        and not entry.is_symlink()
        and not entry.name.startswith(".")
        and not entry.name.startswith("~$")
        and not _is_generated_scan_dir(entry)
        and entry.resolve() not in excluded
    )


def _manager_default_entity_refs(manager_dirs: Sequence[Path]) -> dict[Path, str | None]:
    """Return disambiguated fallback entity_refs for manager folders that share a slug."""
    by_slug: dict[str, list[Path]] = {}
    for manager_path in manager_dirs:
        by_slug.setdefault(fund_slug(manager_path.name), []).append(manager_path)

    used_refs: set[str] = {
        f"fund:{slug}" for slug, paths in by_slug.items() if slug and len(paths) == 1
    }
    overrides: dict[Path, str | None] = {}
    for slug, paths in by_slug.items():
        if slug and len(paths) == 1:
            overrides[paths[0]] = None
            continue
        prefix = slug if slug else "manager"
        for manager_path in paths:
            digest = hashlib.sha256(manager_path.name.encode("utf-8")).hexdigest()
            width = 8
            candidate = f"fund:{prefix}_{digest[:width]}"
            while candidate in used_refs and width < len(digest):
                width += 4
                candidate = f"fund:{prefix}_{digest[:width]}"
            used_refs.add(candidate)
            overrides[manager_path] = candidate
    return overrides


def run_scan(
    target_dir: Path,
    out_dir: Path,
    *,
    tree: bool = False,
    fund_map: dict[str, Any] | None = None,
    workers: int | None = None,
    timeout_seconds: int = 300,
) -> dict[str, Any]:
    """Extract PDFs for one manager or a tree of manager folders and count fee disagreements."""
    target_path = target_dir.expanduser().resolve()
    output_path = out_dir.expanduser().resolve()
    _validate_scan_output_base(target_path, output_path, tree=tree)
    manager_dirs = _tree_manager_dirs(target_path, exclude=output_path) if tree else [target_path]
    _validate_scan_output_ownership(
        target_path,
        output_path,
        tree=tree,
        manager_dirs=manager_dirs if tree else (),
    )
    if tree and not manager_dirs:
        raise _NoPdfsFoundError(f"no manager subfolders under {target_path}")
    mark_output = output_path != target_path and _is_reusable_output_dir(
        output_path, allow_legacy=not tree
    )
    mark_ancestors = _missing_target_ancestors(target_path, output_path) if mark_output else []
    mark_managers = tree
    if tree:
        default_entity_refs = _manager_default_entity_refs(manager_dirs)
    else:
        default_entity_refs = {target_path: None}

    merged_docs: dict[tuple[str, str], dict[str, Any]] = {}
    rows_by_key: dict[tuple[str, str, str], scan.StatementRow] = {}
    errors_by_key: dict[tuple[str, str, str, str, str], dict[str, str]] = {}
    error_paths_by_key: dict[tuple[str, str, str, str, str], set[str]] = {}

    for manager_path in manager_dirs:
        manager_out = (output_path / "managers" / manager_path.name) if tree else output_path
        try:
            extract_folder(
                manager_path,
                manager_out,
                fund_map=fund_map,
                workers=workers,
                timeout_seconds=timeout_seconds,
                exclude_dir=output_path,
                default_entity_ref=default_entity_refs[manager_path],
            )
        except _NoPdfsFoundError:
            if tree:
                continue
            raise
        if mark_output:
            _write_scan_marker(output_path)
            for ancestor in mark_ancestors:
                _write_scan_marker(ancestor)
        if mark_managers:
            _write_scan_marker(output_path / "managers")

        raw_records = json.loads((manager_out / "documents.json").read_text(encoding="utf-8"))
        manager_records: list[dict[str, Any]] = []
        manager_paths_by_doc: dict[tuple[str, str], list[str]] = {}
        for record in raw_records:
            sha = str(record["sha256"])
            entity_ref = str(record.get("entity_ref", ""))
            rel_paths = (
                [str(Path(manager_path.name) / path) for path in record["paths"]]
                if tree
                else list(record["paths"])
            )
            sorted_paths = sorted(set(rel_paths))
            normalized_record = {**record, "paths": sorted_paths}
            manager_records.append(normalized_record)
            doc_key = (entity_ref, sha)
            manager_paths_by_doc[doc_key] = sorted_paths
            if doc_key in merged_docs:
                existing = merged_docs[doc_key]
                combined_paths = sorted(set(existing["paths"]) | set(sorted_paths))
                preferred = (
                    normalized_record
                    if existing.get("status") != "ok" and normalized_record.get("status") == "ok"
                    else existing
                )
                merged_docs[doc_key] = {**preferred, "paths": combined_paths}
            else:
                merged_docs[doc_key] = normalized_record

        manager_docs_dir = manager_out / "documents"
        ok_doc_keys = {
            (str(doc.get("entity_ref", "")), f"document:{doc['sha256']}")
            for doc in manager_records
            if doc.get("status") == "ok"
        }
        for row in scan.statements(manager_docs_dir):
            if (row["entity_ref"], row["document_id"]) not in ok_doc_keys:
                continue
            row_key = (row["entity_ref"], row["document_id"], row["producer"])
            rows_by_key.setdefault(row_key, row)

        for err in scan.collect_errors(manager_docs_dir, manager_records):
            err_key = (
                err["entity_ref"],
                err["document_sha256"],
                err["producer"],
                err["status"],
                err["message"],
            )
            doc_paths = manager_paths_by_doc.get((err["entity_ref"], err["document_sha256"]))
            path_bucket = error_paths_by_key.setdefault(err_key, set())
            if doc_paths is not None:
                path_bucket.update(doc_paths)
            elif err["paths"]:
                path_bucket.add(err["paths"])
            errors_by_key.setdefault(err_key, err)

    if not merged_docs:
        raise _NoPdfsFoundError(f"no PDF files under {target_path}")

    documents = [merged_docs[key] for key in sorted(merged_docs)]
    readable_documents = sum(1 for doc in documents if doc.get("status") == "ok")
    output_path.mkdir(parents=True, exist_ok=True)
    if mark_output:
        _write_scan_marker(output_path)
        for ancestor in mark_ancestors:
            _write_scan_marker(ancestor)
    if mark_managers:
        _write_scan_marker(output_path / "managers")
    (output_path / "documents.json").write_text(
        json.dumps(documents, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    rows = [rows_by_key[key] for key in sorted(rows_by_key)]
    errors = [
        {**errors_by_key[key], "paths": "; ".join(sorted(error_paths_by_key[key]))}
        for key in sorted(errors_by_key)
    ]
    no_text_layer = {
        str(doc["sha256"]) for doc in documents if doc.get("status") == "no_text_layer"
    }
    n, d, m, k = scan.count(rows, no_text_layer, documents)
    detail_path, errors_path = scan.write_detail(
        output_path / "scan-detail.csv",
        rows,
        documents,
        errors=errors,
    )
    generated_subdir = output_path / ("managers" if tree else "documents")
    _write_owned_root_outputs(generated_subdir, output_path)
    return {
        "counts": (n, d, m, k),
        "line": scan.format_line(n, d, m, k),
        "unmapped_documents": sum(doc.get("fund_basis") == "unmapped" for doc in documents),
        "errors": errors,
        "detail_path": detail_path,
        "errors_path": errors_path,
        "readable_documents": readable_documents,
        "documents_discovered": len(documents),
    }


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for ``mosaic-run``."""
    parser = argparse.ArgumentParser(
        prog="mosaic-run",
        description=(
            "Extract fee facts from every PDF in a manager folder and write one HTML page "
            "per fund with fee facts, or scan for cross-document fee disagreements."
        ),
    )
    parser.add_argument("manager_dir", type=Path)
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output directory (defaults to mosaic-scan-run with --scan).",
    )
    parser.add_argument("--fund-map", type=Path, default=None)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--timeout-seconds", type=int, default=300)
    parser.add_argument(
        "--scan", action="store_true", help="Count cross-document fee disagreements."
    )
    parser.add_argument(
        "--tree",
        action="store_true",
        help="With --scan, treat each immediate subfolder as one manager.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.tree and not args.scan:
        print("error: --tree requires --scan", file=sys.stderr)
        return 2

    if args.scan and args.workers is not None and args.workers < 1:
        print(f"error: --workers must be at least 1, got {args.workers}", file=sys.stderr)
        return 2

    manager_dir = args.manager_dir.expanduser().resolve()
    if not manager_dir.is_dir():
        print(f"error: manager folder not found: {manager_dir}", file=sys.stderr)
        return 2

    try:
        fund_map_payload = load_fund_map(args.fund_map) if args.fund_map is not None else None
    except (OSError, ValueError) as exc:
        print(f"error: invalid fund map: {exc}", file=sys.stderr)
        return 2

    if _would_extract_pdfs(manager_dir, tree=bool(args.scan and args.tree)) and (
        preflight := _runner_preflight_message()
    ):
        print(preflight, file=sys.stderr)
        return 2

    if args.scan:
        output_dir = args.output if args.output is not None else _DEFAULT_SCAN_OUTPUT
        try:
            result = run_scan(
                manager_dir,
                output_dir,
                tree=args.tree,
                fund_map=fund_map_payload,
                workers=args.workers,
                timeout_seconds=args.timeout_seconds,
            )
        except FileNotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

        print(result["line"])
        if args.fund_map is None:
            print("no fund map: each manager folder is counted as one fund", file=sys.stderr)
        else:
            print(f"fund map: {args.fund_map}", file=sys.stderr)
            if unmapped := result["unmapped_documents"]:
                print(
                    f"warning: {unmapped} PDFs did not match the fund map; "
                    "see scan-detail.csv for the paths to map",
                    file=sys.stderr,
                )
        print(f"errors: {len(result['errors'])}", file=sys.stderr)
        print(f"detail: {result['detail_path']}", file=sys.stderr)
        if result["readable_documents"] == 0:
            discovered = result["documents_discovered"]
            print(
                f"error: no PDFs could be read (0 of {discovered} discovered)",
                file=sys.stderr,
            )
            return 1
        return 0

    if args.output is None:
        parser.error("the following arguments are required: --output")

    try:
        summary = run_manager(
            manager_dir,
            args.output,
            fund_map=fund_map_payload,
            workers=args.workers,
            timeout_seconds=args.timeout_seconds,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    counts = {
        "documents": summary["documents"],
        "no_text_layer": summary["no_text_layer"],
        "funds_with_fee_facts": summary["funds_with_fee_facts"],
        "pages_written": summary["pages_written"],
        "fund_errors": len(summary["fund_errors"]),
        "funds_without_fee_facts": len(summary["funds_without_fee_facts"]),
        "document_errors": len(summary["document_errors"]),
        "documents_without_fee_facts": len(summary["documents_without_fee_facts"]),
    }
    for row in summary["document_errors"]:
        line = scan.format_run_document_error_stderr(row)
        if line:
            print(line, file=sys.stderr)
    print(json.dumps(counts, sort_keys=True))
    return 1 if summary["fund_errors"] or summary["document_errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
