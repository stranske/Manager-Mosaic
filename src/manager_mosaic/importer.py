"""Import fact files from run folders, compare latest statements, and write mosaic outputs."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
import sys
from collections.abc import Callable, Sequence
from datetime import date
from itertools import combinations
from pathlib import Path
from typing import Any

from manager_mosaic.evidence import validate_evidence_object

TERMS: dict[str, dict[str, Any]] = {
    "fees.management_fee_rate": {
        "unit": "ratio_per_year",
        "label": "Management fee rate",
        "sign": "non_negative",
        "entity_types": ["fund"],
    }
}

SUPPORTED_FACT_SET_SCHEMA_VERSION = "fact-set/v1"
SUPPORTED_DICTIONARY_VERSION = "1"
SUPPORTED_TRACKED_VARIABLE_SCHEMA_VERSION = "tracked-variable/v1"

_REQUIRED_FACT_FIELDS: tuple[str, ...] = (
    "variable_id",
    "ontology_key",
    "entity_ref",
    "document_id",
    "value",
    "unit",
    "as_of",
    "evidence",
)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ENTITY_REF_RE = re.compile(r"[a-z0-9_]+:[a-z0-9][a-z0-9_.:-]*")


class FactFileError(ValueError):
    """Raised when a run folder's facts.json or cited source files violate import rules."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_valid_iso_date(value: Any) -> bool:
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _index_source_files(run_dir: Path) -> dict[str, Path]:
    source_dir = run_dir / "source"
    if not source_dir.is_dir():
        return {}
    mapping: dict[str, Path] = {}
    for candidate in sorted(p for p in source_dir.rglob("*") if p.is_file()):
        digest = _sha256_file(candidate)
        mapping.setdefault(digest, candidate)
    return mapping


def _reject_nonstandard_constant(token: str) -> None:
    raise ValueError(f"non-standard JSON constant {token!r}")


def _format_fact_error(facts_path: Path | str, variable_id: Any, message: str) -> str:
    var_label = (
        variable_id if isinstance(variable_id, str) and variable_id else "<missing variable_id>"
    )
    return f"{facts_path} (variable_id={var_label}): {message}"


def _pdf_fee_locator_page_violation(evidence: dict[str, Any]) -> str | None:
    """Return an error message when PDF fee evidence lacks a valid zero-based locator.page."""
    locator = evidence.get("locator")
    if not isinstance(locator, dict) or "page" not in locator:
        return "fact-set evidence requires a zero-based locator.page (got locator.page=<missing>)"
    page = locator["page"]
    if isinstance(page, bool) or not isinstance(page, int) or page < 0:
        return f"fact-set evidence requires a zero-based locator.page (got locator.page={page!r})"
    return None


def _validate_statement_steps(
    bucket: Sequence[dict[str, Any]],
    *,
    allow_single_step_fragment: bool = False,
) -> list[dict[str, Any]]:
    has_steps = [("step" in fact and fact["step"] is not None) for fact in bucket]
    if len(bucket) == 1 and not has_steps[0]:
        return list(bucket)

    if not all(has_steps):
        bad_fact = next(
            fact for fact, has_step in zip(bucket, has_steps, strict=True) if not has_step
        )
        raise FactFileError(
            _format_fact_error(
                bad_fact.get("_facts_path", "<facts>"),
                bad_fact.get("variable_id"),
                "statement mixes stepped and unstepped facts or repeats an unstepped fact",
            )
        )

    for fact in bucket:
        step = fact["step"]
        if isinstance(step, bool) or not isinstance(step, int) or step < 0:
            raise FactFileError(
                _format_fact_error(
                    fact.get("_facts_path", "<facts>"),
                    fact.get("variable_id"),
                    f"step must be a non-negative integer, got {step!r}",
                )
            )

    ordered = sorted(bucket, key=lambda fact: int(fact["step"]))
    if allow_single_step_fragment and len(ordered) == 1:
        return ordered

    actual_steps = [int(fact["step"]) for fact in ordered]
    expected_steps = list(range(len(ordered)))
    if actual_steps != expected_steps:
        bad_fact = next(
            fact
            for fact, expected in zip(ordered, expected_steps, strict=True)
            if int(fact["step"]) != expected
        )
        raise FactFileError(
            _format_fact_error(
                bad_fact.get("_facts_path", "<facts>"),
                bad_fact.get("variable_id"),
                f"statement steps must be contiguous 0..{len(ordered) - 1}, got {actual_steps}",
            )
        )

    first_occurrence_by_id: dict[str, tuple[int, Path | str]] = {}
    for fact in ordered:
        variable_id = fact.get("variable_id")
        step = int(fact["step"])
        if isinstance(variable_id, str) and variable_id:
            facts_path = fact.get("_facts_path", "<facts>")
            prior_occurrence = first_occurrence_by_id.get(variable_id)
            if prior_occurrence is not None:
                prior_step, prior_path = prior_occurrence
                location = "in fact-set/v1 file"
                if prior_path != facts_path:
                    location = f"across fact-set/v1 files, including {prior_path}"
                raise FactFileError(
                    _format_fact_error(
                        facts_path,
                        variable_id,
                        f"duplicate variable_id {variable_id!r} {location} "
                        f"(statement steps {prior_step} and {step})",
                    )
                )
            first_occurrence_by_id[variable_id] = (step, facts_path)
    return ordered


