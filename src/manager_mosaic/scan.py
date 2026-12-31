"""Scan extracted per-document fee facts and count cross-document disagreements."""

from __future__ import annotations

import csv
import json
from collections.abc import Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, TypedDict

from manager_mosaic.importer import FactFileError, load_fact_file

_MANAGEMENT_FEE_KEY = "fees.management_fee_rate"
_PRODUCER_DIRS: tuple[str, ...] = ("dl", "imi")
_ROUND_DECIMALS = 10
_SKIP_DOC_STATUSES = frozenset({"error", "timeout", "worker_crash", "no_text_layer"})
_ERROR_STATUSES = frozenset({"timeout", "worker_crash", "error", "entity_ref_mismatch"})

DETAIL_COLUMNS: tuple[str, ...] = (
    "entity_ref",
    "fund_basis",
    "document_sha256",
    "paths",
    "as_of",
    "as_of_basis",
    "producer",
    "values",
    "status",
)
ERROR_COLUMNS: tuple[str, ...] = (
    "entity_ref",
    "document_sha256",
    "paths",
    "producer",
    "status",
    "message",
)


class StatementRow(TypedDict):
    """One management-fee statement emitted by a producer for a document."""

    entity_ref: str
    document_id: str
    producer: str
    values: list[float]
    as_of: str


def _documents_root(documents_dir: Path) -> Path:
    base = Path(documents_dir)
    nested = base / "documents"
    if nested.is_dir():
        return nested
    return base


def _read_doc_result(doc_dir: Path) -> dict[str, Any] | None:
    result_path = doc_dir / "result.json"
    if not result_path.is_file():
        return None
    try:
        payload = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _doc_sha(document_id: str) -> str:
    return document_id.removeprefix("document:")


def statements(documents_dir: Path) -> list[StatementRow]:
    """Read validated management-fee statements from ``documents/<sha256>/{dl,imi}/facts.json``.

    Returns one row per ``(entity_ref, document_id, producer)`` with step values ordered
    by ``step`` (an unstepped fact is a single value), rounded to 10 decimals, and ``as_of``.
    """
    root = _documents_root(documents_dir)
    if not root.is_dir():
        return []

    rows_by_key: dict[tuple[str, str, str], StatementRow] = {}
    for doc_dir in sorted(root.iterdir()):
        if not doc_dir.is_dir():
            continue
        doc_result = _read_doc_result(doc_dir)
        if doc_result is not None and doc_result.get("status") in _SKIP_DOC_STATUSES:
            continue
        producers_meta = doc_result.get("producers") if isinstance(doc_result, dict) else None
        for sub in _PRODUCER_DIRS:
            if isinstance(producers_meta, dict) and producer_has_error_status(
                producers_meta.get(sub)
            ):
                continue
            run_dir = doc_dir / sub
            if not (run_dir / "facts.json").is_file():
                continue
            try:
                facts = load_fact_file(run_dir)
            except FactFileError:
                continue

            buckets: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
            for fact in facts:
                if fact.get("ontology_key") != _MANAGEMENT_FEE_KEY:
                    continue
                key = (
                    str(fact["entity_ref"]),
                    str(fact["document_id"]),
                    str(fact["producer"]),
                )
                buckets.setdefault(key, []).append(fact)

            for (entity_ref, document_id, producer), bucket in sorted(buckets.items()):
                ordered = sorted(
                    bucket,
                    key=lambda item: int(item["step"]) if item.get("step") is not None else 0,
                )
                values = [round(float(item["value"]), _ROUND_DECIMALS) for item in ordered]
                rows_by_key[(entity_ref, document_id, producer)] = {
                    "entity_ref": entity_ref,
                    "document_id": document_id,
                    "producer": producer,
                    "values": values,
                    "as_of": str(ordered[0]["as_of"]),
                }

    return [rows_by_key[key] for key in sorted(rows_by_key)]


def _normalize_values(values: Sequence[int | float]) -> tuple[float, ...]:
    return tuple(round(float(value), _ROUND_DECIMALS) for value in values)


def _document_shas(
    documents: Collection[str] | Sequence[Mapping[str, Any]] | int,
) -> tuple[int, set[str] | None]:
    if isinstance(documents, bool):
        raise TypeError("documents must not be a bool")
    if isinstance(documents, (str, bytes)):
        raise TypeError("documents must not be a str or bytes")
    if isinstance(documents, int):
        if documents < 0:
            raise ValueError(f"documents count must be non-negative, got {documents}")
        return documents, None
    shas: set[str] = set()
    for item in documents:
        if isinstance(item, Mapping):
            shas.add(str(item["sha256"]))
        else:
            shas.add(str(item))
    return len(shas), shas


