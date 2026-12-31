"""Walk a manager folder of PDFs and run Doc-Lineage and Inv-Man-Intake per document."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, cast

from manager_mosaic.documents import (
    WORKER_VERSION,
    find_pdfs,
    group_by_content,
    load_fund_map,
    resolve_as_of_for_document,
    resolve_fund,
    sha256_file,
)

logger = logging.getLogger(__name__)

_DOCUMENTS_DIR = "documents"
_RESULT_NAME = "result.json"
_EXTRACT_OUTPUT_MARKER = ".mosaic-extract-output"
_EXTRACT_OUTPUT_MANIFEST = ".mosaic-extract-outputs.json"
_COVER_DATE_CACHE = ".mosaic-cover-date-cache.json"
_SCAN_OUTPUT_MARKER = ".mosaic-scan-output"
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_LEGACY_DOC_CHILDREN = frozenset({_RESULT_NAME, "dl", "imi"})


class _NoPdfsFoundError(FileNotFoundError):
    """Raised when a manager folder contains no discoverable PDF files."""


def _write_result_json(path: Path, payload: dict[str, Any]) -> None:
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        delete=False,
        suffix=".tmp",
    ) as handle:
        handle.write(text)
        tmp_path = Path(handle.name)
    tmp_path.replace(path)


def _read_result(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("worker_version") != WORKER_VERSION:
        return None
    return cast(dict[str, Any], payload)


def _stored_result_is_corrupt(path: Path) -> bool:
    """Return True when ``result.json`` exists but is not a JSON object."""
    if not path.is_file():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return True
    return not isinstance(payload, dict)


def _has_producer_output(doc_dir: Path) -> bool:
    return any((doc_dir / sub / "facts.json").is_file() for sub in ("dl", "imi"))


def _read_cover_date_cache(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("ignoring unreadable cover-date cache %s: %s", path, exc)
        return {}
    if not isinstance(payload, dict):
        logger.warning("ignoring malformed cover-date cache %s", path)
        return {}
    cleaned: dict[str, dict[str, Any]] = {}
    for sha, entry in payload.items():
        if isinstance(sha, str) and isinstance(entry, dict):
            cleaned[sha] = dict(entry)
    return cleaned


def _write_cover_date_cache(path: Path, payload: dict[str, dict[str, Any]]) -> None:
    _write_result_json(path, cast(dict[str, Any], payload))


def _cached_result_matches(
    cached: dict[str, Any],
    *,
    entity_ref: str,
    as_of: str,
    as_of_basis: str | None,
) -> bool:
    cached_basis = cached.get("as_of_basis")
    if as_of_basis is None:
        basis_matches = cached_basis in (None, "")
    else:
        basis_matches = cached_basis == as_of_basis
    return cached.get("entity_ref") == entity_ref and cached.get("as_of") == as_of and basis_matches


def _fee_facts_in_document(doc_dir: Path) -> int:
    total = 0
    for sub in ("dl", "imi"):
        facts_path = doc_dir / sub / "facts.json"
        if not facts_path.is_file():
            continue
        try:
            raw = json.loads(facts_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        facts = raw.get("facts", [])
        if not isinstance(facts, list):
            continue
        total += sum(
            1
            for fact in facts
            if isinstance(fact, dict) and fact.get("ontology_key") == "fees.management_fee_rate"
        )
    return total


def _document_status(result: dict[str, Any] | None, *, run_status: str | None) -> str:
    if run_status is not None:
        return run_status
    if result is None:
        return "error"
    return str(result.get("status", "error"))


def _run_worker(
    command: list[str],
    *,
    timeout_seconds: int,
) -> tuple[int, str, str]:
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )
    stderr = completed.stderr or ""
    last_line = stderr.strip().splitlines()[-1] if stderr.strip() else ""
    return completed.returncode, stderr, last_line


def _is_regular_file(path: Path) -> bool:
    return not path.is_symlink() and path.is_file()


def _validate_regular_output_file(path: Path) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"output file path is not a regular file: {path}")


def _is_generated_dir(path: Path) -> bool:
    return _is_regular_file(path / _EXTRACT_OUTPUT_MARKER) or _is_regular_file(
        path / _SCAN_OUTPUT_MARKER
    )


def _is_legacy_doc_result(path: Path, *, expected_sha: str) -> bool:
    if not _is_regular_file(path):
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    return (
        payload.get("sha256") == expected_sha
        and isinstance(payload.get("worker_version"), str)
        and bool(payload["worker_version"])
        and isinstance(payload.get("status"), str)
        and bool(payload["status"])
        and isinstance(payload.get("entity_ref"), str)
        and isinstance(payload.get("producers"), dict)
    )


def _is_legacy_documents_dir(path: Path) -> bool:
    """Return True if ``path`` matches a pre-marker ``extract_folder`` ``documents/`` directory."""
    if path.is_symlink() or not path.is_dir():
        return False
    entries = list(path.iterdir())
    if not entries:
        return False
    valid_results = 0
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir():
            return False
        if _SHA256_HEX_RE.fullmatch(entry.name) is None:
            return False
        for child in entry.iterdir():
            if child.is_symlink() or child.name not in _LEGACY_DOC_CHILDREN:
                return False
            if child.name == _RESULT_NAME:
                if not child.is_file():
                    return False
            elif not child.is_dir():
                return False
        if _is_legacy_doc_result(entry / _RESULT_NAME, expected_sha=entry.name):
            valid_results += 1
    return valid_results > 0


def _is_legacy_documents_manifest(path: Path) -> bool:
    """Return True if ``path`` matches a pre-marker ``extract_folder`` ``documents.json`` file."""
    if not _is_regular_file(path):
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(payload, list):
        return False
    for item in payload:
        if not isinstance(item, dict):
            return False
        sha = item.get("sha256")
        paths = item.get("paths")
        if (
            not isinstance(sha, str)
            or _SHA256_HEX_RE.fullmatch(sha) is None
            or not isinstance(paths, list)
            or not all(isinstance(p, str) for p in paths)
            or not isinstance(item.get("entity_ref"), str)
            or not isinstance(item.get("status"), str)
        ):
            return False
    return True


def _is_legacy_run_summary(path: Path) -> bool:
    if not _is_regular_file(path):
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    documents = payload.get("documents")
    pages_written = payload.get("pages_written")
    funds_with_fee_facts = payload.get("funds_with_fee_facts")
    return (
        isinstance(payload.get("manager_dir"), str)
        and isinstance(documents, int)
        and not isinstance(documents, bool)
        and isinstance(pages_written, int)
        and not isinstance(pages_written, bool)
        and isinstance(funds_with_fee_facts, int)
        and not isinstance(funds_with_fee_facts, bool)
    )


def _is_legacy_funds_dir(path: Path) -> bool:
    if path.is_symlink() or not path.is_dir():
        return False
    for entry in path.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            return False
        summary_path = entry / "summary.json"
        if not _is_regular_file(summary_path):
            return False
        try:
            payload = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return False
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("entity_ref"), str)
            or not isinstance(payload.get("fund"), str)
        ):
            return False
    return True


def _is_legacy_extract_output_dir(path: Path) -> bool:
    """Return True if ``path`` matches a pre-marker ``extract_folder`` or ``run_manager`` output."""
    if path.is_symlink() or not path.is_dir():
        return False
    if _is_legacy_documents_dir(path):
        return True
    docs_dir = path / _DOCUMENTS_DIR
    if not _is_legacy_documents_dir(docs_dir):
        return False
    for entry in path.iterdir():
        if entry.is_symlink():
            return False
        if entry.name == _DOCUMENTS_DIR:
            continue
        if entry.name == "documents.json":
            if not _is_legacy_documents_manifest(entry):
                return False
        elif entry.name == "run-summary.json":
            if not _is_legacy_run_summary(entry):
                return False
        elif entry.name == "funds":
            if not _is_legacy_funds_dir(entry):
                return False
        else:
            return False
    return True


def _is_reusable_output_dir(path: Path) -> bool:
    if path.is_symlink():
        return False
    if not path.exists():
        return True
    if not path.is_dir():
        return False
    if _is_generated_dir(path):
        return True
    if _is_legacy_extract_output_dir(path):
        return True
    return not any(path.iterdir())


def _is_inside_generated_subdir(
    path: Path,
    root: Path,
    cache: dict[Path, bool],
) -> bool:
    parent = path.parent
    while parent != root:
        cached = cache.get(parent)
        if cached is None:
            cached = _is_generated_dir(parent) or _is_legacy_documents_dir(parent)
            cache[parent] = cached
        if cached:
            return True
        next_parent = parent.parent
        if next_parent == parent:
            break
        parent = next_parent
    return False


def _excluded_roots(
    manager_path: Path,
    output_path: Path,
    exclude_dir: Path | None,
) -> tuple[Path, ...]:
    excluded: list[Path] = []
    if output_path.exists() and not output_path.is_dir():
        raise ValueError(f"output directory is not a directory: {output_path}")
    for ancestor in output_path.parents:
        if ancestor.exists():
            if not ancestor.is_dir():
                raise ValueError(f"output directory ancestor is not a directory: {ancestor}")
            break
    docs_dir = output_path / _DOCUMENTS_DIR
    if docs_dir.is_symlink() or (docs_dir.exists() and not docs_dir.is_dir()):
        raise ValueError(f"output directory subdirectory is not a directory: {docs_dir}")
    _validate_regular_output_file(output_path / "documents.json")
    if output_path != manager_path:
        _validate_regular_output_file(output_path / _EXTRACT_OUTPUT_MARKER)
    _validate_regular_output_file(docs_dir / _EXTRACT_OUTPUT_MARKER)
    _validate_regular_output_file(docs_dir / _EXTRACT_OUTPUT_MANIFEST)
    _validate_regular_output_file(docs_dir / _COVER_DATE_CACHE)
    if manager_path.is_relative_to(docs_dir):
        raise ValueError(
            f"output directory {output_path} collides with manager folder {manager_path}"
        )
    if output_path == manager_path:
        if docs_dir.exists():
            if not _is_reusable_output_dir(docs_dir):
                raise ValueError(
                    f"output directory {output_path} collides with existing folder {docs_dir}; "
                    "pass an empty or new --output directory"
                )
            excluded.append(docs_dir)
    elif output_path.is_relative_to(manager_path):
        if not _is_reusable_output_dir(output_path):
            raise ValueError(
                "output directory collides with existing folder inside manager folder: "
                f"{output_path}; pass an empty or new --output directory"
            )
        excluded.append(output_path)

    if exclude_dir is not None:
        resolved_exclude = exclude_dir.expanduser().resolve()
        if resolved_exclude != manager_path and resolved_exclude.is_relative_to(manager_path):
            excluded.append(resolved_exclude)
    return tuple(excluded)


def extract_folder(
    manager_dir: Path,
    out_dir: Path,
    *,
    fund_map: dict[str, Any] | None = None,
    workers: int | None = None,
    timeout_seconds: int = 300,
    exclude_dir: Path | None = None,
    default_entity_ref: str | None = None,
) -> dict[str, int]:
    manager_path = manager_dir.expanduser().resolve()
    output_path = out_dir.expanduser().resolve()
    excluded = _excluded_roots(manager_path, output_path, exclude_dir)
    generated_dir_cache: dict[Path, bool] = {}
    pdfs = [
        pdf
        for pdf in find_pdfs(manager_path)
        if not any(pdf.is_relative_to(excluded_root) for excluded_root in excluded)
        and not _is_inside_generated_subdir(pdf, manager_path, generated_dir_cache)
    ]
    if not pdfs:
        raise _NoPdfsFoundError(f"no PDF files under {manager_path}")

    grouped = group_by_content(pdfs)
    mark_output = output_path != manager_path and _is_reusable_output_dir(output_path)
    documents_root = output_path / _DOCUMENTS_DIR
    mark_documents = _is_reusable_output_dir(documents_root)
    output_path.mkdir(parents=True, exist_ok=True)
    if mark_output:
        (output_path / _EXTRACT_OUTPUT_MARKER).write_text(
            "mosaic-extract-output/v1\n", encoding="utf-8"
        )
    documents_root.mkdir(parents=True, exist_ok=True)
    if mark_documents:
        (documents_root / _EXTRACT_OUTPUT_MARKER).write_text(
            "mosaic-extract-output/v1\n", encoding="utf-8"
        )

    manager_name = manager_path.name
    pool_size = workers if workers is not None else min(4, os.cpu_count() or 1)
    cover_date_cache_path = documents_root / _COVER_DATE_CACHE
    cover_date_cache = _read_cover_date_cache(cover_date_cache_path)
    initial_cover_date_cache = {sha: dict(entry) for sha, entry in cover_date_cache.items()}

    records: list[dict[str, Any]] = []
    jobs: list[tuple[str, list[Path], Path, str, str, str, str, str, str, str]] = []

    for sha256, paths in sorted(grouped.items()):
        first_path = paths[0]
        relative = first_path.relative_to(manager_path)
        fund_name, entity_ref, fund_basis = resolve_fund(
            relative,
            manager_name,
            fund_map,
            default_entity_ref=default_entity_ref,
        )
        as_of, as_of_basis = resolve_as_of_for_document(
            first_path,
            relative,
            content_sha256=sha256,
            cover_date_cache=cover_date_cache,
        )
        doc_dir = documents_root / sha256
        doc_dir.mkdir(parents=True, exist_ok=True)
        result_path = doc_dir / _RESULT_NAME
        existing = _read_result(result_path)
        if (
            existing is None
            and _stored_result_is_corrupt(result_path)
            and _has_producer_output(doc_dir)
        ):
            records.append(
                {
                    "sha256": sha256,
                    "paths": [str(p.relative_to(manager_path)) for p in sorted(paths)],
                    "entity_ref": entity_ref,
                    "fund_basis": fund_basis,
                    "as_of": as_of,
                    "as_of_basis": as_of_basis,
                    "status": "ok",
                }
            )
            continue
        if existing is not None and _cached_result_matches(
            existing,
            entity_ref=entity_ref,
            as_of=as_of,
            as_of_basis=as_of_basis,
        ):
            records.append(
                {
                    "sha256": sha256,
                    "paths": [str(p.relative_to(manager_path)) for p in sorted(paths)],
                    "entity_ref": entity_ref,
                    "fund_basis": fund_basis,
                    "as_of": as_of,
                    "as_of_basis": as_of_basis,
                    "status": _document_status(existing, run_status=None),
                }
            )
            continue
        jobs.append(
            (
                sha256,
                paths,
                doc_dir,
                str(first_path),
                entity_ref,
                fund_name,
                manager_name,
                as_of,
                as_of_basis,
                fund_basis,
            )
        )

    if cover_date_cache != initial_cover_date_cache:
        _write_cover_date_cache(cover_date_cache_path, cover_date_cache)

    def _execute(
        job: tuple[str, list[Path], Path, str, str, str, str, str, str, str],
    ) -> dict[str, Any]:
        (
            sha256,
            paths,
            doc_dir,
            pdf,
            entity_ref,
            fund_name,
            mgr_name,
            as_of,
            as_of_basis,
            fund_basis,
        ) = job
        command = [
            sys.executable,
            "-m",
            "manager_mosaic.document_worker",
            "--pdf",
            pdf,
            "--out",
            str(doc_dir),
            "--entity-ref",
            entity_ref,
            "--fund-name",
            fund_name,
            "--manager-name",
            mgr_name,
            "--as-of",
            as_of,
            "--as-of-basis",
            as_of_basis,
        ]
        run_status: str | None = None
        try:
            return_code, _, last_line = _run_worker(command, timeout_seconds=timeout_seconds)
            if return_code != 0:
                run_status = "worker_crash"
                payload = {
                    "sha256": sha256,
                    "entity_ref": entity_ref,
                    "as_of": as_of,
                    "as_of_basis": as_of_basis,
                    "status": run_status,
                    "worker_version": WORKER_VERSION,
                    "producers": {},
                    "message": last_line,
                }
                _write_result_json(doc_dir / _RESULT_NAME, payload)
        except subprocess.TimeoutExpired:
            run_status = "timeout"
            payload = {
                "sha256": sha256,
                "entity_ref": entity_ref,
                "as_of": as_of,
                "as_of_basis": as_of_basis,
                "status": run_status,
                "worker_version": WORKER_VERSION,
                "producers": {},
            }
            _write_result_json(doc_dir / _RESULT_NAME, payload)

        result = _read_result(doc_dir / _RESULT_NAME)
        record_as_of = as_of
        record_basis = as_of_basis
        if result is not None:
            cached_as_of = result.get("as_of")
            if isinstance(cached_as_of, str) and cached_as_of:
                record_as_of = cached_as_of
            cached_basis = result.get("as_of_basis")
            if isinstance(cached_basis, str) and cached_basis:
                record_basis = cached_basis
        return {
            "sha256": sha256,
            "paths": [str(p.relative_to(manager_path)) for p in sorted(paths)],
            "entity_ref": entity_ref,
            "fund_basis": fund_basis,
            "as_of": record_as_of,
            "as_of_basis": record_basis,
            "status": _document_status(result, run_status=run_status),
        }

    if jobs:
        with ThreadPoolExecutor(max_workers=pool_size) as executor:
            futures = [executor.submit(_execute, job) for job in jobs]
            for future in as_completed(futures):
                records.append(future.result())

    records.sort(key=lambda item: item["sha256"])
    manifest_path = output_path / "documents.json"
    manifest_path.write_text(
        json.dumps(records, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if _is_generated_dir(documents_root):
        (documents_root / _EXTRACT_OUTPUT_MANIFEST).write_text(
            json.dumps(
                {"version": 1, "files": {"documents.json": sha256_file(manifest_path)}},
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    no_text_layer = sum(1 for rec in records if rec["status"] == "no_text_layer")
    with_fee_facts = sum(
        1 for rec in records if _fee_facts_in_document(documents_root / rec["sha256"]) > 0
    )
    errors = sum(1 for rec in records if rec["status"] in {"error", "worker_crash", "timeout"})
    return {
        "documents": len(records),
        "no_text_layer": no_text_layer,
        "with_fee_facts": with_fee_facts,
        "errors": errors,
    }


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="manager_mosaic.extract_folder")
    parser.add_argument("manager_dir", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fund-map", type=Path, default=None)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--timeout-seconds", type=int, default=300)
    args = parser.parse_args(list(argv) if argv is not None else None)

    manager_dir = args.manager_dir.expanduser().resolve()
    if not manager_dir.is_dir():
        print(f"error: manager folder not found: {manager_dir}", file=sys.stderr)
        return 2

    fund_map_payload: dict[str, Any] | None = None
    if args.fund_map is not None:
        fund_map_payload = load_fund_map(args.fund_map)

    try:
        counts = extract_folder(
            manager_dir,
            args.output,
            fund_map=fund_map_payload,
            workers=args.workers,
            timeout_seconds=args.timeout_seconds,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(json.dumps(counts, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