def load_fact_file(
    run_dir: Path, *, allow_single_step_fragment: bool = False
) -> list[dict[str, Any]]:
    """Read and validate a run's facts and cited sources.

    The importer can allow a lone step to be completed and validated across run folders.
    """
    run_path = Path(run_dir)
    facts_path = run_path / "facts.json"
    try:
        raw_text = facts_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise FactFileError(f"{facts_path}: unable to read facts.json ({exc})") from exc

    try:
        payload = json.loads(raw_text, parse_constant=_reject_nonstandard_constant)
    except ValueError as exc:
        raise FactFileError(f"{facts_path}: invalid JSON ({exc})") from exc

    if not isinstance(payload, dict):
        raise FactFileError(f"{facts_path}: root must be a JSON object")

    schema_version = payload.get("schema_version")
    if schema_version != SUPPORTED_FACT_SET_SCHEMA_VERSION:
        raise FactFileError(
            f"{facts_path}: schema_version must be {SUPPORTED_FACT_SET_SCHEMA_VERSION!r}, "
            f"got {schema_version!r}"
        )

    dictionary_version = payload.get("dictionary_version")
    if dictionary_version != SUPPORTED_DICTIONARY_VERSION:
        raise FactFileError(
            f"{facts_path}: dictionary_version must be {SUPPORTED_DICTIONARY_VERSION!r}, "
            f"got {dictionary_version!r}"
        )

    producer = payload.get("producer")
    if not isinstance(producer, str) or not producer.strip():
        raise FactFileError(f"{facts_path}: producer must be a non-empty string")

    raw_facts = payload.get("facts")
    if not isinstance(raw_facts, list):
        raise FactFileError(f"{facts_path}: facts must be a list")

    source_by_sha = _index_source_files(run_path)
    validated: list[dict[str, Any]] = []
    seen_entity_ref: str | None = None

    for index, raw_fact in enumerate(raw_facts):
        if not isinstance(raw_fact, dict):
            raise FactFileError(f"{facts_path} (index={index}): fact entry must be a JSON object")

        variable_id = raw_fact.get("variable_id")
        fact_schema_version = raw_fact.get("schema_version")
        if fact_schema_version != SUPPORTED_TRACKED_VARIABLE_SCHEMA_VERSION:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"schema_version must be {SUPPORTED_TRACKED_VARIABLE_SCHEMA_VERSION!r}, "
                    f"got {fact_schema_version!r}",
                )
            )

        for field_name in _REQUIRED_FACT_FIELDS:
            if field_name not in raw_fact:
                raise FactFileError(
                    _format_fact_error(
                        facts_path, variable_id, f"missing required field '{field_name}'"
                    )
                )

        if not isinstance(variable_id, str) or not variable_id.strip():
            raise FactFileError(
                _format_fact_error(
                    facts_path, variable_id, "variable_id must be a non-empty string"
                )
            )

        ontology_key = raw_fact["ontology_key"]
        if not isinstance(ontology_key, str) or ontology_key not in TERMS:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"unsupported ontology_key {ontology_key!r}; supported: {sorted(TERMS)}",
                )
            )

        entity_ref = raw_fact["entity_ref"]
        if not isinstance(entity_ref, str) or not _ENTITY_REF_RE.fullmatch(entity_ref):
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"entity_ref must be a canonical namespaced ID, got {entity_ref!r}",
                )
            )
        if seen_entity_ref is None:
            seen_entity_ref = entity_ref
        elif entity_ref != seen_entity_ref:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"multiple entity_ref values found: {seen_entity_ref!r} and {entity_ref!r}",
                )
            )

        value = raw_fact["value"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise FactFileError(
                _format_fact_error(
                    facts_path, variable_id, f"value must be a finite int or float, got {value!r}"
                )
            )
        try:
            value_is_finite = math.isfinite(value)
        except OverflowError:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"value must be a finite int or float, got {value!r}",
                )
            ) from None
        if not value_is_finite:
            raise FactFileError(
                _format_fact_error(
                    facts_path, variable_id, f"value must be a finite int or float, got {value!r}"
                )
            )

        term_meta = TERMS[ontology_key]
        entity_types = term_meta.get("entity_types")
        if isinstance(entity_types, list):
            allowed_entity_types = frozenset(
                entity_type for entity_type in entity_types if isinstance(entity_type, str)
            )
            entity_type = entity_ref.split(":", 1)[0]
            if entity_type not in allowed_entity_types:
                raise FactFileError(
                    _format_fact_error(
                        facts_path,
                        variable_id,
                        f"entity_ref type {entity_type!r} must be one of "
                        f"{sorted(allowed_entity_types)} for {ontology_key!r}",
                    )
                )

        if term_meta.get("sign") == "non_negative" and value < 0:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"value {value!r} must be >= 0 for {ontology_key!r} (sign non_negative)",
                )
            )

        unit = raw_fact["unit"]
        expected_unit = TERMS[ontology_key]["unit"]
        if unit != expected_unit:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"unit must be {expected_unit!r} for {ontology_key!r}, got {unit!r}",
                )
            )

        if "as_reported_value" in raw_fact:
            as_reported_value = raw_fact["as_reported_value"]
            if isinstance(as_reported_value, bool) or not isinstance(
                as_reported_value, (int, float)
            ):
                raise FactFileError(
                    _format_fact_error(
                        facts_path,
                        variable_id,
                        f"as_reported_value must be a finite int or float, got {as_reported_value!r}",
                    )
                )
            try:
                as_reported_finite = math.isfinite(as_reported_value)
            except OverflowError:
                as_reported_finite = False
            if not as_reported_finite:
                raise FactFileError(
                    _format_fact_error(
                        facts_path,
                        variable_id,
                        f"as_reported_value must be a finite int or float, got {as_reported_value!r}",
                    )
                )

        if "as_reported_unit" in raw_fact:
            as_reported_unit = raw_fact["as_reported_unit"]
            if not isinstance(as_reported_unit, str) or not as_reported_unit:
                raise FactFileError(
                    _format_fact_error(
                        facts_path,
                        variable_id,
                        f"as_reported_unit must be a non-empty string, got {as_reported_unit!r}",
                    )
                )

        as_of = raw_fact["as_of"]
        if not _is_valid_iso_date(as_of):
            raise FactFileError(
                _format_fact_error(
                    facts_path, variable_id, f"as_of must be YYYY-MM-DD, got {as_of!r}"
                )
            )

        evidence = raw_fact["evidence"]
        # Evidence can contain extension fields that the schema does not validate
        # and that the render store carries through unchanged.
        try:
            json.dumps(evidence, allow_nan=False)
        except ValueError as exc:
            raise FactFileError(
                _format_fact_error(facts_path, variable_id, "evidence contains a non-finite number")
            ) from exc
        if isinstance(evidence, dict) and evidence.get("fact_ref") != variable_id:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"evidence.fact_ref {evidence.get('fact_ref')!r} differs from variable_id",
                )
            )

        if ontology_key == "fees.management_fee_rate" and isinstance(evidence, dict):
            page_violation = _pdf_fee_locator_page_violation(evidence)
            if page_violation:
                raise FactFileError(_format_fact_error(facts_path, variable_id, page_violation))

        violations = validate_evidence_object(evidence)
        if violations:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"invalid evidence object: {'; '.join(violations)}",
                )
            )

        if not isinstance(evidence, dict):
            raise FactFileError(
                _format_fact_error(facts_path, variable_id, "evidence must be a JSON object")
            )

        evidence_entity_ref = evidence.get("entity_ref")
        if evidence_entity_ref is not None and evidence_entity_ref != entity_ref:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"evidence.entity_ref {evidence_entity_ref!r} differs from fact entity_ref {entity_ref!r}",
                )
            )

        source_id = evidence.get("source_id")
        document_id = raw_fact["document_id"]
        expected_doc_id = f"document:{source_id}"
        if not isinstance(document_id, str) or document_id != expected_doc_id:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"document_id {document_id!r} must equal {expected_doc_id!r}",
                )
            )

        if not isinstance(source_id, str) or source_id not in source_by_sha:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    variable_id,
                    f"evidence.source_id {source_id!r} matches no file under {run_path / 'source'}",
                )
            )

        evidence_document_ref = evidence.get("document_ref")
        if isinstance(evidence_document_ref, dict):
            evidence_sha256 = evidence_document_ref.get("sha256")
            if evidence_sha256 is not None and evidence_sha256 != source_id:
                raise FactFileError(
                    _format_fact_error(
                        facts_path,
                        variable_id,
                        f"evidence.document_ref.sha256 {evidence_sha256!r} differs from evidence.source_id {source_id!r}",
                    )
                )

        if "step" in raw_fact and raw_fact["step"] is not None:
            step = raw_fact["step"]
            if isinstance(step, bool) or not isinstance(step, int) or step < 0:
                raise FactFileError(
                    _format_fact_error(
                        facts_path,
                        variable_id,
                        f"step must be a non-negative integer, got {step!r}",
                    )
                )

        step_label = raw_fact.get("step_label")
        if step_label is not None and not isinstance(step_label, str):
            raise FactFileError(
                _format_fact_error(facts_path, variable_id, "step_label must be a string")
            )

        enriched = dict(raw_fact)
        enriched["producer"] = producer
        enriched["_source_path"] = source_by_sha[source_id]
        enriched["_facts_path"] = facts_path
        validated.append(enriched)

    buckets: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for fact in validated:
        key = (fact["entity_ref"], fact["ontology_key"], fact["document_id"])
        buckets.setdefault(key, []).append(fact)

    for bucket in buckets.values():
        ordered = _validate_statement_steps(
            bucket, allow_single_step_fragment=allow_single_step_fragment
        )
        as_of_values = {fact["as_of"] for fact in ordered}
        if len(as_of_values) > 1:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    ordered[0].get("variable_id"),
                    f"statement has conflicting as_of dates: {sorted(as_of_values)}",
                )
            )

    return validated