def _no_text_count(
    no_text_layer: Collection[str] | Sequence[Mapping[str, Any]] | int,
    *,
    doc_shas: set[str] | None,
    total_docs: int,
) -> int:
    if isinstance(no_text_layer, bool):
        raise TypeError("no_text_layer must not be a bool")
    if isinstance(no_text_layer, (str, bytes)):
        raise TypeError("no_text_layer must not be a str or bytes")
    if isinstance(no_text_layer, int):
        if no_text_layer < 0 or no_text_layer > total_docs:
            raise ValueError(
                f"no_text_layer count ({no_text_layer}) must be between 0 and documents ({total_docs})"
            )
        return no_text_layer
    shas: set[str] = set()
    for item in no_text_layer:
        if isinstance(item, Mapping):
            shas.add(str(item["sha256"]))
        else:
            shas.add(str(item))
    if doc_shas is not None:
        return len(shas & doc_shas)
    if len(shas) > total_docs:
        raise ValueError(
            f"no_text_layer count ({len(shas)}) must be between 0 and documents ({total_docs})"
        )
    return len(shas)


def count(
    rows: Sequence[Mapping[str, Any]],
    no_text_layer: Collection[str] | Sequence[Mapping[str, Any]] | int,
    documents: Collection[str] | Sequence[Mapping[str, Any]] | int,
) -> tuple[int, int, int, int]:
    """Return ``(N, D, M, K)`` for a scan.

    - ``N``: ``entity_ref`` values with management-fee statements from at least 2 distinct
      ``document_id`` values.
    - ``D``: subset of ``N`` whose document statements disagree (comparing full ordered step
      value lists; a difference solely between two producers on the same document does not
      add to ``D``).
    - ``M``: distinct PDFs (by SHA-256) opened.
    - ``K``: subset of ``M`` with status ``no_text_layer``.
    """
    by_entity_doc: dict[str, dict[str, set[tuple[float, ...]]]] = {}
    by_entity_producer_doc: dict[str, dict[str, dict[str, set[tuple[float, ...]]]]] = {}
    for row in rows:
        entity_ref = str(row["entity_ref"])
        document_id = str(row["document_id"])
        producer = str(row.get("producer", ""))
        values = _normalize_values(row["values"])
        by_entity_doc.setdefault(entity_ref, {}).setdefault(document_id, set()).add(values)
        by_entity_producer_doc.setdefault(entity_ref, {}).setdefault(producer, {}).setdefault(
            document_id, set()
        ).add(values)

    multi_doc_entities = 0
    disagreeing_entities = 0
    for entity_ref, by_doc in by_entity_doc.items():
        if len(by_doc) < 2:
            continue
        multi_doc_entities += 1
        producer_disagrees_across_docs = any(
            len(prod_docs) >= 2 and not set.intersection(*prod_docs.values())
            for prod_docs in by_entity_producer_doc[entity_ref].values()
        )
        common_values = set.intersection(*by_doc.values())
        if producer_disagrees_across_docs or not common_values:
            disagreeing_entities += 1

    total_docs, doc_shas = _document_shas(documents)
    skipped_no_text = _no_text_count(no_text_layer, doc_shas=doc_shas, total_docs=total_docs)
    return multi_doc_entities, disagreeing_entities, total_docs, skipped_no_text


def format_line(n: int, d: int, m: int, k: int) -> str:
    """Format the single-line stdout summary for ``mosaic-run --scan``."""
    return (
        f"funds with a management fee stated in two or more documents: {n}; "
        f"of those disagreeing: {d}; "
        f"PDFs scanned: {m}; "
        f"skipped without a text layer: {k}"
    )


def _format_paths(paths: Any) -> str:
    if isinstance(paths, str):
        return paths
    if isinstance(paths, Sequence):
        return "; ".join(str(p) for p in paths)
    return ""