def _statement_variable_ids(statement: dict[str, Any]) -> set[str]:
    return {
        vid
        for fact in statement.get("facts", ())
        if isinstance((vid := fact.get("variable_id")), str) and vid
    }


_SHA256_DIGEST_RE = re.compile(r"^[a-f0-9]{64}$")


def _document_supersedes_digest(fact: dict[str, Any]) -> str | None:
    """Return a validated ``document_ref.supersedes`` digest when paired with evidence."""
    evidence = fact.get("evidence")
    if not isinstance(evidence, dict):
        return None
    document_ref = evidence.get("document_ref")
    if not isinstance(document_ref, dict):
        return None
    supersession_evidence = document_ref.get("supersession_evidence")
    supersedes = document_ref.get("supersedes")
    if not isinstance(supersedes, str) or not _SHA256_DIGEST_RE.fullmatch(supersedes):
        return None
    if not isinstance(supersession_evidence, dict):
        return None
    return supersedes


def _candidates_after_explicit_replacement(
    candidates: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Drop statements explicitly replaced by another candidate in the same bucket."""
    statements_by_variable: dict[str, set[int]] = {}
    statements_by_document_id: dict[str, set[int]] = {}
    for index, statement in enumerate(candidates):
        for variable_id in _statement_variable_ids(statement):
            statements_by_variable.setdefault(variable_id, set()).add(index)
        document_id = statement.get("document_id")
        if isinstance(document_id, str) and document_id:
            statements_by_document_id.setdefault(document_id, set()).add(index)

    replaced: set[int] = set()
    for index, statement in enumerate(candidates):
        for fact in statement.get("facts", ()):
            link = fact.get("supersedes_variable_id")
            if isinstance(link, str):
                # Honor a link only when it names exactly one other statement; an
                # ambiguous link falls through to the (as_of, document_id) selection.
                targets = statements_by_variable.get(link, set()) - {index}
                if len(targets) == 1:
                    replaced.update(targets)
            digest = _document_supersedes_digest(fact)
            if digest is not None:
                target_doc = f"document:{digest}"
                doc_targets = statements_by_document_id.get(target_doc, set()) - {index}
                if len(doc_targets) == 1:
                    replaced.update(doc_targets)

    remaining = [statement for index, statement in enumerate(candidates) if index not in replaced]
    # A replacement cycle removes every candidate; fall back to the tie-break.
    return remaining or list(candidates)


def _latest_distinct_statements(
    candidates: Sequence[dict[str, Any]],
    *,
    differ: Callable[[dict[str, Any], dict[str, Any]], bool],
) -> list[dict[str, Any]]:
    """Select distinct statements at the latest eligible date in descending document order."""
    eligible = _candidates_after_explicit_replacement(candidates)
    latest_as_of = max(stmt["as_of"] for stmt in eligible)
    shown: list[dict[str, Any]] = []
    for stmt in sorted(
        (stmt for stmt in eligible if stmt["as_of"] == latest_as_of),
        key=lambda stmt: stmt["document_id"],
        reverse=True,
    ):
        if all(differ(stmt, kept) for kept in shown):
            shown.append(stmt)
    return shown


def latest_statements(
    facts: Sequence[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, dict[str, Any]]]:
    """Group facts by ``(entity_ref, ontology_key)`` and keep each producer's latest statements."""
    statement_buckets: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for fact in facts:
        bucket_key = (
            fact["entity_ref"],
            fact["ontology_key"],
            fact["producer"],
            fact["document_id"],
        )
        statement_buckets.setdefault(bucket_key, []).append(fact)

    by_group_and_producer: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = {}
    for (entity_ref, ontology_key, producer, document_id), bucket in sorted(
        statement_buckets.items()
    ):
        ordered = _validate_statement_steps(bucket)
        facts_path = ordered[0].get("_facts_path", "<facts>")
        as_of_values = {fact["as_of"] for fact in ordered}
        if len(as_of_values) > 1:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    ordered[0].get("variable_id"),
                    f"statement has conflicting as_of dates: {sorted(as_of_values)}",
                )
            )
        units = {fact["unit"] for fact in ordered}
        if len(units) > 1:
            raise FactFileError(
                _format_fact_error(
                    facts_path,
                    ordered[0].get("variable_id"),
                    f"statement has conflicting units: {sorted(units)}",
                )
            )
        statement = {
            "producer": producer,
            "entity_ref": entity_ref,
            "ontology_key": ontology_key,
            "document_id": document_id,
            "as_of": ordered[0]["as_of"],
            "unit": ordered[0]["unit"],
            "facts": ordered,
            "values": [fact["value"] for fact in ordered],
        }
        by_group_and_producer.setdefault((entity_ref, ontology_key), {}).setdefault(
            producer, []
        ).append(statement)

    result: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for group_key in sorted(by_group_and_producer):
        producer_map: dict[str, dict[str, Any]] = {}
        for producer in sorted(by_group_and_producer[group_key]):
            candidates = by_group_and_producer[group_key][producer]
            winner, *conflicts = _latest_distinct_statements(candidates, differ=_statements_differ)
            winner["same_date_conflicts"] = conflicts
            producer_map[producer] = winner
        result[group_key] = producer_map
    return result


def _producer_latest_statements(stmt: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a producer's latest statement and its same-date conflicts, by ``document_id``."""
    return sorted(
        [stmt, *stmt.get("same_date_conflicts", [])], key=lambda item: item["document_id"]
    )


def _values_differ(values_a: Sequence[int | float], values_b: Sequence[int | float]) -> bool:
    """Return whether two statements' values differ in step count or any step value."""
    if len(values_a) != len(values_b):
        return True
    return any(
        not math.isclose(val_a, val_b, rel_tol=1e-9, abs_tol=1e-12)
        for val_a, val_b in zip(values_a, values_b, strict=True)
    )


def _statements_differ(stmt_a: dict[str, Any], stmt_b: dict[str, Any]) -> bool:
    if stmt_a["unit"] != stmt_b["unit"]:
        raise FactFileError(
            f"cannot compare statements with different units: "
            f"{stmt_a['unit']!r} vs {stmt_b['unit']!r}"
        )
    return _values_differ(stmt_a["values"], stmt_b["values"])


def _make_fact_id(fact: dict[str, Any]) -> str:
    payload = json.dumps(
        [
            fact["ontology_key"],
            fact["entity_ref"],
            f"as_of:{fact['as_of']}",
            fact["value"],
            fact["producer"],
            fact["document_id"],
            fact.get("step"),
        ],
        separators=(",", ":"),
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"fact:{digest}"


def _format_fact_value(fact: dict[str, Any]) -> str:
    if (
        fact.get("as_reported_unit") == "percent_per_year"
        and fact.get("as_reported_value") is not None
    ):
        return f"{fact['as_reported_value']}% a year"
    return f"{fact['value']} {fact['unit']}"


def _source_fact_is_inferred(fact: dict[str, Any]) -> bool:
    return fact.get("status") == "inferred"


def _format_fact_value_with_provenance(fact: dict[str, Any]) -> str:
    value_text = _format_fact_value(fact)
    if _source_fact_is_inferred(fact):
        value_text = f"{value_text} (inferred)"
    return value_text


def _format_mention_text(fact: dict[str, Any]) -> str:
    value_text = _format_fact_value(fact)
    step_label = fact.get("step_label")
    if isinstance(step_label, str) and step_label:
        value_text = f"{value_text} ({step_label})"
    attribution = "inferred by" if _source_fact_is_inferred(fact) else "stated by"
    return f"{value_text}, {attribution} {fact['producer']}"


def _format_thesis(
    latest_by_producer: dict[str, dict[str, Any]],
    comparison_bases: Sequence[str],
) -> str:
    if comparison_bases:
        basis_label = " and ".join(basis.replace("_", "-") for basis in comparison_bases)
        lead = f"Sources differ in {basis_label} comparisons."
    elif len(latest_by_producer) == 1:
        lead = "Single producer (uncorroborated)."
    else:
        lead = "Sources agree."
    clauses = [lead]
    for producer in sorted(latest_by_producer):
        stmt = latest_by_producer[producer]
        values_text = "; conflicting same-date statement: ".join(
            ", then ".join(_format_fact_value_with_provenance(fact) for fact in same_date["facts"])
            for same_date in _producer_latest_statements(stmt)
        )
        clauses.append(f"{producer} ({stmt['as_of']}): {values_text}.")
    return " ".join(clauses)


def import_runs(run_dirs: Sequence[Path], output_dir: Path) -> dict[str, int]:
    """Import run folders, compare latest statements per producer, and write outputs."""
    all_facts: list[dict[str, Any]] = []
    for run_dir in run_dirs:
        all_facts.extend(load_fact_file(Path(run_dir), allow_single_step_fragment=True))

    if not all_facts:
        raise FactFileError("no facts found in input run folders")

    first_entity_ref = all_facts[0]["entity_ref"]
    for fact in all_facts[1:]:
        if fact["entity_ref"] != first_entity_ref:
            raise FactFileError(
                _format_fact_error(
                    fact.get("_facts_path", "<facts>"),
                    fact.get("variable_id"),
                    f"multiple entity_ref values across run folders: "
                    f"{first_entity_ref!r} and {fact['entity_ref']!r}",
                )
            )

    grouped_latest = latest_statements(all_facts)

    latest_statement_keys: set[tuple[str, str, str, str]] = set()
    for (entity_ref, ontology_key), producer_map in grouped_latest.items():
        for producer, stmt in producer_map.items():
            for same_date in _producer_latest_statements(stmt):
                latest_statement_keys.add(
                    (entity_ref, ontology_key, producer, same_date["document_id"])
                )

    fact_records: list[dict[str, Any]] = []
    for fact in all_facts:
        fact_id = _make_fact_id(fact)
        stmt_key = (
            fact["entity_ref"],
            fact["ontology_key"],
            fact["producer"],
            fact["document_id"],
        )
        status = "asserted" if stmt_key in latest_statement_keys else "superseded"
        record: dict[str, Any] = {
            "schema_version": "mosaic-core/v1",
            "record_type": "fact",
            "fact_id": fact_id,
            "fact_key": fact["ontology_key"],
            "entity_ref": fact["entity_ref"],
            "value": fact["value"],
            "unit": fact["unit"],
            "period": f"as_of:{fact['as_of']}",
            "status": status,
            "primary_evidence_id": fact["evidence"]["evidence_id"],
            "producer": fact["producer"],
            "document_id": fact["document_id"],
            "source_variable_id": fact["variable_id"],
        }
        if "step" in fact and fact["step"] is not None:
            record["step"] = fact["step"]
        if "step_label" in fact and fact["step_label"] is not None:
            record["step_label"] = fact["step_label"]
        if _source_fact_is_inferred(fact):
            record["basis"] = "inferred"
        fact_records.append(record)

    fact_records.sort(key=lambda rec: rec["fact_id"])

    discrepancy_records: list[dict[str, Any]] = []
    group_comparison_bases: dict[tuple[str, str], list[str]] = {}

    for group_key in sorted(grouped_latest):
        entity_ref, ontology_key = group_key
        producer_map = grouped_latest[group_key]
        producers = sorted(producer_map)
        shown_statements = [
            same_date
            for producer in producers
            for same_date in _producer_latest_statements(producer_map[producer])
        ]
        comparison_bases = sorted(
            {
                "same_date" if left["as_of"] == right["as_of"] else "cross_date"
                for left, right in combinations(shown_statements, 2)
                if _statements_differ(left, right)
            }
        )
        group_comparison_bases[group_key] = comparison_bases

        if comparison_bases:
            statement_entries: list[dict[str, Any]] = []
            group_fact_ids: list[str] = []
            for stmt in shown_statements:
                stmt_fact_ids = [_make_fact_id(fact) for fact in stmt["facts"]]
                group_fact_ids.extend(stmt_fact_ids)
                statement_entries.append(
                    {
                        "producer": stmt["producer"],
                        "as_of": stmt["as_of"],
                        "unit": stmt["unit"],
                        "values": list(stmt["values"]),
                        "fact_ids": stmt_fact_ids,
                    }
                )
            discrepancy_id = json.dumps(
                [ontology_key, entity_ref, "latest_statement"],
                separators=(",", ":"),
            )
            discrepancy_records.append(
                {
                    "schema_version": "mosaic-core/v1",
                    "record_type": "discrepancy",
                    "discrepancy_id": discrepancy_id,
                    "fact_key": ontology_key,
                    "entity_ref": entity_ref,
                    "fact_ids": sorted(group_fact_ids),
                    "discrepancy_kind": "numeric_delta",
                    "severity": "normal",
                    "status": "open",
                    "comparison_bases": comparison_bases,
                    "statements": statement_entries,
                }
            )

    discrepancy_records.sort(key=lambda rec: rec["discrepancy_id"])

    all_source_files: dict[str, Path] = {}
    for fact in all_facts:
        source_id = fact["evidence"]["source_id"]
        src_path = Path(fact["_source_path"])
        existing = all_source_files.get(source_id)
        if existing is None or src_path.name < existing.name:
            all_source_files[source_id] = src_path

    latest_dates: set[str] = set()
    latest_source_files: dict[str, Path] = {}
    entries: list[dict[str, Any]] = []

    for group_key in sorted(grouped_latest):
        _, ontology_key = group_key
        producer_map = grouped_latest[group_key]
        group_dates = sorted({stmt["as_of"] for stmt in producer_map.values()})
        latest_dates.update(group_dates)

        mentions: list[dict[str, Any]] = []
        for stmt in [
            same_date
            for producer in sorted(producer_map)
            for same_date in _producer_latest_statements(producer_map[producer])
        ]:
            producer = stmt["producer"]
            for fact in stmt["facts"]:
                source_id = fact["evidence"]["source_id"]
                src_path = Path(fact["_source_path"])
                existing = latest_source_files.get(source_id)
                if existing is None or src_path.name < existing.name:
                    latest_source_files[source_id] = src_path

                mention_obj: dict[str, Any] = {
                    "q": fact["as_of"],
                    "entry_id": ontology_key,
                    "text": _format_mention_text(fact),
                    "value": fact["value"],
                    "unit": fact["unit"],
                    "producer": producer,
                    "src": copy.deepcopy(fact["evidence"]),
                }
                if "step" in fact and fact["step"] is not None:
                    mention_obj["step"] = fact["step"]
                mentions.append(mention_obj)

        entries.append(
            {
                "id": ontology_key,
                "name": TERMS[ontology_key]["label"],
                "first": group_dates[0],
                "last": group_dates[-1],
                "thesis": _format_thesis(producer_map, group_comparison_bases[group_key]),
                "mentions": mentions,
            }
        )

    periods = [
        {"id": as_of_date, "sort": index, "label": as_of_date, "kind": "as_of"}
        for index, as_of_date in enumerate(sorted(latest_dates), start=1)
    ]
    documents = [
        {"stable_id": source_id, "name": latest_source_files[source_id].name}
        for source_id in sorted(latest_source_files)
    ]

    render_store: dict[str, Any] = {
        "schema_version": "render-store/v1",
        "fund": {"name": first_entity_ref, "entity_ref": first_entity_ref},
        "periods": periods,
        "entries": entries,
        "themes": [],
        "documents": documents,
        "gaps": [],
    }

    evidence_by_id: dict[str, tuple[dict[str, Any], Path, str]] = {}
    for fact in all_facts:
        evidence = fact["evidence"]
        evidence_id = evidence["evidence_id"]
        facts_path = Path(fact["_facts_path"])
        variable_id = fact["variable_id"]
        prior_record = evidence_by_id.get(evidence_id)
        if prior_record is not None:
            prior_evidence, prior_path, prior_var = prior_record
            if prior_evidence != evidence:
                raise FactFileError(
                    f"{prior_path} (variable_id={prior_var}) and {facts_path} "
                    f"(variable_id={variable_id}): conflicting evidence objects for "
                    f"evidence_id {evidence_id!r}"
                )
        else:
            evidence_by_id[evidence_id] = (evidence, facts_path, variable_id)

    out_path = Path(output_dir).resolve()
    if out_path.is_symlink():
        raise FactFileError(f"{output_dir}: output directory must not be a symlink")

    out_source_dir = out_path / "source"
    if out_source_dir.exists() and out_source_dir.is_symlink():
        raise FactFileError(f"{out_source_dir}: output source directory must not be a symlink")

    output_targets: list[Path] = [
        out_source_dir,
        out_path / "mosaic-records.jsonl",
        out_path / "render-store.json",
        out_path / "document-paths.json",
    ]
    for target in output_targets:
        if target.exists() and target.is_symlink():
            raise FactFileError(f"{target}: output path must not be a symlink")
        try:
            target.resolve(strict=False).relative_to(out_path)
        except ValueError as exc:
            raise FactFileError(f"{target}: output path resolves outside {out_path}") from exc

    out_source_dir.mkdir(parents=True, exist_ok=True)

    document_paths: dict[str, str] = {}
    for source_id in sorted(all_source_files):
        src_path = all_source_files[source_id]
        dest_name = f"{source_id}{src_path.suffix}"
        dest_path = out_source_dir / dest_name
        if dest_path.is_symlink():
            raise FactFileError(f"{dest_path}: output destination must not be a symlink")
        try:
            dest_path.resolve(strict=False).relative_to(out_path)
        except ValueError as exc:
            raise FactFileError(f"{dest_path}: output path resolves outside {out_path}") from exc
        raw_bytes = src_path.read_bytes()
        digest = hashlib.sha256(raw_bytes).hexdigest()
        if digest != source_id:
            raise FactFileError(
                f"{src_path}: source file SHA-256 {digest!r} does not match "
                f"evidence.source_id {source_id!r}"
            )
        dest_path.write_bytes(raw_bytes)
        document_paths[source_id] = f"source/{dest_name}"

    records_lines = [
        json.dumps(record, sort_keys=True) for record in [*fact_records, *discrepancy_records]
    ]
    (out_path / "mosaic-records.jsonl").write_text(
        "\n".join(records_lines) + "\n",
        encoding="utf-8",
    )
    (out_path / "render-store.json").write_text(
        json.dumps(render_store, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (out_path / "document-paths.json").write_text(
        json.dumps(document_paths, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    return {
        "groups": len(grouped_latest),
        "facts": len(fact_records),
        "discrepancies": len(discrepancy_records),
    }


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for ``mosaic-import``."""
    parser = argparse.ArgumentParser(
        prog="mosaic-import",
        description=(
            "Read fact files from run folders, compare the latest statement per producer, "
            "and write discrepancy records and a render store."
        ),
    )
    parser.add_argument(
        "run_dirs",
        metavar="RUN_DIR",
        nargs="+",
        type=Path,
        help="One or more run folders containing facts.json and source/.",
    )
    parser.add_argument(
        "--output",
        metavar="DIR",
        required=True,
        type=Path,
        help="Output folder for generated records, render store, and copied source files.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        counts = import_runs(args.run_dirs, args.output)
    except FactFileError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(counts, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