def resolve_document_producers_meta(
    doc: Mapping[str, Any],
    result: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    """Return per-producer metadata from a manifest row or on-disk ``result.json``."""
    producers = doc.get("producers")
    if isinstance(producers, Mapping):
        return producers
    if isinstance(result, Mapping):
        from_result = result.get("producers")
        if isinstance(from_result, Mapping):
            return from_result
    return None


def producer_has_error_status(sub_meta: Any) -> bool:
    """True when a producer record is in a scan error state."""
    return isinstance(sub_meta, Mapping) and str(sub_meta.get("status", "")) in _ERROR_STATUSES


def format_producer_error_message(
    status: str,
    raw_message: Any,
    *,
    entity_ref: str,
) -> str:
    """Build the user-facing message for a failed producer."""
    if raw_message:
        return str(raw_message)
    if status == "entity_ref_mismatch":
        return f"fact entity_ref differs from expected {entity_ref}"
    return status


def format_run_document_error_stderr(error: Mapping[str, Any]) -> str | None:
    """Format one page-mode stderr line for a document error row."""
    producer = error.get("producer")
    has_producer = isinstance(producer, str) and bool(producer)
    paths = error.get("paths")
    if isinstance(paths, list) and paths:
        path = str(paths[0])
    elif isinstance(paths, str):
        path = paths
    else:
        path = str(error.get("sha256", ""))
    status = error.get("status") or error.get("stage") or "error"
    message = error.get("message") or status
    if has_producer:
        return f"{path}: {producer} {status}: {message}"
    if not path:
        return None
    return f"{path}: {status}: {message}"


def iter_producer_errors(
    producers_meta: Mapping[str, Any] | None,
    *,
    entity_ref: str,
) -> Iterator[tuple[str, str, str]]:
    """Yield ``(producer, status, message)`` for each producer in an error state."""
    if not isinstance(producers_meta, Mapping):
        return
    for sub in sorted(producers_meta):
        sub_meta = producers_meta[sub]
        if not producer_has_error_status(sub_meta):
            continue
        sub_status = str(sub_meta.get("status", ""))
        message = format_producer_error_message(
            sub_status, sub_meta.get("message"), entity_ref=entity_ref
        )
        yield str(sub), sub_status, message


def collect_errors(
    documents_dir: Path | None,
    documents: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Collect ``timeout``, ``worker_crash``, ``error``, and ``entity_ref_mismatch`` rows."""
    root = _documents_root(documents_dir) if documents_dir is not None else None
    errors: list[dict[str, str]] = []

    for doc in sorted(
        documents, key=lambda item: (str(item.get("entity_ref", "")), str(item["sha256"]))
    ):
        sha = str(doc["sha256"])
        entity_ref = str(doc.get("entity_ref", ""))
        paths = _format_paths(doc.get("paths", []))
        doc_status = str(doc.get("status", ""))
        doc_dir = (root / sha) if (root is not None and root.is_dir()) else None
        result = _read_doc_result(doc_dir) if doc_dir is not None else None

        producers_meta = resolve_document_producers_meta(doc, result)

        recorded_producer_error = False
        for sub, sub_status, message in iter_producer_errors(producers_meta, entity_ref=entity_ref):
            recorded_producer_error = True
            errors.append(
                {
                    "entity_ref": entity_ref,
                    "document_sha256": sha,
                    "paths": paths,
                    "producer": sub,
                    "status": sub_status,
                    "message": message,
                }
            )

        if doc_status in _ERROR_STATUSES and not recorded_producer_error:
            raw_message = doc.get("message")
            if not raw_message and isinstance(result, dict):
                raw_message = result.get("message")
            if raw_message:
                message = str(raw_message)
            elif doc_status == "timeout":
                message = "worker timed out"
            else:
                message = doc_status
            errors.append(
                {
                    "entity_ref": entity_ref,
                    "document_sha256": sha,
                    "paths": paths,
                    "producer": "",
                    "status": doc_status,
                    "message": message,
                }
            )
            continue

        if doc_status in _SKIP_DOC_STATUSES or doc_dir is None:
            continue

        for sub in _PRODUCER_DIRS:
            if producer_has_error_status(
                producers_meta.get(sub) if isinstance(producers_meta, Mapping) else None
            ):
                continue
            run_dir = doc_dir / sub
            if not (run_dir / "facts.json").is_file():
                continue
            try:
                load_fact_file(run_dir)
            except FactFileError as exc:
                errors.append(
                    {
                        "entity_ref": entity_ref,
                        "document_sha256": sha,
                        "paths": paths,
                        "producer": sub,
                        "status": "error",
                        "message": str(exc),
                    }
                )

    return errors


def write_detail(
    path: Path,
    rows: Sequence[Mapping[str, Any]],
    documents: Sequence[Mapping[str, Any]],
    *,
    errors: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[Path, Path]:
    """Write ``scan-detail.csv`` and ``scan-errors.csv`` and return both paths."""
    target = Path(path)
    if target.suffix.lower() == ".csv":
        detail_path = target
        errors_path = target.parent / "scan-errors.csv"
    else:
        detail_path = target / "scan-detail.csv"
        errors_path = target / "scan-errors.csv"
    detail_path.parent.mkdir(parents=True, exist_ok=True)

    rows_by_sha: dict[str, list[tuple[int, Mapping[str, Any]]]] = {}
    for idx, row in enumerate(rows):
        sha = _doc_sha(str(row["document_id"]))
        rows_by_sha.setdefault(sha, []).append((idx, row))

    sha_doc_counts: dict[str, int] = {}
    for doc in documents:
        sha = str(doc["sha256"])
        sha_doc_counts[sha] = sha_doc_counts.get(sha, 0) + 1

    detail_records: list[dict[str, str]] = []
    emitted_row_indices: set[int] = set()
    for doc in documents:
        sha = str(doc["sha256"])
        doc_entity_ref = str(doc.get("entity_ref", ""))
        candidates = rows_by_sha.get(sha, [])
        if sha_doc_counts[sha] > 1 and doc_entity_ref:
            matched = [
                (idx, row)
                for idx, row in candidates
                if str(row.get("entity_ref", "")) == doc_entity_ref
            ]
        else:
            matched = candidates
        doc_rows = sorted(
            matched,
            key=lambda item: (str(item[1]["entity_ref"]), str(item[1]["producer"])),
        )
        fund_basis = str(doc.get("fund_basis", ""))
        paths = _format_paths(doc.get("paths", []))
        as_of_basis = str(doc.get("as_of_basis", ""))
        status = str(doc.get("status", ""))
        if not doc_rows:
            detail_records.append(
                {
                    "entity_ref": doc_entity_ref,
                    "fund_basis": fund_basis,
                    "document_sha256": sha,
                    "paths": paths,
                    "as_of": str(doc.get("as_of", "")),
                    "as_of_basis": as_of_basis,
                    "producer": "",
                    "values": "",
                    "status": status,
                }
            )
            continue
        for idx, row in doc_rows:
            emitted_row_indices.add(idx)
            values = list(_normalize_values(row["values"]))
            detail_records.append(
                {
                    "entity_ref": str(row.get("entity_ref") or doc_entity_ref),
                    "fund_basis": fund_basis,
                    "document_sha256": sha,
                    "paths": paths,
                    "as_of": str(row.get("as_of") or doc.get("as_of", "")),
                    "as_of_basis": as_of_basis,
                    "producer": str(row.get("producer", "")),
                    "values": json.dumps(values),
                    "status": status,
                }
            )

    for sha, indexed_rows in sorted(rows_by_sha.items()):
        unseen = [(idx, row) for idx, row in indexed_rows if idx not in emitted_row_indices]
        if not unseen:
            continue
        for _, row in sorted(
            unseen, key=lambda item: (str(item[1]["entity_ref"]), str(item[1]["producer"]))
        ):
            values = list(_normalize_values(row["values"]))
            detail_records.append(
                {
                    "entity_ref": str(row.get("entity_ref", "")),
                    "fund_basis": "",
                    "document_sha256": sha,
                    "paths": "",
                    "as_of": str(row.get("as_of", "")),
                    "as_of_basis": "",
                    "producer": str(row.get("producer", "")),
                    "values": json.dumps(values),
                    "status": "",
                }
            )

    detail_records.sort(
        key=lambda item: (item["entity_ref"], item["document_sha256"], item["producer"])
    )

    with detail_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=DETAIL_COLUMNS)
        writer.writeheader()
        writer.writerows(detail_records)

    if errors is None:
        candidate_docs_dir = detail_path.parent / "documents"
        error_rows = collect_errors(
            candidate_docs_dir if candidate_docs_dir.is_dir() else None,
            documents,
        )
    else:
        error_rows = [{col: str(entry.get(col, "")) for col in ERROR_COLUMNS} for entry in errors]

    with errors_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ERROR_COLUMNS)
        writer.writeheader()
        writer.writerows(error_rows)

    return detail_path, errors_path
