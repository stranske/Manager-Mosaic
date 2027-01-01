"""Tests for the mosaic-import run-folder importer."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from manager_mosaic.importer import (
    SUPPORTED_DICTIONARY_VERSION,
    TERMS,
    FactFileError,
    _candidates_after_explicit_replacement,
    import_runs,
    latest_statements,
    load_fact_file,
    main,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
TERMS_JSON_PATH = REPO_ROOT / "docs" / "contracts" / "dictionary" / "terms.json"
UPSTREAM_DIR = REPO_ROOT / "tests" / "fixtures" / "upstream"
MOSAIC_CORE_SCHEMA_PATH = (
    REPO_ROOT / "docs" / "contracts" / "schemas" / "mosaic-core-v1.schema.json"
)
FUND_REF = "fund:summit_arc_special_situations"
BPEA_ENTITY = "fund:bpea_private_equity_fund_ix"
_EXPLICIT_REPLACE_AS_OF = "2025-01-23"
_DOC_LINEAGE_REAL = UPSTREAM_DIR / "doc-lineage-real-documents"
_INV_MAN_REAL = UPSTREAM_DIR / "inv-man-intake-real-documents"


def _make_var_id(seed: str) -> str:
    return f"var:{hashlib.sha256(seed.encode('utf-8')).hexdigest()}"


def test_supported_dictionary_version_matches_terms_json() -> None:
    terms = json.loads(TERMS_JSON_PATH.read_text(encoding="utf-8"))
    assert terms["version"] == SUPPORTED_DICTIONARY_VERSION


@pytest.mark.parametrize(
    "case_name",
    [
        "missing_dictionary_version",
        "unsupported_dictionary_version",
        "missing_tracked_variable_schema_version",
        "unsupported_tracked_variable_schema_version",
    ],
)
def test_version_mismatch_refusals_name_field_and_facts_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    case_name: str,
) -> None:
    bad_var_id = _make_var_id(f"version:{case_name}")
    base_specs = [{"variable_id": bad_var_id, "value": 0.0125, "as_of": "2024-06-30"}]

    if case_name == "missing_dictionary_version":
        run_dir, _, _ = _build_run_folder(
            tmp_path,
            name=case_name,
            producer="stranske/Doc-Lineage",
            source_filename="doc.pdf",
            source_bytes=b"bytes-version",
            fact_specs=base_specs,
            include_dictionary_version=False,
        )
        field_fragment = "dictionary_version"
        expect_var_id = False
    elif case_name == "unsupported_dictionary_version":
        run_dir, _, _ = _build_run_folder(
            tmp_path,
            name=case_name,
            producer="stranske/Doc-Lineage",
            source_filename="doc.pdf",
            source_bytes=b"bytes-version",
            fact_specs=base_specs,
            dictionary_version="9",
        )
        field_fragment = "dictionary_version"
        expect_var_id = False
    elif case_name == "missing_tracked_variable_schema_version":
        run_dir, _, _ = _build_run_folder(
            tmp_path,
            name=case_name,
            producer="stranske/Doc-Lineage",
            source_filename="doc.pdf",
            source_bytes=b"bytes-version",
            fact_specs=[{**base_specs[0], "omit_tracked_variable_schema_version": True}],
        )
        field_fragment = "schema_version"
        expect_var_id = True
    elif case_name == "unsupported_tracked_variable_schema_version":
        run_dir, _, _ = _build_run_folder(
            tmp_path,
            name=case_name,
            producer="stranske/Doc-Lineage",
            source_filename="doc.pdf",
            source_bytes=b"bytes-version",
            fact_specs=[
                {
                    **base_specs[0],
                    "tracked_variable_schema_version": "tracked-variable/v2",
                }
            ],
        )
        field_fragment = "schema_version"
        expect_var_id = True
    else:
        raise AssertionError(f"Unhandled case {case_name}")

    facts_path = run_dir / "facts.json"
    out_dir = tmp_path / f"out_{case_name}"

    with pytest.raises(FactFileError) as exc_info:
        load_fact_file(run_dir)
    error_text = str(exc_info.value)
    assert str(facts_path) in error_text
    assert field_fragment in error_text
    if expect_var_id:
        assert bad_var_id in error_text

    rc = main([str(run_dir), "--output", str(out_dir)])
    captured = capsys.readouterr()
    assert rc == 2
    assert str(facts_path) in captured.err
    assert field_fragment in captured.err
    if expect_var_id:
        assert bad_var_id in captured.err
    assert not out_dir.exists()


def test_mixed_batch_with_unsupported_dictionary_version_writes_no_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_good, _, _ = _build_run_folder(
        tmp_path,
        name="valid_run",
        producer="stranske/Doc-Lineage",
        source_filename="good.pdf",
        source_bytes=b"valid-run-bytes",
        fact_specs=[{"value": 0.0125, "as_of": "2024-06-30"}],
    )
    run_bad, _, _ = _build_run_folder(
        tmp_path,
        name="bad_dictionary",
        producer="stranske/Inv-Man-Intake",
        source_filename="bad.pdf",
        source_bytes=b"bad-run-bytes",
        fact_specs=[{"value": 0.02, "as_of": "2026-03-04"}],
        dictionary_version="9",
    )
    out_dir = tmp_path / "out"

    with pytest.raises(FactFileError, match="dictionary_version"):
        import_runs([run_good, run_bad], out_dir)
    assert not out_dir.exists()

    assert main([str(run_good), str(run_bad), "--output", str(out_dir)]) == 2
    assert "dictionary_version" in capsys.readouterr().err
    assert not out_dir.exists()


def _build_run_folder(
    base_dir: Path,
    *,
    name: str,
    producer: str,
    source_filename: str,
    source_bytes: bytes,
    fact_specs: list[dict[str, Any]],
    schema_version: str = "fact-set/v1",
    dictionary_version: str = "1",
    include_dictionary_version: bool = True,
) -> tuple[Path, str, list[dict[str, Any]]]:
    """Create a run folder containing ``source/<source_filename>`` and ``facts.json``."""
    run_dir = base_dir / name
    source_dir = run_dir / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    source_file = source_dir / source_filename
    source_file.write_bytes(source_bytes)
    source_sha = hashlib.sha256(source_bytes).hexdigest()

    facts: list[dict[str, Any]] = []
    for index, spec in enumerate(fact_specs):
        variable_id = spec.get("variable_id", _make_var_id(f"{name}:{producer}:{index}"))
        evidence_source_id = spec.get("evidence_source_id", source_sha)
        evidence = spec.get(
            "evidence",
            {
                "schema_version": "evidence-object/v1",
                "evidence_id": spec.get("evidence_id", f"ev:{name}:{index}"),
                "fact_ref": spec.get("evidence_fact_ref", variable_id),
                "source_id": evidence_source_id,
                "method": "text",
                "excerpt": spec.get("excerpt", f"Management fee excerpt {index}"),
                "locator": {"page": spec.get("page", index)},
            },
        )
        fact: dict[str, Any] = {
            "variable_id": variable_id,
            "ontology_key": spec.get("ontology_key", "fees.management_fee_rate"),
            "entity_ref": spec.get("entity_ref", FUND_REF),
            "document_id": spec.get("document_id", f"document:{source_sha}"),
            "status": "asserted",
            "value": spec["value"],
            "unit": spec.get("unit", "ratio_per_year"),
            "as_of": spec["as_of"],
            "evidence": evidence,
            "provenance": {"document": {}, "mirror": {}},
        }
        if "as_reported_value" in spec:
            fact["as_reported_value"] = spec["as_reported_value"]
        if "as_reported_unit" in spec:
            fact["as_reported_unit"] = spec["as_reported_unit"]
        if "step" in spec:
            fact["step"] = spec["step"]
        if "step_label" in spec:
            fact["step_label"] = spec["step_label"]
        if "supersedes_variable_id" in spec:
            fact["supersedes_variable_id"] = spec["supersedes_variable_id"]
        if spec.get("omit_tracked_variable_schema_version"):
            pass
        else:
            fact["schema_version"] = spec.get(
                "tracked_variable_schema_version", "tracked-variable/v1"
            )
        facts.append(fact)

    payload: dict[str, Any] = {
        "schema_version": schema_version,
        "producer": producer,
        "facts": facts,
    }
    if include_dictionary_version:
        payload["dictionary_version"] = dictionary_version
    (run_dir / "facts.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return run_dir, source_sha, facts


def _build_two_producer_runs(tmp_path: Path) -> tuple[Path, Path, str, str, list[dict[str, Any]]]:
    run_a, sha_a, facts_a = _build_run_folder(
        tmp_path,
        name="run_doc_lineage",
        producer="stranske/Doc-Lineage",
        source_filename="lpa.pdf",
        source_bytes=b"%PDF-1.4 synthetic LPA bytes for summit arc\n",
        fact_specs=[
            {
                "value": 0.0175,
                "as_reported_value": 1.75,
                "as_reported_unit": "percent_per_year",
                "as_of": "2024-06-30",
                "step": 0,
                "step_label": "Commitment Period",
                "page": 0,
                "excerpt": "1.75% per annum during the Commitment Period",
            },
            {
                "value": 0.0125,
                "as_reported_value": 1.25,
                "as_reported_unit": "percent_per_year",
                "as_of": "2024-06-30",
                "step": 1,
                "step_label": "Post-Commitment Period",
                "page": 1,
                "excerpt": "1.25% per annum thereafter",
            },
        ],
    )
    run_b, sha_b, facts_b = _build_run_folder(
        tmp_path,
        name="run_inv_man_intake",
        producer="stranske/Inv-Man-Intake",
        source_filename="ddq.pdf",
        source_bytes=b"%PDF-1.4 synthetic DDQ bytes for summit arc\n",
        fact_specs=[
            {
                "value": 0.0125,
                "as_reported_value": 1.25,
                "as_reported_unit": "percent_per_year",
                "as_of": "2026-03-04",
                "page": 2,
                "excerpt": "Management fee is 1.25% per year",
            }
        ],
    )
    return run_a, run_b, sha_a, sha_b, [*facts_a, *facts_b]


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_fee_term_metadata_matches_dictionary() -> None:
    dictionary = json.loads(TERMS_JSON_PATH.read_text(encoding="utf-8"))
    term = dictionary["terms"]["fees.management_fee_rate"]
    fee_term = TERMS["fees.management_fee_rate"]
    assert fee_term["unit"] == term["canonical_unit"]
    assert fee_term["sign"] == term["sign"]
    assert fee_term["entity_types"] == term["entity_types"]


@pytest.mark.parametrize(
    ("case_name", "fact_overrides", "expected_fragment"),
    [
        ("zero_fee", {"value": 0.0}, None),
        (
            "negative_fee",
            {"value": -0.0155, "as_reported_value": -1.55, "as_reported_unit": "percent_per_year"},
            "sign non_negative",
        ),
        (
            "manager_entity",
            {"entity_ref": "manager:alpha"},
            "entity_ref type 'manager'",
        ),
    ],
    ids=["zero", "negative", "manager-alpha"],
)
def test_management_fee_entity_and_sign_restrictions(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    case_name: str,
    fact_overrides: dict[str, Any],
    expected_fragment: str | None,
) -> None:
    bad_var_id = _make_var_id(f"fee_restrictions:{case_name}")
    run_dir, _, _ = _build_run_folder(
        tmp_path,
        name=case_name,
        producer="stranske/Doc-Lineage",
        source_filename="lpa.pdf",
        source_bytes=f"%PDF-1.4 fee restriction case {case_name}\n".encode(),
        fact_specs=[
            {
                "variable_id": bad_var_id,
                "value": 0.0125,
                "as_reported_value": 1.25,
                "as_reported_unit": "percent_per_year",
                "as_of": "2024-06-30",
                **fact_overrides,
            }
        ],
    )
    out_dir = tmp_path / "out"

    if expected_fragment is None:
        counts = import_runs([run_dir], out_dir)
        assert counts == {"groups": 1, "facts": 1, "discrepancies": 0}
        assert main([str(run_dir), "--output", str(out_dir / "cli_out")]) == 0
        return

    with pytest.raises(FactFileError) as exc_info:
        load_fact_file(run_dir)
    error_text = str(exc_info.value)
    assert bad_var_id in error_text
    assert expected_fragment in error_text

    rc = main([str(run_dir), "--output", str(out_dir)])
    captured = capsys.readouterr()
    assert rc == 2
    assert bad_var_id in captured.err
    assert expected_fragment in captured.err
    assert not out_dir.exists()


def test_pdf_fee_evidence_with_zero_based_page_zero_imports(tmp_path: Path) -> None:
    run_dir, _, facts = _build_run_folder(
        tmp_path,
        name="page_zero_control",
        producer="stranske/Doc-Lineage",
        source_filename="lpa.pdf",
        source_bytes=b"%PDF-1.4 synthetic LPA bytes for page-zero control\n",
        fact_specs=[
            {
                "value": 0.015,
                "as_reported_value": 1.5,
                "as_reported_unit": "percent_per_year",
                "as_of": "2024-06-30",
                "page": 0,
                "excerpt": "Management fee 1.5% during the commitment period",
            }
        ],
    )
    assert facts[0]["evidence"]["locator"]["page"] == 0
    out_dir = tmp_path / "out"

    counts = import_runs([run_dir], out_dir)

    assert counts == {"groups": 1, "facts": 1, "discrepancies": 0}
    store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
    (mention,) = store["entries"][0]["mentions"]
    assert mention["src"]["locator"]["page"] == 0


def test_fee_evidence_locator_without_page_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad_var_id = _make_var_id("locator_without_page")
    source_bytes = b"locator-without-page-bytes"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    run_dir, _, facts = _build_run_folder(
        tmp_path,
        name="locator_without_page",
        producer="stranske/Doc-Lineage",
        source_filename="lpa.pdf",
        source_bytes=source_bytes,
        fact_specs=[
            {
                "variable_id": bad_var_id,
                "value": 0.015,
                "as_of": "2024-06-30",
                "evidence": {
                    "schema_version": "evidence-object/v1",
                    "evidence_id": "ev:no_page",
                    "fact_ref": bad_var_id,
                    "source_id": source_sha,
                    "method": "text",
                    "excerpt": "Management fee excerpt",
                    "locator": {"order": 17},
                },
            }
        ],
    )
    assert facts[0]["variable_id"] == bad_var_id
    out_dir = tmp_path / "out"
    expected_fragment = "locator.page"

    with pytest.raises(FactFileError) as exc_info:
        load_fact_file(run_dir)
    error_text = str(exc_info.value)
    assert bad_var_id in error_text
    assert expected_fragment in error_text
    assert "locator.page=<missing>" in error_text

    rc = main([str(run_dir), "--output", str(out_dir)])
    captured = capsys.readouterr()
    assert rc == 2
    assert bad_var_id in captured.err
    assert expected_fragment in captured.err
    assert not out_dir.exists()


@pytest.mark.parametrize(
    "invalid_page",
    [True, -1, 1.5, "2"],
    ids=["boolean", "negative", "fractional", "string"],
)
def test_fee_evidence_invalid_locator_page_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    invalid_page: object,
) -> None:
    bad_var_id = _make_var_id(f"invalid_page_{invalid_page!r}")
    source_bytes = b"invalid-locator-page-bytes"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    run_dir, _, facts = _build_run_folder(
        tmp_path,
        name=f"invalid_page_{invalid_page!r}",
        producer="stranske/Doc-Lineage",
        source_filename="lpa.pdf",
        source_bytes=source_bytes,
        fact_specs=[
            {
                "variable_id": bad_var_id,
                "value": 0.015,
                "as_of": "2024-06-30",
                "evidence": {
                    "schema_version": "evidence-object/v1",
                    "evidence_id": "ev:bad_page",
                    "fact_ref": bad_var_id,
                    "source_id": source_sha,
                    "method": "text",
                    "excerpt": "Management fee excerpt",
                    "locator": {"page": invalid_page, "order": 17},
                },
            }
        ],
    )
    assert facts[0]["variable_id"] == bad_var_id
    out_dir = tmp_path / "out"
    facts_path = run_dir / "facts.json"
    expected_fragment = "locator.page"

    with pytest.raises(FactFileError) as exc_info:
        load_fact_file(run_dir)
    error_text = str(exc_info.value)
    assert str(facts_path) in error_text
    assert bad_var_id in error_text
    assert expected_fragment in error_text
    assert f"locator.page={invalid_page!r}" in error_text

    rc = main([str(run_dir), "--output", str(out_dir)])
    captured = capsys.readouterr()
    assert rc == 2
    assert str(facts_path) in captured.err
    assert bad_var_id in captured.err
    assert expected_fragment in captured.err
    assert f"locator.page={invalid_page!r}" in captured.err
    assert not out_dir.exists()


def test_single_producer_reference_run_is_uncorroborated(tmp_path: Path) -> None:
    run_dir = UPSTREAM_DIR / "inv-man-intake"
    payload = json.loads((run_dir / "facts.json").read_text(encoding="utf-8"))
    (fact,) = payload["facts"]
    out_dir = tmp_path / "out"

    counts = import_runs([run_dir], out_dir)

    assert counts == {"groups": 1, "facts": 1, "discrepancies": 0}
    (record,) = _load_jsonl(out_dir / "mosaic-records.jsonl")
    assert record["status"] == "asserted"
    assert record["value"] == fact["value"]
    assert record["period"] == f"as_of:{fact['as_of']}"
    assert record["primary_evidence_id"] == fact["evidence"]["evidence_id"]

    store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
    (entry,) = store["entries"]
    assert entry["first"] == entry["last"] == fact["as_of"]
    assert entry["thesis"] == (
        "Single producer (uncorroborated). stranske/Inv-Man-Intake (2026-03-04): 1.25% a year."
    )
    (mention,) = entry["mentions"]
    assert mention["q"] == fact["as_of"]
    assert mention["entry_id"] == fact["ontology_key"]
    assert mention["value"] == fact["value"]
    assert mention["unit"] == fact["unit"]
    assert mention["producer"] == payload["producer"]
    assert mention["src"] == fact["evidence"]
    assert mention["src"]["excerpt"] == fact["evidence"]["excerpt"]
    assert mention["src"]["locator"] == fact["evidence"]["locator"]
    assert mention["text"] == "1.25% a year, stated by stranske/Inv-Man-Intake"

    source_id = fact["evidence"]["source_id"]
    assert store["periods"] == [
        {"id": fact["as_of"], "sort": 1, "label": fact["as_of"], "kind": "as_of"},
    ]
    (document,) = store["documents"]
    assert document == {
        "stable_id": source_id,
        "name": "summit_arc_investment_update.pdf",
    }
    doc_paths = json.loads((out_dir / "document-paths.json").read_text(encoding="utf-8"))
    assert doc_paths == {source_id: f"source/{source_id}.pdf"}
    copied_source = out_dir / doc_paths[source_id]
    assert hashlib.sha256(copied_source.read_bytes()).hexdigest() == source_id
    assert (
        copied_source.read_bytes()
        == (run_dir / "source" / "summit_arc_investment_update.pdf").read_bytes()
    )


def test_multiple_documents_from_one_producer_are_uncorroborated(tmp_path: Path) -> None:
    latest_run = UPSTREAM_DIR / "doc-lineage"
    older_run, _, _ = _build_run_folder(
        tmp_path,
        name="older_doc_lineage_run",
        producer="stranske/Doc-Lineage",
        source_filename="older_lpa.pdf",
        source_bytes=b"%PDF-1.4 older LPA bytes for summit arc\n",
        fact_specs=[{"value": 0.02, "as_of": "2023-06-30"}],
    )
    out_dir = tmp_path / "out"

    counts = import_runs([latest_run, older_run], out_dir)

    assert counts == {"groups": 1, "facts": 3, "discrepancies": 0}
    store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
    (entry,) = store["entries"]
    assert entry["thesis"] == (
        "Single producer (uncorroborated). "
        "stranske/Doc-Lineage (2024-06-30): 1.75% a year, then 1.25% a year."
    )


def test_two_producers_give_one_group_and_one_discrepancy(tmp_path: Path) -> None:
    assert TERMS == {
        "fees.management_fee_rate": {
            "unit": "ratio_per_year",
            "label": "Management fee rate",
            "sign": "non_negative",
            "entity_types": ["fund"],
        }
    }
    run_a, run_b, _, _, _ = _build_two_producer_runs(tmp_path)
    out_dir = tmp_path / "out"

    counts = import_runs([run_a, run_b], out_dir)

    assert counts == {"groups": 1, "facts": 3, "discrepancies": 1}

    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    fact_records = [rec for rec in records if rec["record_type"] == "fact"]
    discrepancy_records = [rec for rec in records if rec["record_type"] == "discrepancy"]

    assert len(fact_records) == 3
    assert all(rec["unit"] == "ratio_per_year" for rec in fact_records)
    assert all(rec["status"] == "asserted" for rec in fact_records)
    assert [rec["fact_id"] for rec in fact_records] == sorted(
        rec["fact_id"] for rec in fact_records
    )

    assert len(discrepancy_records) == 1
    discrepancy = discrepancy_records[0]
    assert discrepancy["discrepancy_kind"] == "numeric_delta"
    assert discrepancy["severity"] == "normal"
    assert discrepancy["status"] == "open"
    assert discrepancy["comparison_bases"] == ["cross_date"]
    assert len(discrepancy["fact_ids"]) == 3
    assert discrepancy["fact_ids"] == sorted(rec["fact_id"] for rec in fact_records)
    assert [stmt["producer"] for stmt in discrepancy["statements"]] == [
        "stranske/Doc-Lineage",
        "stranske/Inv-Man-Intake",
    ]
    assert [stmt["values"] for stmt in discrepancy["statements"]] == [
        [0.0175, 0.0125],
        [0.0125],
    ]
    facts_by_id = {rec["fact_id"]: rec for rec in fact_records}
    store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
    mentions = {
        mention["src"]["evidence_id"]: mention for mention in store["entries"][0]["mentions"]
    }
    for stmt in discrepancy["statements"]:
        for fact_id in stmt["fact_ids"]:
            fact = facts_by_id[fact_id]
            mention = mentions[fact["primary_evidence_id"]]
            assert fact["producer"] == mention["producer"] == stmt["producer"]
            assert mention["q"] == stmt["as_of"]
            assert fact["period"] == f"as_of:{stmt['as_of']}"
            assert fact["document_id"] == f"document:{mention['src']['source_id']}"

    schema = json.loads(MOSAIC_CORE_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    for record in records:
        errors = list(validator.iter_errors(record))
        assert errors == [], f"Schema validation failed for {record}: {errors}"


@pytest.mark.parametrize(
    "older_as_of", ["2025-01-31", "2024-06-30"], ids=["distinct-date", "other-producers-date"]
)
def test_older_statement_from_same_producer_is_superseded(tmp_path: Path, older_as_of: str) -> None:
    run_a, run_b, _, _, _ = _build_two_producer_runs(tmp_path)
    run_old, _, old_facts = _build_run_folder(
        tmp_path,
        name="run_inv_man_intake_old",
        producer="stranske/Inv-Man-Intake",
        source_filename="old_ddq.pdf",
        source_bytes=b"%PDF-1.4 older DDQ bytes for summit arc\n",
        fact_specs=[
            {
                "value": 0.02,
                "as_reported_value": 2.0,
                "as_reported_unit": "percent_per_year",
                "as_of": older_as_of,
                "page": 0,
                "excerpt": "Older management fee 2.0%",
            }
        ],
    )
    out_dir = tmp_path / "out"

    counts = import_runs([run_a, run_b, run_old], out_dir)
    assert counts == {"groups": 1, "facts": 4, "discrepancies": 1}

    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    fact_records = [rec for rec in records if rec["record_type"] == "fact"]
    discrepancy = [rec for rec in records if rec["record_type"] == "discrepancy"][0]
    assert discrepancy["comparison_bases"] == ["cross_date"]

    old_var_id = old_facts[0]["variable_id"]
    old_fact_record = next(rec for rec in fact_records if rec["source_variable_id"] == old_var_id)
    assert old_fact_record["status"] == "superseded"
    assert old_fact_record["fact_id"] not in discrepancy["fact_ids"]
    assert len(discrepancy["fact_ids"]) == 3

    render_store_text = (out_dir / "render-store.json").read_text(encoding="utf-8")
    render_store = json.loads(render_store_text)
    mentions = render_store["entries"][0]["mentions"]
    assert len(mentions) == 3
    assert all(mention["value"] != 0.02 for mention in mentions)
    assert [period["id"] for period in render_store["periods"]] == ["2024-06-30", "2026-03-04"]
    assert old_facts[0]["evidence"]["evidence_id"] not in render_store_text
    assert old_facts[0]["evidence"]["source_id"] not in render_store_text


def _fixture_fact(run_dir: Path, fact_index: int = 0) -> dict[str, Any]:
    payload = json.loads((run_dir / "facts.json").read_text(encoding="utf-8"))
    return copy.deepcopy(payload["facts"][fact_index])


def _write_run_from_fixture_source(
    tmp_path: Path,
    name: str,
    *,
    fixture_dir: Path,
    producer: str,
    facts: list[dict[str, Any]],
) -> Path:
    run_dir = tmp_path / name
    shutil.copytree(fixture_dir / "source", run_dir / "source")
    payload = {
        "schema_version": "fact-set/v1",
        "producer": producer,
        "dictionary_version": "1",
        "facts": facts,
    }
    (run_dir / "facts.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return run_dir


def _bpea_explicit_replacement_runs(
    tmp_path: Path,
    *,
    link_replacement: bool,
) -> tuple[Path, Path, Path, dict[str, Any], dict[str, Any], str, str]:
    """Two Doc-Lineage fee docs (1.7% then 1.55%) plus Inv-Man-Intake for comparison."""
    fee_17 = _fixture_fact(_INV_MAN_REAL)
    fee_155 = _fixture_fact(_DOC_LINEAGE_REAL)
    fee_17["entity_ref"] = BPEA_ENTITY
    fee_17["as_of"] = _EXPLICIT_REPLACE_AS_OF
    fee_155["entity_ref"] = BPEA_ENTITY
    fee_155["as_of"] = _EXPLICIT_REPLACE_AS_OF
    if link_replacement:
        fee_155["supersedes_variable_id"] = fee_17["variable_id"]
    else:
        fee_155.pop("supersedes_variable_id", None)

    run_17 = _write_run_from_fixture_source(
        tmp_path,
        "run_dl_fee_17",
        fixture_dir=_INV_MAN_REAL,
        producer="stranske/Doc-Lineage",
        facts=[fee_17],
    )
    run_155 = _write_run_from_fixture_source(
        tmp_path,
        "run_dl_fee_155",
        fixture_dir=_DOC_LINEAGE_REAL,
        producer="stranske/Doc-Lineage",
        facts=[fee_155],
    )
    run_im = tmp_path / "run_inv_man"
    shutil.copytree(_INV_MAN_REAL, run_im)
    return run_17, run_155, run_im, fee_17, fee_155, fee_17["document_id"], fee_155["document_id"]


def _apply_document_supersedes_link(fee_new: dict[str, Any], fee_old: dict[str, Any]) -> None:
    """Wire ``document_ref.supersedes`` to the older statement's document digest (no variable link)."""
    fee_new.pop("supersedes_variable_id", None)
    evidence = fee_new["evidence"]
    if not isinstance(evidence, dict):
        raise TypeError("fee_new evidence must be a dict")
    old_sha = str(fee_old["document_id"]).removeprefix("document:")
    locator = evidence.get("locator")
    page = locator.get("page", 0) if isinstance(locator, dict) else 0
    evidence["document_ref"] = {
        "sha256": evidence["source_id"],
        "doc_key": f"manager:demo/internal_diligence_report/{fee_new['as_of']}",
        "doc_type": "internal_diligence_report",
        "page": page,
        "text_basis": "native",
        "supersedes": old_sha,
        "supersession_evidence": {
            "mechanism": "owner_assertion",
            "detail": "Corrected staff memo supersedes prior NJ filing bytes.",
        },
    }


def _clear_document_supersedes_link(fee_new: dict[str, Any]) -> None:
    evidence = fee_new.get("evidence")
    if not isinstance(evidence, dict):
        return
    document_ref = evidence.get("document_ref")
    if not isinstance(document_ref, dict):
        return
    document_ref.pop("supersedes", None)
    document_ref.pop("supersession_evidence", None)
    if (len(document_ref) == 1 and "sha256" in document_ref) or not document_ref:
        evidence.pop("document_ref", None)


def _bpea_document_supersession_runs(
    tmp_path: Path,
    *,
    link_replacement: bool,
) -> tuple[Path, Path, Path, dict[str, Any], dict[str, Any], str, str]:
    """BPEA fee pair linked by ``document_ref.supersedes`` instead of ``supersedes_variable_id``."""
    fee_17 = _fixture_fact(_INV_MAN_REAL)
    fee_155 = _fixture_fact(_DOC_LINEAGE_REAL)
    fee_17["entity_ref"] = BPEA_ENTITY
    fee_17["as_of"] = _EXPLICIT_REPLACE_AS_OF
    fee_155["entity_ref"] = BPEA_ENTITY
    fee_155["as_of"] = _EXPLICIT_REPLACE_AS_OF
    fee_155.pop("supersedes_variable_id", None)
    if link_replacement:
        _apply_document_supersedes_link(fee_155, fee_17)
    else:
        _clear_document_supersedes_link(fee_155)

    run_17 = _write_run_from_fixture_source(
        tmp_path,
        "run_dl_fee_17",
        fixture_dir=_INV_MAN_REAL,
        producer="stranske/Doc-Lineage",
        facts=[fee_17],
    )
    run_155 = _write_run_from_fixture_source(
        tmp_path,
        "run_dl_fee_155",
        fixture_dir=_DOC_LINEAGE_REAL,
        producer="stranske/Doc-Lineage",
        facts=[fee_155],
    )
    run_im = tmp_path / "run_inv_man"
    shutil.copytree(_INV_MAN_REAL, run_im)
    return run_17, run_155, run_im, fee_17, fee_155, fee_17["document_id"], fee_155["document_id"]


@pytest.mark.parametrize("run_order", ["new_first", "old_first"], ids=["new-first", "old-first"])
def test_document_supersedes_beats_document_id_tiebreak(tmp_path: Path, run_order: str) -> None:
    run_17, run_155, run_im, fee_17, fee_155, doc_id_17, doc_id_155 = (
        _bpea_document_supersession_runs(tmp_path, link_replacement=True)
    )
    assert doc_id_17 > doc_id_155

    ordered_runs = (
        [run_155, run_17, run_im] if run_order == "new_first" else [run_17, run_155, run_im]
    )
    out_dir = tmp_path / f"out_{run_order}"
    counts = import_runs(ordered_runs, out_dir)
    assert counts == {"groups": 1, "facts": 3, "discrepancies": 1}

    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    fact_records = [rec for rec in records if rec["record_type"] == "fact"]
    discrepancy = [rec for rec in records if rec["record_type"] == "discrepancy"][0]

    old_dl_record = next(
        rec
        for rec in fact_records
        if rec["producer"] == "stranske/Doc-Lineage" and rec["document_id"] == doc_id_17
    )
    new_record = next(
        rec for rec in fact_records if rec["source_variable_id"] == fee_155["variable_id"]
    )
    im_record = next(rec for rec in fact_records if rec["producer"] == "stranske/Inv-Man-Intake")
    assert old_dl_record["status"] == "superseded"
    assert new_record["status"] == "asserted"
    assert im_record["status"] == "asserted"
    assert discrepancy["fact_ids"] == sorted([new_record["fact_id"], im_record["fact_id"]])

    run_unlinked, run_unlinked_155, run_unlinked_im, _, _, _, _ = _bpea_document_supersession_runs(
        tmp_path / f"control_{run_order}", link_replacement=False
    )
    unlinked_runs = (
        [run_unlinked_155, run_unlinked, run_unlinked_im]
        if run_order == "new_first"
        else [run_unlinked, run_unlinked_155, run_unlinked_im]
    )
    out_unlinked = tmp_path / f"out_unlinked_{run_order}"
    assert import_runs(unlinked_runs, out_unlinked) == {
        "groups": 1,
        "facts": 3,
        "discrepancies": 1,
    }
    unlinked_records = _load_jsonl(out_unlinked / "mosaic-records.jsonl")
    unlinked_facts = [rec for rec in unlinked_records if rec["record_type"] == "fact"]
    assert {rec["status"] for rec in unlinked_facts} == {"asserted"}
    (unlinked_discrepancy,) = [
        rec for rec in unlinked_records if rec["record_type"] == "discrepancy"
    ]
    assert unlinked_discrepancy["comparison_bases"] == ["same_date"]
    assert unlinked_discrepancy["fact_ids"] == sorted(rec["fact_id"] for rec in unlinked_facts)
    assert (run_17 / "source").exists()
    assert list((run_17 / "source").iterdir())


@pytest.mark.parametrize("run_order", ["new_first", "old_first"], ids=["new-first", "old-first"])
def test_explicit_replacement_beats_document_id_tiebreak(tmp_path: Path, run_order: str) -> None:
    run_17, run_155, run_im, fee_17, fee_155, doc_id_17, doc_id_155 = (
        _bpea_explicit_replacement_runs(tmp_path, link_replacement=True)
    )
    assert doc_id_17 > doc_id_155

    ordered_runs = (
        [run_155, run_17, run_im] if run_order == "new_first" else [run_17, run_155, run_im]
    )
    out_dir = tmp_path / f"out_{run_order}"
    counts = import_runs(ordered_runs, out_dir)
    assert counts == {"groups": 1, "facts": 3, "discrepancies": 1}

    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    fact_records = [rec for rec in records if rec["record_type"] == "fact"]
    discrepancy = [rec for rec in records if rec["record_type"] == "discrepancy"][0]

    old_dl_record = next(
        rec
        for rec in fact_records
        if rec["producer"] == "stranske/Doc-Lineage" and rec["document_id"] == doc_id_17
    )
    new_record = next(
        rec for rec in fact_records if rec["source_variable_id"] == fee_155["variable_id"]
    )
    im_record = next(rec for rec in fact_records if rec["producer"] == "stranske/Inv-Man-Intake")
    assert old_dl_record["status"] == "superseded"
    assert new_record["status"] == "asserted"
    assert im_record["status"] == "asserted"
    assert discrepancy["fact_ids"] == sorted([new_record["fact_id"], im_record["fact_id"]])

    dl_statement = next(
        stmt for stmt in discrepancy["statements"] if stmt["producer"] == "stranske/Doc-Lineage"
    )
    assert dl_statement["as_of"] == _EXPLICIT_REPLACE_AS_OF
    assert dl_statement["values"] == [fee_155["value"]]

    render_store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
    mentions = render_store["entries"][0]["mentions"]
    assert len(mentions) == 2
    assert {
        (mention["producer"], mention["value"], mention["src"]["evidence_id"])
        for mention in mentions
    } == {
        ("stranske/Doc-Lineage", fee_155["value"], new_record["primary_evidence_id"]),
        ("stranske/Inv-Man-Intake", fee_17["value"], im_record["primary_evidence_id"]),
    }

    run_unlinked, run_unlinked_155, run_unlinked_im, _, _, _, _ = _bpea_explicit_replacement_runs(
        tmp_path / f"control_{run_order}", link_replacement=False
    )
    unlinked_runs = (
        [run_unlinked_155, run_unlinked, run_unlinked_im]
        if run_order == "new_first"
        else [run_unlinked, run_unlinked_155, run_unlinked_im]
    )
    out_unlinked = tmp_path / "out_unlinked"
    assert import_runs(unlinked_runs, out_unlinked) == {"groups": 1, "facts": 3, "discrepancies": 1}
    unlinked_records = _load_jsonl(out_unlinked / "mosaic-records.jsonl")
    unlinked_facts = [rec for rec in unlinked_records if rec["record_type"] == "fact"]
    assert {rec["status"] for rec in unlinked_facts} == {"asserted"}
    (unlinked_discrepancy,) = [
        rec for rec in unlinked_records if rec["record_type"] == "discrepancy"
    ]
    assert unlinked_discrepancy["comparison_bases"] == ["same_date"]
    assert unlinked_discrepancy["fact_ids"] == sorted(rec["fact_id"] for rec in unlinked_facts)

    unlinked_store = json.loads((out_unlinked / "render-store.json").read_text(encoding="utf-8"))
    unlinked_mentions = unlinked_store["entries"][0]["mentions"]
    assert len(unlinked_mentions) == 3
    assert {(mention["producer"], mention["value"]) for mention in unlinked_mentions} == {
        ("stranske/Doc-Lineage", fee_17["value"]),
        ("stranske/Doc-Lineage", fee_155["value"]),
        ("stranske/Inv-Man-Intake", fee_17["value"]),
    }


@pytest.mark.parametrize("internal_link", [False, True], ids=["external-only", "with-internal"])
def test_candidates_after_explicit_replacement_drops_superseded_statement(
    internal_link: bool,
) -> None:
    old_var = _make_var_id("replacement-target")
    replacement_var = _make_var_id("replacement")
    high_doc = "document:zzz-high-id"
    low_doc = "document:aaa-low-id"
    superseded_statement = {
        "document_id": high_doc,
        "facts": [{"variable_id": old_var}],
    }
    replacement_facts = [{"variable_id": replacement_var, "supersedes_variable_id": old_var}]
    if internal_link:
        replacement_facts.append(
            {"variable_id": _make_var_id("next-step"), "supersedes_variable_id": replacement_var}
        )
    replacement_statement = {
        "document_id": low_doc,
        "facts": replacement_facts,
    }
    untargeted_statement = {
        "document_id": "document:mmm-untargeted-id",
        "facts": [{"variable_id": _make_var_id("untargeted")}],
    }
    remaining = _candidates_after_explicit_replacement(
        [superseded_statement, replacement_statement, untargeted_statement]
    )
    assert remaining == [replacement_statement, untargeted_statement]


def test_candidates_after_explicit_replacement_honors_document_ref_supersedes() -> None:
    old_sha = "a" * 64
    new_sha = "b" * 64
    superseded_statement = {
        "document_id": f"document:{old_sha}",
        "facts": [{"variable_id": _make_var_id("old")}],
    }
    replacement_statement = {
        "document_id": f"document:{new_sha}",
        "facts": [
            {
                "variable_id": _make_var_id("new"),
                "evidence": {
                    "source_id": new_sha,
                    "document_ref": {
                        "sha256": new_sha,
                        "supersedes": old_sha,
                        "supersession_evidence": {
                            "mechanism": "owner_assertion",
                            "detail": "later bytes",
                        },
                    },
                },
            }
        ],
    }
    remaining = _candidates_after_explicit_replacement(
        [superseded_statement, replacement_statement]
    )
    assert remaining == [replacement_statement]


def test_ambiguous_supersedes_link_uses_document_id_tiebreak(tmp_path: Path) -> None:
    """A link naming a variable_id held by two statements is ignored; document_id decides."""
    shared_var = _make_var_id("ambiguous-shared")
    runs: list[Path] = []
    doc_ids: list[str] = []
    for name, value, spec_extra in (
        ("ambiguous_a", 0.017, {"variable_id": shared_var}),
        ("ambiguous_b", 0.016, {"variable_id": shared_var}),
        ("ambiguous_linker", 0.0155, {"supersedes_variable_id": shared_var}),
    ):
        run_dir, sha, _ = _build_run_folder(
            tmp_path,
            name=name,
            producer="stranske/Doc-Lineage",
            source_filename=f"{name}.pdf",
            source_bytes=name.encode(),
            fact_specs=[{"value": value, "as_of": "2025-01-23", **spec_extra}],
        )
        runs.append(run_dir)
        doc_ids.append(f"document:{sha}")

    combined = [fact for run_dir in runs for fact in load_fact_file(run_dir)]
    candidates = [
        {"document_id": doc_id, "facts": [fact]}
        for doc_id, fact in zip(doc_ids, combined, strict=True)
    ]
    assert _candidates_after_explicit_replacement(candidates) == candidates

    grouped = latest_statements(combined)
    winner = grouped[(FUND_REF, "fees.management_fee_rate")]["stranske/Doc-Lineage"]
    assert winner["document_id"] == max(doc_ids)


def test_latest_statements_explicit_replacement_beats_document_id_tiebreak(
    tmp_path: Path,
) -> None:
    """``latest_statements`` honors ``supersedes_variable_id`` before document_id tie-breaks."""
    old_var = _make_var_id("explicit-replace-old")
    run_high, sha_high, _ = _build_run_folder(
        tmp_path,
        name="doc_high",
        producer="stranske/Doc-Lineage",
        source_filename="high.pdf",
        source_bytes=b"high-sort-doc-id",
        fact_specs=[{"value": 0.017, "as_of": "2025-01-23", "variable_id": old_var}],
    )
    run_low, sha_low, _ = _build_run_folder(
        tmp_path,
        name="doc_low",
        producer="stranske/Doc-Lineage",
        source_filename="low.pdf",
        source_bytes=b"low-sort-doc-id",
        fact_specs=[
            {
                "value": 0.0155,
                "as_of": "2025-01-23",
                "supersedes_variable_id": old_var,
            }
        ],
    )
    doc_high = f"document:{sha_high}"
    doc_low = f"document:{sha_low}"
    assert doc_high > doc_low

    combined = load_fact_file(run_high) + load_fact_file(run_low)
    grouped = latest_statements(combined)
    winner = grouped[(FUND_REF, "fees.management_fee_rate")]["stranske/Doc-Lineage"]
    assert winner["document_id"] == doc_low
    assert winner["values"] == [0.0155]


def test_latest_statements_without_replacement_filter_keeps_both_statements(
    tmp_path: Path,
) -> None:
    """Without replacement exclusion, the replaced statement remains visible as a conflict."""
    old_var = _make_var_id("explicit-replace-old-no-filter")
    run_high, sha_high, _ = _build_run_folder(
        tmp_path,
        name="doc_high_no_filter",
        producer="stranske/Doc-Lineage",
        source_filename="high.pdf",
        source_bytes=b"high-sort-doc-id",
        fact_specs=[{"value": 0.017, "as_of": "2025-01-23", "variable_id": old_var}],
    )
    run_low, sha_low, _ = _build_run_folder(
        tmp_path,
        name="doc_low_no_filter",
        producer="stranske/Doc-Lineage",
        source_filename="low.pdf",
        source_bytes=b"low-sort-doc-id",
        fact_specs=[
            {
                "value": 0.0155,
                "as_of": "2025-01-23",
                "supersedes_variable_id": old_var,
            }
        ],
    )
    doc_high = f"document:{sha_high}"
    doc_low = f"document:{sha_low}"
    assert doc_high > doc_low

    combined = load_fact_file(run_high) + load_fact_file(run_low)
    with patch(
        "manager_mosaic.importer._candidates_after_explicit_replacement",
        side_effect=lambda candidates: list(candidates),
    ):
        grouped = latest_statements(combined)
    winner = grouped[(FUND_REF, "fees.management_fee_rate")]["stranske/Doc-Lineage"]
    assert winner["document_id"] == doc_high
    assert [stmt["document_id"] for stmt in winner["same_date_conflicts"]] == [doc_low]


def test_bpea_fixtures_latest_statements_honors_explicit_link(tmp_path: Path) -> None:
    """Real-document BPEA pair: linked 1.55% beats higher document_id 1.7% at the same as_of."""
    run_17, run_155, _, _, fee_155, doc_id_17, doc_id_155 = _bpea_explicit_replacement_runs(
        tmp_path, link_replacement=True
    )
    assert doc_id_17 > doc_id_155

    grouped = latest_statements(load_fact_file(run_17) + load_fact_file(run_155))
    winner = grouped[(BPEA_ENTITY, "fees.management_fee_rate")]["stranske/Doc-Lineage"]
    assert winner["document_id"] == doc_id_155
    assert winner["values"] == [fee_155["value"]]


def test_superseded_source_inferred_fact_keeps_basis_in_jsonl(tmp_path: Path) -> None:
    run_17, run_155, run_im, fee_17, _, doc_id_17, _ = _bpea_explicit_replacement_runs(
        tmp_path, link_replacement=True
    )
    facts_path = run_17 / "facts.json"
    payload = json.loads(facts_path.read_text(encoding="utf-8"))
    payload["facts"][0]["status"] = "inferred"
    facts_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    counts = import_runs([run_155, run_17, run_im], out_dir)
    assert counts == {"groups": 1, "facts": 3, "discrepancies": 1}

    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    fact_records = [rec for rec in records if rec["record_type"] == "fact"]
    superseded_inferred = next(
        rec
        for rec in fact_records
        if rec["status"] == "superseded" and rec["document_id"] == doc_id_17
    )
    assert superseded_inferred["status"] == "superseded"
    assert superseded_inferred["basis"] == "inferred"
    assert superseded_inferred["source_variable_id"] == fee_17["variable_id"]
    assert all(
        rec.get("basis") != "inferred" for rec in fact_records if rec["status"] == "asserted"
    )


def _same_date_specs(values: list[float], tag: str) -> list[dict[str, Any]]:
    if len(values) == 1:
        return [{"value": values[0], "as_of": "2025-09-30", "excerpt": f"{tag} fee"}]
    return [
        {"value": value, "as_of": "2025-09-30", "step": step, "excerpt": f"{tag} fee {step}"}
        for step, value in enumerate(values)
    ]


@pytest.mark.parametrize(
    ("values_a", "values_b"),
    [([0.0175], [0.015]), ([0.02, 0.015], [0.02, 0.0125])],
    ids=["unstepped", "stepped"],
)
def test_same_producer_same_date_disagreement_surfaces_conflict(
    tmp_path: Path, values_a: list[float], values_b: list[float]
) -> None:
    producer = "vendor/Deck"
    run_a, sha_a, _ = _build_run_folder(
        tmp_path,
        name="run_a",
        producer=producer,
        source_filename="a.pdf",
        source_bytes=b"%PDF-1.4 deck version a",
        fact_specs=_same_date_specs(values_a, "a"),
    )
    run_b, sha_b, _ = _build_run_folder(
        tmp_path,
        name="run_b",
        producer=producer,
        source_filename="b.pdf",
        source_bytes=b"%PDF-1.4 deck version b",
        fact_specs=_same_date_specs(values_b, "b"),
    )
    values_by_doc = {f"document:{sha_a}": values_a, f"document:{sha_b}": values_b}
    schema = json.loads(MOSAIC_CORE_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())

    outputs = []
    for order, run_dirs in (("ab", [run_a, run_b]), ("ba", [run_b, run_a])):
        out_dir = tmp_path / f"out_{order}"
        counts = import_runs(run_dirs, out_dir)
        n_facts = len(values_a) + len(values_b)
        assert counts == {"groups": 1, "facts": n_facts, "discrepancies": 1}

        records = _load_jsonl(out_dir / "mosaic-records.jsonl")
        facts = [rec for rec in records if rec["record_type"] == "fact"]
        # Neither document's facts are dropped as superseded by hash order.
        assert {rec["status"] for rec in facts} == {"asserted"}
        assert {rec["document_id"] for rec in facts} == set(values_by_doc)

        (discrepancy,) = [rec for rec in records if rec["record_type"] == "discrepancy"]
        assert discrepancy["discrepancy_kind"] == "numeric_delta"
        assert discrepancy["status"] == "open"
        assert discrepancy["comparison_bases"] == ["same_date"]
        assert discrepancy["fact_ids"] == sorted(rec["fact_id"] for rec in facts)
        fact_by_id = {rec["fact_id"]: rec for rec in facts}
        stated = {}
        for statement in discrepancy["statements"]:
            assert (statement["producer"], statement["as_of"]) == (producer, "2025-09-30")
            (document_id,) = {fact_by_id[fid]["document_id"] for fid in statement["fact_ids"]}
            stated[document_id] = statement["values"]
        assert stated == values_by_doc
        for record in records:
            assert list(validator.iter_errors(record)) == []

        store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
        (entry,) = store["entries"]
        mentions_by_source: dict[str, list[float]] = {}
        for mention in entry["mentions"]:
            assert mention["producer"] == producer
            source = f"document:{mention['src']['source_id']}"
            mentions_by_source.setdefault(source, []).append(mention["value"])
        assert mentions_by_source == values_by_doc
        assert {doc["stable_id"] for doc in store["documents"]} == {sha_a, sha_b}
        assert "Single producer" not in entry["thesis"]
        assert entry["thesis"].startswith("Sources differ in same-date comparisons.")
        assert "conflicting same-date statement" in entry["thesis"]
        for value in [*values_a, *values_b]:
            assert f"{value} ratio_per_year" in entry["thesis"]

        outputs.append(
            [
                (out_dir / name).read_bytes()
                for name in ("mosaic-records.jsonl", "render-store.json")
            ]
        )

    assert outputs[0] == outputs[1]


def test_same_producer_same_date_agreement_keeps_one_statement(tmp_path: Path) -> None:
    run_dirs = [
        _build_run_folder(
            tmp_path,
            name=name,
            producer="vendor/Deck",
            source_filename=f"{name}.pdf",
            source_bytes=f"%PDF-1.4 {name}".encode(),
            fact_specs=[{"value": 0.015, "as_of": "2025-09-30"}],
        )[0]
        for name in ("copy_a", "copy_b")
    ]
    out_dir = tmp_path / "out"

    counts = import_runs(run_dirs, out_dir)

    assert counts == {"groups": 1, "facts": 2, "discrepancies": 0}
    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    assert sorted(rec["status"] for rec in records) == ["asserted", "superseded"]
    store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
    assert store["entries"][0]["thesis"] == (
        "Single producer (uncorroborated). vendor/Deck (2025-09-30): 0.015 ratio_per_year."
    )


@pytest.mark.parametrize(
    "shared_document", [False, True], ids=["separate-documents", "shared-document"]
)
def test_equal_latest_statements_give_no_discrepancy(tmp_path: Path, shared_document: bool) -> None:
    source_a = b"%PDF-1.4 equal fee doc A\n"
    run_a, _, _ = _build_run_folder(
        tmp_path,
        name="run_a",
        producer="stranske/Doc-Lineage",
        source_filename="a.pdf",
        source_bytes=source_a,
        fact_specs=[
            {
                "value": 0.0125,
                "as_reported_value": 1.25,
                "as_reported_unit": "percent_per_year",
                "as_of": "2024-06-30",
            }
        ],
    )
    run_b, _, _ = _build_run_folder(
        tmp_path,
        name="run_b",
        producer="stranske/Inv-Man-Intake",
        source_filename="b.pdf",
        source_bytes=source_a if shared_document else b"%PDF-1.4 equal fee doc B\n",
        fact_specs=[
            {
                "value": 0.0125,
                "as_reported_value": 1.25,
                "as_reported_unit": "percent_per_year",
                "as_of": "2026-03-04",
            }
        ],
    )
    out_dir = tmp_path / "out"

    counts = import_runs([run_a, run_b], out_dir)
    assert counts == {"groups": 1, "facts": 2, "discrepancies": 0}

    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    assert [rec for rec in records if rec["record_type"] == "discrepancy"] == []

    render_store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
    assert len(render_store["documents"]) == (1 if shared_document else 2)
    (entry,) = render_store["entries"]
    assert entry["thesis"] == (
        "Sources agree. "
        "stranske/Doc-Lineage (2024-06-30): 1.25% a year. "
        "stranske/Inv-Man-Intake (2026-03-04): 1.25% a year."
    )


@pytest.mark.parametrize(
    ("case_name", "expect_var_id"),
    [
        ("root_is_array", False),
        ("schema_version_v2", False),
        ("unit_percent_per_year", True),
        ("value_string", True),
        ("unknown_ontology_key", True),
        ("fact_ref_mismatch", True),
        ("missing_source_file", True),
        ("two_entity_refs", True),
    ],
)
def test_refusals_name_the_fact(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    case_name: str,
    expect_var_id: bool,
) -> None:
    bad_var_id = _make_var_id(f"bad:{case_name}")
    run_dirs: list[Path]

    if case_name == "root_is_array":
        run_dir = tmp_path / case_name
        (run_dir / "source").mkdir(parents=True)
        (run_dir / "facts.json").write_text("[]\n", encoding="utf-8")
        run_dirs = [run_dir]
    elif case_name == "schema_version_v2":
        run_dir, _, _ = _build_run_folder(
            tmp_path,
            name=case_name,
            producer="stranske/Doc-Lineage",
            source_filename="doc.pdf",
            source_bytes=b"bytes-v2",
            fact_specs=[{"variable_id": bad_var_id, "value": 0.0125, "as_of": "2024-06-30"}],
            schema_version="fact-set/v2",
        )
        run_dirs = [run_dir]
    elif case_name == "unit_percent_per_year":
        run_dir, _, _ = _build_run_folder(
            tmp_path,
            name=case_name,
            producer="stranske/Doc-Lineage",
            source_filename="doc.pdf",
            source_bytes=b"bytes-unit",
            fact_specs=[
                {
                    "variable_id": bad_var_id,
                    "value": 1.25,
                    "unit": "percent_per_year",
                    "as_of": "2024-06-30",
                }
            ],
        )
        run_dirs = [run_dir]
    elif case_name == "value_string":
        run_dir, _, _ = _build_run_folder(
            tmp_path,
            name=case_name,
            producer="stranske/Doc-Lineage",
            source_filename="doc.pdf",
            source_bytes=b"bytes-str",
            fact_specs=[{"variable_id": bad_var_id, "value": "1.25%", "as_of": "2024-06-30"}],
        )
        run_dirs = [run_dir]
    elif case_name == "unknown_ontology_key":
        run_dir, _, _ = _build_run_folder(
            tmp_path,
            name=case_name,
            producer="stranske/Doc-Lineage",
            source_filename="doc.pdf",
            source_bytes=b"bytes-key",
            fact_specs=[
                {
                    "variable_id": bad_var_id,
                    "ontology_key": "terms.management_fee",
                    "value": 0.0125,
                    "as_of": "2024-06-30",
                }
            ],
        )
        run_dirs = [run_dir]
    elif case_name == "fact_ref_mismatch":
        run_dir, _, _ = _build_run_folder(
            tmp_path,
            name=case_name,
            producer="stranske/Doc-Lineage",
            source_filename="doc.pdf",
            source_bytes=b"bytes-factref",
            fact_specs=[
                {
                    "variable_id": bad_var_id,
                    "evidence_fact_ref": _make_var_id("different"),
                    "value": 0.0125,
                    "as_of": "2024-06-30",
                }
            ],
        )
        run_dirs = [run_dir]
    elif case_name == "missing_source_file":
        missing_sha = hashlib.sha256(b"absent-source").hexdigest()
        run_dir, _, _ = _build_run_folder(
            tmp_path,
            name=case_name,
            producer="stranske/Doc-Lineage",
            source_filename="doc.pdf",
            source_bytes=b"present-source-different-bytes",
            fact_specs=[
                {
                    "variable_id": bad_var_id,
                    "evidence_source_id": missing_sha,
                    "document_id": f"document:{missing_sha}",
                    "value": 0.0125,
                    "as_of": "2024-06-30",
                }
            ],
        )
        run_dirs = [run_dir]
    elif case_name == "two_entity_refs":
        run_1, _, _ = _build_run_folder(
            tmp_path,
            name=f"{case_name}_1",
            producer="stranske/Doc-Lineage",
            source_filename="doc1.pdf",
            source_bytes=b"entity-1",
            fact_specs=[
                {
                    "entity_ref": FUND_REF,
                    "value": 0.0125,
                    "as_of": "2024-06-30",
                }
            ],
        )
        run_2, _, _ = _build_run_folder(
            tmp_path,
            name=f"{case_name}_2",
            producer="stranske/Inv-Man-Intake",
            source_filename="doc2.pdf",
            source_bytes=b"entity-2",
            fact_specs=[
                {
                    "variable_id": bad_var_id,
                    "entity_ref": "fund:other_fund",
                    "value": 0.02,
                    "as_of": "2025-06-30",
                }
            ],
        )
        run_dirs = [run_1, run_2]
    else:
        raise AssertionError(f"Unhandled case {case_name}")

    out_dir = tmp_path / f"out_{case_name}"
    with pytest.raises(FactFileError) as exc_info:
        import_runs(run_dirs, out_dir)

    error_text = str(exc_info.value)
    assert "facts.json" in error_text
    if case_name == "two_entity_refs":
        assert "multiple entity_ref values across run folders" in error_text
    if expect_var_id:
        assert bad_var_id in error_text
    assert not out_dir.exists()

    rc = main([*(str(path) for path in run_dirs), "--output", str(out_dir)])
    captured = capsys.readouterr()
    assert rc == 2
    assert "facts.json" in captured.err
    if expect_var_id:
        assert bad_var_id in captured.err


def test_non_string_step_label_is_refused_before_writing_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_dir, _, facts = _build_run_folder(
        tmp_path,
        name="invalid_step_label",
        producer="stranske/Doc-Lineage",
        source_filename="agreement.pdf",
        source_bytes=b"agreement bytes",
        fact_specs=[{"value": 0.0125, "as_of": "2024-06-30", "step": 0, "step_label": "1e400"}],
    )
    facts_path = run_dir / "facts.json"
    raw_facts = facts_path.read_text(encoding="utf-8")
    facts_path.write_text(
        raw_facts.replace('"step_label": "1e400"', '"step_label": 1e400'), encoding="utf-8"
    )
    out_dir = tmp_path / "out"

    assert main([str(run_dir), "--output", str(out_dir)]) == 2
    error = capsys.readouterr().err
    assert str(facts_path) in error
    assert facts[0]["variable_id"] in error
    assert "step_label must be a string" in error
    assert not out_dir.exists()


def test_noncanonical_entity_ref_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_dir, _, facts = _build_run_folder(
        tmp_path,
        name="noncanonical_entity_ref",
        producer="stranske/Doc-Lineage",
        source_filename="doc.pdf",
        source_bytes=b"management fee source",
        fact_specs=[{"entity_ref": "Summit Arc", "value": 0.0125, "as_of": "2024-06-30"}],
    )
    facts_path = run_dir / "facts.json"
    output_dir = tmp_path / "out"

    with pytest.raises(FactFileError, match="entity_ref") as error:
        load_fact_file(run_dir)
    assert str(facts_path) in str(error.value)
    assert facts[0]["variable_id"] in str(error.value)

    assert main([str(run_dir), "--output", str(output_dir)]) == 2
    assert capsys.readouterr().err.strip() == str(error.value)
    assert not output_dir.exists()


def test_shared_variable_id_across_contiguous_statement_steps_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Steps 0 and 1 must not reuse the same ``variable_id`` within one statement."""
    shared_var = _make_var_id("shared-tier-variable-id")
    source_bytes = b"%PDF-1.4 two-tier management fee schedule\n"
    run_dir, _, facts = _build_run_folder(
        tmp_path,
        name="shared_variable_id_steps",
        producer="stranske/Doc-Lineage",
        source_filename="lpa.pdf",
        source_bytes=source_bytes,
        fact_specs=[
            {
                "variable_id": shared_var,
                "evidence_fact_ref": shared_var,
                "evidence_id": "ev:shared-tier:step0",
                "value": 0.0155,
                "as_reported_value": 1.55,
                "as_reported_unit": "percent_per_year",
                "as_of": "2024-06-30",
                "step": 0,
                "step_label": "Investment Period",
                "page": 0,
            },
            {
                "variable_id": shared_var,
                "evidence_fact_ref": shared_var,
                "evidence_id": "ev:shared-tier:step1",
                "value": 0.0135,
                "as_reported_value": 1.35,
                "as_reported_unit": "percent_per_year",
                "as_of": "2024-06-30",
                "step": 1,
                "step_label": "Post-Investment Period",
                "page": 1,
            },
        ],
    )
    assert facts[0]["evidence"]["evidence_id"] != facts[1]["evidence"]["evidence_id"]
    output_dir = tmp_path / "out"
    facts_path = run_dir / "facts.json"

    with pytest.raises(FactFileError, match="duplicate variable_id") as error:
        load_fact_file(run_dir)
    error_text = str(error.value)
    assert shared_var in error_text
    assert "in fact-set/v1 file (statement steps 0 and 1)" in error_text
    assert str(facts_path) in error_text

    with pytest.raises(FactFileError, match="duplicate variable_id"):
        import_runs([run_dir], output_dir)
    assert not output_dir.exists()

    assert main([str(run_dir), "--output", str(output_dir)]) == 2
    assert capsys.readouterr().err.strip() == str(error.value)
    assert not output_dir.exists()


def test_shared_variable_id_across_runs_statement_steps_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One statement split across run folders must still reject a reused ``variable_id``."""
    shared_var = _make_var_id("cross-run-shared-tier-id")
    source_bytes = b"%PDF-1.4 split-run two-tier schedule\n"
    run_a, _, _ = _build_run_folder(
        tmp_path,
        name="cross_run_step0",
        producer="stranske/Doc-Lineage",
        source_filename="lpa.pdf",
        source_bytes=source_bytes,
        fact_specs=[
            {
                "variable_id": shared_var,
                "evidence_fact_ref": shared_var,
                "evidence_id": "ev:cross-run:step0",
                "value": 0.0155,
                "as_of": "2024-06-30",
                "step": 0,
            },
        ],
    )
    run_b, _, facts_b = _build_run_folder(
        tmp_path,
        name="cross_run_step1",
        producer="stranske/Doc-Lineage",
        source_filename="lpa.pdf",
        source_bytes=source_bytes,
        fact_specs=[
            {
                "variable_id": shared_var,
                "evidence_fact_ref": shared_var,
                "evidence_id": "ev:cross-run:step1",
                "value": 0.0135,
                "as_of": "2024-06-30",
                "step": 1,
            },
        ],
    )
    output_dir = tmp_path / "out"

    with pytest.raises(FactFileError, match="duplicate variable_id") as error:
        import_runs([run_a, run_b], output_dir)
    assert not output_dir.exists()
    error_text = str(error.value)
    assert shared_var in error_text
    assert "steps 0 and 1" in error_text
    assert "across fact-set/v1 files" in error_text
    assert str(run_a / "facts.json") in error_text
    assert str(run_b / "facts.json") in error_text
    assert facts_b[0]["variable_id"] == shared_var

    assert main([str(run_a), str(run_b), "--output", str(output_dir)]) == 2
    assert capsys.readouterr().err.strip() == str(error.value)
    assert not output_dir.exists()


@pytest.mark.parametrize("reuse_variable_id", [False, True], ids=["distinct-ids", "shared-id"])
def test_duplicate_step_across_runs_names_the_offending_fact_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], reuse_variable_id: bool
) -> None:
    first_variable_id = _make_var_id("first-run-step-0")
    second_variable_id = (
        first_variable_id if reuse_variable_id else _make_var_id("duplicate-run-step-0")
    )
    run_a, _, _ = _build_run_folder(
        tmp_path,
        name="first_run",
        producer="stranske/Doc-Lineage",
        source_filename="doc.pdf",
        source_bytes=b"shared management fee source",
        fact_specs=[
            {"value": 0.0175, "as_of": "2024-06-30", "step": 0, "variable_id": first_variable_id}
        ],
    )
    run_b, _, facts_b = _build_run_folder(
        tmp_path,
        name="duplicate_step_run",
        producer="stranske/Doc-Lineage",
        source_filename="doc.pdf",
        source_bytes=b"shared management fee source",
        fact_specs=[
            {"value": 0.0125, "as_of": "2024-06-30", "step": 0, "variable_id": second_variable_id}
        ],
    )
    output_dir = tmp_path / "out"

    with pytest.raises(FactFileError, match="statement steps must be contiguous") as error:
        import_runs([run_a, run_b], output_dir)
    assert str(run_b / "facts.json") in str(error.value)
    assert facts_b[0]["variable_id"] in str(error.value)

    assert main([str(run_a), str(run_b), "--output", str(output_dir)]) == 2
    assert capsys.readouterr().err.strip() == str(error.value)
    assert not output_dir.exists()


def test_import_rejects_nonzero_step_without_earlier_steps(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_dir, _, facts = _build_run_folder(
        tmp_path,
        name="missing_first_step",
        producer="stranske/Doc-Lineage",
        source_filename="lpa.pdf",
        source_bytes=b"management fee schedule",
        fact_specs=[{"value": 0.0135, "as_of": "2024-06-30", "step": 1}],
    )
    output_dir = tmp_path / "out"
    message = r"statement steps must be contiguous 0\.\.0, got \[1\]"

    with pytest.raises(FactFileError, match=message) as error:
        import_runs([run_dir], output_dir)
    assert str(run_dir / "facts.json") in str(error.value)
    assert facts[0]["variable_id"] in str(error.value)

    with pytest.raises(FactFileError, match=message):
        load_fact_file(run_dir)

    assert main([str(run_dir), "--output", str(output_dir)]) == 2
    assert capsys.readouterr().err.strip() == str(error.value)
    assert not output_dir.exists()


def test_render_store_layout(tmp_path: Path) -> None:
    run_a, run_b, sha_a, sha_b, input_facts = _build_two_producer_runs(tmp_path)
    out_dir = tmp_path / "out"

    import_runs([run_a, run_b], out_dir)

    render_store_raw = (out_dir / "render-store.json").read_text(encoding="utf-8")
    render_store = json.loads(render_store_raw)

    assert render_store["schema_version"] == "render-store/v1"
    assert set(render_store.keys()) == {
        "schema_version",
        "fund",
        "periods",
        "entries",
        "themes",
        "documents",
        "gaps",
    }
    assert render_store["fund"] == {"name": FUND_REF, "entity_ref": FUND_REF}
    assert render_store["periods"] == [
        {"id": "2024-06-30", "sort": 1, "label": "2024-06-30", "kind": "as_of"},
        {"id": "2026-03-04", "sort": 2, "label": "2026-03-04", "kind": "as_of"},
    ]
    assert render_store["themes"] == []
    assert render_store["gaps"] == []

    assert len(render_store["entries"]) == 1
    entry = render_store["entries"][0]
    assert entry["id"] == "fees.management_fee_rate"
    assert entry["name"] == "Management fee rate"
    assert entry["first"] == "2024-06-30"
    assert entry["last"] == "2026-03-04"
    assert entry["thesis"] == (
        "Sources differ in cross-date comparisons. "
        "stranske/Doc-Lineage (2024-06-30): 1.75% a year, then 1.25% a year. "
        "stranske/Inv-Man-Intake (2026-03-04): 1.25% a year."
    )

    mentions = entry["mentions"]
    assert len(mentions) == 3
    assert [mention["src"] for mention in mentions] == [fact["evidence"] for fact in input_facts]
    assert mentions[0]["text"] == (
        "1.75% a year (Commitment Period), stated by stranske/Doc-Lineage"
    )
    assert mentions[0]["step"] == 0
    assert mentions[1]["step"] == 1
    assert "step" not in mentions[2]
    assert mentions[2]["text"] == "1.25% a year, stated by stranske/Inv-Man-Intake"

    expected_docs = sorted(
        [
            {"stable_id": sha_a, "name": "lpa.pdf"},
            {"stable_id": sha_b, "name": "ddq.pdf"},
        ],
        key=lambda item: item["stable_id"],
    )
    assert render_store["documents"] == expected_docs

    doc_paths_raw = (out_dir / "document-paths.json").read_text(encoding="utf-8")
    doc_paths = json.loads(doc_paths_raw)
    assert doc_paths == {
        sha_a: f"source/{sha_a}.pdf",
        sha_b: f"source/{sha_b}.pdf",
    }
    for source_id, rel_path in doc_paths.items():
        copied_file = out_dir / rel_path
        assert copied_file.is_file()
        assert hashlib.sha256(copied_file.read_bytes()).hexdigest() == source_id

    for output_name in ("mosaic-records.jsonl", "render-store.json", "document-paths.json"):
        raw = (out_dir / output_name).read_text(encoding="utf-8")
        assert raw.endswith("\n")
        assert str(tmp_path) not in raw


def test_output_is_byte_identical_on_rerun(tmp_path: Path) -> None:
    run_a, run_b, _, _, _ = _build_two_producer_runs(tmp_path)
    out_1 = tmp_path / "out_1"
    out_2 = tmp_path / "out_2"

    import_runs([run_a, run_b], out_1)
    import_runs([run_a, run_b], out_2)

    for filename in ("mosaic-records.jsonl", "render-store.json", "document-paths.json"):
        assert (out_1 / filename).read_bytes() == (out_2 / filename).read_bytes()


def test_additional_refusals_and_edge_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Missing facts.json
    empty_run = tmp_path / "missing_facts"
    empty_run.mkdir()
    with pytest.raises(FactFileError, match="facts.json"):
        load_fact_file(empty_run)

    # Invalid JSON
    bad_json_run = tmp_path / "bad_json"
    bad_json_run.mkdir()
    (bad_json_run / "facts.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(FactFileError, match="facts.json"):
        load_fact_file(bad_json_run)

    # Empty producer
    empty_producer, _, _ = _build_run_folder(
        tmp_path,
        name="empty_producer",
        producer="   ",
        source_filename="a.pdf",
        source_bytes=b"x",
        fact_specs=[{"value": 0.0125, "as_of": "2024-06-30"}],
    )
    with pytest.raises(FactFileError, match="producer"):
        load_fact_file(empty_producer)

    # Boolean value rejected
    bool_run, _, _ = _build_run_folder(
        tmp_path,
        name="bool_val",
        producer="stranske/Doc-Lineage",
        source_filename="a.pdf",
        source_bytes=b"bool-bytes",
        fact_specs=[{"value": True, "as_of": "2024-06-30"}],
    )
    with pytest.raises(FactFileError, match="value"):
        load_fact_file(bool_run)

    # Bad as_of calendar date
    bad_date_run, _, _ = _build_run_folder(
        tmp_path,
        name="bad_date",
        producer="stranske/Doc-Lineage",
        source_filename="a.pdf",
        source_bytes=b"date-bytes",
        fact_specs=[{"value": 0.0125, "as_of": "2024-02-30"}],
    )
    with pytest.raises(FactFileError, match="as_of"):
        load_fact_file(bad_date_run)

    # Invalid evidence object (missing excerpt)
    bad_ev_var = _make_var_id("bad_ev")
    bad_ev_bytes = b"ev-bytes"
    bad_ev_sha = hashlib.sha256(bad_ev_bytes).hexdigest()
    bad_ev_run, _, _ = _build_run_folder(
        tmp_path,
        name="bad_evidence",
        producer="stranske/Doc-Lineage",
        source_filename="a.pdf",
        source_bytes=bad_ev_bytes,
        fact_specs=[
            {
                "variable_id": bad_ev_var,
                "value": 0.0125,
                "as_of": "2024-06-30",
                "evidence": {
                    "schema_version": "evidence-object/v1",
                    "evidence_id": "ev:bad",
                    "fact_ref": bad_ev_var,
                    "source_id": bad_ev_sha,
                    "method": "text",
                },
            }
        ],
    )
    with pytest.raises(FactFileError, match=bad_ev_var):
        load_fact_file(bad_ev_run)

    # document_id mismatch
    bad_doc_run, _, _ = _build_run_folder(
        tmp_path,
        name="bad_doc_id",
        producer="stranske/Doc-Lineage",
        source_filename="a.pdf",
        source_bytes=b"doc-id-bytes",
        fact_specs=[
            {
                "value": 0.0125,
                "as_of": "2024-06-30",
                "document_id": "document:wrong",
            }
        ],
    )
    with pytest.raises(FactFileError, match="document_id"):
        load_fact_file(bad_doc_run)

    # Step gap (0, 2)
    step_gap_run, _, _ = _build_run_folder(
        tmp_path,
        name="step_gap",
        producer="stranske/Doc-Lineage",
        source_filename="a.pdf",
        source_bytes=b"step-gap-bytes",
        fact_specs=[
            {"value": 0.0175, "as_of": "2024-06-30", "step": 0},
            {"value": 0.0125, "as_of": "2024-06-30", "step": 2},
        ],
    )
    with pytest.raises(FactFileError, match="contiguous"):
        load_fact_file(step_gap_run)

    def _assert_as_reported_refusal(
        *,
        run_name: str,
        fact_overrides: dict[str, Any],
        field_name: str,
        raw_patch: str | None = None,
        raw_replacement: str | None = None,
    ) -> None:
        bad_var_id = _make_var_id(f"as_reported:{run_name}")
        run_dir, _, facts = _build_run_folder(
            tmp_path,
            name=run_name,
            producer="stranske/Doc-Lineage",
            source_filename="a.pdf",
            source_bytes=f"{run_name}-bytes".encode(),
            fact_specs=[
                {
                    "variable_id": bad_var_id,
                    "value": 0.0155,
                    "as_of": "2024-06-30",
                    **fact_overrides,
                }
            ],
        )
        facts_path = run_dir / "facts.json"
        if raw_patch is not None:
            assert raw_replacement is not None
            facts_path.write_text(
                facts_path.read_text(encoding="utf-8").replace(raw_patch, raw_replacement),
                encoding="utf-8",
            )
        out_dir = tmp_path / f"out_{run_name}"

        with pytest.raises(FactFileError, match=field_name) as exc_info:
            load_fact_file(run_dir)
        error_text = str(exc_info.value)
        assert bad_var_id in error_text
        assert facts[0]["variable_id"] == bad_var_id

        rc = main([str(run_dir), "--output", str(out_dir)])
        captured = capsys.readouterr()
        assert rc == 2
        assert field_name in captured.err
        assert bad_var_id in captured.err
        assert not out_dir.exists()

    _assert_as_reported_refusal(
        run_name="bool_as_reported_value",
        fact_overrides={
            "as_reported_value": True,
            "as_reported_unit": "percent_per_year",
        },
        field_name="as_reported_value",
    )
    _assert_as_reported_refusal(
        run_name="string_as_reported_value",
        fact_overrides={
            "as_reported_value": "1.55",
            "as_reported_unit": "percent_per_year",
        },
        field_name="as_reported_value",
    )
    _assert_as_reported_refusal(
        run_name="empty_as_reported_unit",
        fact_overrides={
            "as_reported_value": 1.55,
            "as_reported_unit": "",
        },
        field_name="as_reported_unit",
    )
    _assert_as_reported_refusal(
        run_name="array_as_reported_unit",
        fact_overrides={
            "as_reported_value": 1.55,
            "as_reported_unit": "percent_per_year",
        },
        field_name="as_reported_unit",
        raw_patch='"as_reported_unit": "percent_per_year"',
        raw_replacement='"as_reported_unit": ["percent_per_year"]',
    )
    _assert_as_reported_refusal(
        run_name="null_as_reported_value",
        fact_overrides={
            "as_reported_value": None,
            "as_reported_unit": "percent_per_year",
        },
        field_name="as_reported_value",
    )
    _assert_as_reported_refusal(
        run_name="nonfinite_float_as_reported_value",
        fact_overrides={
            "as_reported_value": 1.55,
            "as_reported_unit": "percent_per_year",
        },
        field_name="as_reported_value",
        raw_patch='"as_reported_value": 1.55',
        raw_replacement='"as_reported_value": 1e400',
    )
    _assert_as_reported_refusal(
        run_name="overflow_int_as_reported_value",
        fact_overrides={
            "as_reported_value": 10**400,
            "as_reported_unit": "percent_per_year",
        },
        field_name="as_reported_value",
    )

    # Equal as_of statements that disagree are all kept; none is dropped by document_id
    run_tie_1, sha_1, _ = _build_run_folder(
        tmp_path,
        name="tie_1",
        producer="stranske/Doc-Lineage",
        source_filename="t1.pdf",
        source_bytes=b"tie-doc-one",
        fact_specs=[{"value": 0.01, "as_of": "2025-06-30"}],
    )
    run_tie_2, sha_2, _ = _build_run_folder(
        tmp_path,
        name="tie_2",
        producer="stranske/Doc-Lineage",
        source_filename="t2.pdf",
        source_bytes=b"tie-doc-two",
        fact_specs=[{"value": 0.02, "as_of": "2025-06-30"}],
    )
    combined = load_fact_file(run_tie_1) + load_fact_file(run_tie_2)
    grouped = latest_statements(combined)
    from manager_mosaic.importer import _producer_latest_statements

    latest = grouped[(FUND_REF, "fees.management_fee_rate")]["stranske/Doc-Lineage"]
    winner = max(_producer_latest_statements(latest), key=lambda stmt: stmt["document_id"])
    assert winner["document_id"] == max(f"document:{sha_1}", f"document:{sha_2}")
    assert [
        (stmt["document_id"], stmt["values"]) for stmt in _producer_latest_statements(latest)
    ] == sorted([(f"document:{sha_1}", [0.01]), (f"document:{sha_2}", [0.02])])

    # main returns 0 and prints JSON counts; fallback value text without as_reported_unit
    out_cli = tmp_path / "out_cli"
    rc = main([str(run_tie_1), "--output", str(out_cli)])
    captured = capsys.readouterr()
    assert rc == 0
    assert json.loads(captured.out.strip()) == {"groups": 1, "facts": 1, "discrepancies": 0}
    render_store = json.loads((out_cli / "render-store.json").read_text(encoding="utf-8"))
    assert (
        render_store["entries"][0]["mentions"][0]["text"]
        == "0.01 ratio_per_year, stated by stranske/Doc-Lineage"
    )


def test_invalid_utf8_facts_json_raises_fact_file_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_dir = tmp_path / "bad_utf8"
    run_dir.mkdir()
    (run_dir / "source").mkdir()
    (run_dir / "facts.json").write_bytes(b"\xff\xfe not utf-8")
    out_dir = tmp_path / "out"

    with pytest.raises(FactFileError, match="facts.json"):
        load_fact_file(run_dir)
    assert main([str(run_dir), "--output", str(out_dir)]) == 2
    assert "facts.json" in capsys.readouterr().err
    assert not out_dir.exists()


def test_nan_in_evidence_confidence_raises_fact_file_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source_bytes = b"nan-confidence-source"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    var_id = _make_var_id("nan-conf")
    run_dir = tmp_path / "nan_confidence"
    source_dir = run_dir / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "doc.pdf").write_bytes(source_bytes)
    payload = {
        "schema_version": "fact-set/v1",
        "producer": "stranske/Doc-Lineage",
        "dictionary_version": "1",
        "facts": [
            {
                "schema_version": "tracked-variable/v1",
                "variable_id": var_id,
                "ontology_key": "fees.management_fee_rate",
                "entity_ref": FUND_REF,
                "document_id": f"document:{source_sha}",
                "status": "asserted",
                "value": 0.0125,
                "unit": "ratio_per_year",
                "as_of": "2024-06-30",
                "evidence": {
                    "schema_version": "evidence-object/v1",
                    "evidence_id": "ev:nan",
                    "fact_ref": var_id,
                    "source_id": source_sha,
                    "method": "text",
                    "excerpt": "fee text",
                    "locator": {"page": 0},
                    "confidence": float("nan"),
                },
                "provenance": {"document": {}, "mirror": {}},
            }
        ],
    }
    (run_dir / "facts.json").write_text(
        json.dumps(payload, indent=2, allow_nan=True) + "\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"

    facts_path = run_dir / "facts.json"
    with pytest.raises(FactFileError, match="non-standard JSON constant") as exc_info:
        load_fact_file(run_dir)
    assert str(facts_path) in str(exc_info.value)
    assert main([str(run_dir), "--output", str(out_dir)]) == 2
    assert "facts.json" in capsys.readouterr().err
    assert not out_dir.exists()


def test_oversized_integer_value_raises_fact_file_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source_bytes = b"big-int-source"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    var_id = _make_var_id("big-int")
    huge_int = "1" + "0" * 5000
    run_dir = tmp_path / "huge_int"
    source_dir = run_dir / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "doc.pdf").write_bytes(source_bytes)
    facts_json = (
        '{"schema_version":"fact-set/v1","producer":"stranske/Doc-Lineage",'
        '"dictionary_version":"1","facts":[{"schema_version":"tracked-variable/v1",'
        f'"variable_id":"{var_id}","ontology_key":"fees.management_fee_rate",'
        f'"entity_ref":"{FUND_REF}","document_id":"document:{source_sha}",'
        '"status":"asserted",'
        f'"value":{huge_int},'
        '"unit":"ratio_per_year","as_of":"2024-06-30",'
        f'"evidence":{{"schema_version":"evidence-object/v1","evidence_id":"ev:big",'
        f'"fact_ref":"{var_id}","source_id":"{source_sha}","method":"text",'
        '"excerpt":"fee","locator":{"page":0}}},'
        '"provenance":{"document":{},"mirror":{}}}]}'
    )
    (run_dir / "facts.json").write_text(facts_json + "\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    facts_path = run_dir / "facts.json"
    with pytest.raises(FactFileError, match="invalid JSON") as exc_info:
        load_fact_file(run_dir)
    assert str(facts_path) in str(exc_info.value)
    assert main([str(run_dir), "--output", str(out_dir)]) == 2
    assert "facts.json" in capsys.readouterr().err
    assert not out_dir.exists()


def test_out_of_range_number_in_evidence_raises_fact_file_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_dir, _, facts = _build_run_folder(
        tmp_path,
        name="overflowing_evidence",
        producer="stranske/Doc-Lineage",
        source_filename="doc.pdf",
        source_bytes=b"source bytes",
        fact_specs=[{"value": 0.0125, "as_of": "2024-06-30"}],
    )
    facts_path = run_dir / "facts.json"
    payload = json.loads(facts_path.read_text(encoding="utf-8"))
    payload["facts"][0]["evidence"]["locator"]["offset"] = "overflow"
    facts_path.write_text(json.dumps(payload).replace('"overflow"', "1e1000"), encoding="utf-8")

    with pytest.raises(FactFileError, match="evidence contains a non-finite number") as error:
        load_fact_file(run_dir)
    assert str(facts_path) in str(error.value)
    assert facts[0]["variable_id"] in str(error.value)

    out_dir = tmp_path / "out"
    assert main([str(run_dir), "--output", str(out_dir)]) == 2
    assert facts[0]["variable_id"] in capsys.readouterr().err
    assert not out_dir.exists()


def test_conflicting_evidence_id_across_runs_raises_fact_file_error(tmp_path: Path) -> None:
    shared_evidence_id = "ev:shared:conflict"
    run_a, _, facts_a = _build_run_folder(
        tmp_path,
        name="evidence_a",
        producer="stranske/Doc-Lineage",
        source_filename="a.pdf",
        source_bytes=b"evidence-a-bytes",
        fact_specs=[
            {
                "value": 0.0125,
                "as_of": "2024-06-30",
                "evidence_id": shared_evidence_id,
                "excerpt": "excerpt A",
            }
        ],
    )
    run_b, _, facts_b = _build_run_folder(
        tmp_path,
        name="evidence_b",
        producer="stranske/Inv-Man-Intake",
        source_filename="b.pdf",
        source_bytes=b"evidence-b-bytes",
        fact_specs=[
            {
                "value": 0.0125,
                "as_of": "2026-03-04",
                "evidence_id": shared_evidence_id,
                "excerpt": "excerpt B",
            }
        ],
    )
    out_dir = tmp_path / "out"

    with pytest.raises(FactFileError, match=shared_evidence_id) as exc_info:
        import_runs([run_a, run_b], out_dir)
    error_text = str(exc_info.value)
    assert str(run_a / "facts.json") in error_text
    assert str(run_b / "facts.json") in error_text
    assert facts_a[0]["variable_id"] in error_text
    assert facts_b[0]["variable_id"] in error_text
    assert not out_dir.exists()


def test_symlinked_output_source_dir_raises_without_writing(tmp_path: Path) -> None:
    run_a, run_b, _, _, _ = _build_two_producer_runs(tmp_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    escape_dir = tmp_path / "escape"
    escape_dir.mkdir()
    os.symlink(escape_dir, out_dir / "source")

    with pytest.raises(FactFileError, match="symlink"):
        import_runs([run_a, run_b], out_dir)
    assert not (escape_dir / "mosaic-records.jsonl").exists()


def test_symlinked_destination_file_raises_without_writing(tmp_path: Path) -> None:
    run_a, _, sha_a, _, _ = _build_two_producer_runs(tmp_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    source_dir = out_dir / "source"
    source_dir.mkdir()
    os.symlink(tmp_path / "elsewhere.pdf", source_dir / f"{sha_a}.pdf")
    (tmp_path / "elsewhere.pdf").write_bytes(b"x")

    with pytest.raises(FactFileError, match="symlink"):
        import_runs([run_a], out_dir)
    assert not (out_dir / "mosaic-records.jsonl").exists()


def test_source_bytes_change_at_copy_time_raises_fact_file_error(tmp_path: Path) -> None:
    source_bytes = b"stable-at-index-time"
    run_a, _, _ = _build_run_folder(
        tmp_path,
        name="tamper_run",
        producer="stranske/Doc-Lineage",
        source_filename="tamper.pdf",
        source_bytes=source_bytes,
        fact_specs=[{"value": 0.0125, "as_of": "2024-06-30"}],
    )
    source_file = run_a / "source" / "tamper.pdf"
    out_dir = tmp_path / "out"
    original_read_bytes = Path.read_bytes

    def _read_bytes_maybe_tampered(self: Path) -> bytes:
        if self == source_file:
            return b"tampered-after-load"
        return original_read_bytes(self)

    with (
        patch.object(Path, "read_bytes", _read_bytes_maybe_tampered),
        pytest.raises(FactFileError, match="SHA-256"),
    ):
        import_runs([run_a], out_dir)
    assert not (out_dir / "mosaic-records.jsonl").exists()


@pytest.mark.parametrize(
    ("as_of_b", "basis"),
    [("2024-06-30", "same_date"), ("2026-03-04", "cross_date")],
    ids=["same-date", "cross-date"],
)
def test_unequal_values_emit_one_discrepancy(tmp_path: Path, as_of_b: str, basis: str) -> None:
    run_a, _, (input_a,) = _build_run_folder(
        tmp_path,
        name="len_a",
        producer="stranske/Doc-Lineage",
        source_filename="a.pdf",
        source_bytes=b"equal-len-a",
        fact_specs=[{"value": 0.0175, "as_of": "2024-06-30"}],
    )
    run_b, _, (input_b,) = _build_run_folder(
        tmp_path,
        name="len_b",
        producer="stranske/Inv-Man-Intake",
        source_filename="b.pdf",
        source_bytes=b"equal-len-b",
        fact_specs=[{"value": 0.0125, "as_of": as_of_b, "page": 1}],
    )
    out_dir = tmp_path / "out"

    counts = import_runs([run_a, run_b], out_dir)
    assert counts["discrepancies"] == 1
    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    (discrepancy,) = [rec for rec in records if rec["record_type"] == "discrepancy"]
    assert discrepancy["comparison_bases"] == [basis]
    assert [(stmt["as_of"], stmt["values"]) for stmt in discrepancy["statements"]] == [
        ("2024-06-30", [0.0175]),
        (as_of_b, [0.0125]),
    ]
    fact_records = {rec["fact_id"]: rec for rec in records if rec["record_type"] == "fact"}
    assert discrepancy["fact_ids"] == sorted(fact_records)
    for statement, source in zip(discrepancy["statements"], (input_a, input_b), strict=True):
        (fact_id,) = statement["fact_ids"]
        assert fact_records[fact_id]["document_id"] == source["document_id"]
        assert fact_records[fact_id]["primary_evidence_id"] == source["evidence"]["evidence_id"]

    store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
    (entry,) = store["entries"]
    assert [(mention["q"], mention["src"]) for mention in entry["mentions"]] == [
        ("2024-06-30", input_a["evidence"]),
        (as_of_b, input_b["evidence"]),
    ]
    assert entry["thesis"] == (
        f"Sources differ in {basis.replace('_', '-')} comparisons. "
        "stranske/Doc-Lineage (2024-06-30): 0.0175 ratio_per_year. "
        f"stranske/Inv-Man-Intake ({as_of_b}): 0.0125 ratio_per_year."
    )


@pytest.mark.parametrize(
    ("same_date_value", "bases"),
    [(0.01, ["cross_date"]), (0.015, ["cross_date", "same_date"])],
    ids=["same-date-agreement", "both-bases-differ"],
)
def test_basis_describes_only_differing_pairs(
    tmp_path: Path, same_date_value: float, bases: list[str]
) -> None:
    run_dirs = [
        _build_run_folder(
            tmp_path,
            name=producer,
            producer=producer,
            source_filename=f"{producer}.pdf",
            source_bytes=producer.encode(),
            fact_specs=[{"value": value, "as_of": as_of}],
        )[0]
        for producer, value, as_of in [
            ("a", 0.01, "2024-06-30"),
            ("b", same_date_value, "2024-06-30"),
            ("c", 0.02, "2026-03-04"),
        ]
    ]
    out_dir = tmp_path / "out"

    assert import_runs(run_dirs, out_dir)["discrepancies"] == 1
    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    (discrepancy,) = [rec for rec in records if rec["record_type"] == "discrepancy"]
    assert discrepancy["comparison_bases"] == bases


def test_different_entity_refs_refuse_import_without_discrepancy(tmp_path: Path) -> None:
    """Unrelated funds in one batch are refused; they never join into one discrepancy."""
    run_a, _, _ = _build_run_folder(
        tmp_path,
        name="fund_a",
        producer="stranske/Doc-Lineage",
        source_filename="a.pdf",
        source_bytes=b"fund a fee",
        fact_specs=[{"value": 0.0125, "as_of": "2024-06-30", "entity_ref": FUND_REF}],
    )
    run_b, _, _ = _build_run_folder(
        tmp_path,
        name="fund_b",
        producer="stranske/Inv-Man-Intake",
        source_filename="b.pdf",
        source_bytes=b"fund b fee",
        fact_specs=[
            {
                "value": 0.02,
                "as_of": "2026-03-04",
                "entity_ref": "fund:summit_arc_other_series",
            }
        ],
    )
    out_dir = tmp_path / "out"

    with pytest.raises(FactFileError, match="multiple entity_ref values across run folders"):
        import_runs([run_a, run_b], out_dir)
    assert not out_dir.exists()


def test_different_fee_keys_give_no_discrepancy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other_key = "fees.performance_fee_rate"
    monkeypatch.setitem(TERMS, other_key, {"unit": "ratio_per_year", "label": "Performance fee"})
    run_a, _, _ = _build_run_folder(
        tmp_path,
        name="management",
        producer="stranske/Doc-Lineage",
        source_filename="a.pdf",
        source_bytes=b"management fee",
        fact_specs=[{"value": 0.0125, "as_of": "2024-06-30"}],
    )
    run_b, _, _ = _build_run_folder(
        tmp_path,
        name="performance",
        producer="stranske/Inv-Man-Intake",
        source_filename="b.pdf",
        source_bytes=b"performance fee",
        fact_specs=[{"value": 0.02, "as_of": "2026-03-04", "ontology_key": other_key}],
    )
    out_dir = tmp_path / "out"

    assert import_runs([run_a, run_b], out_dir) == {"groups": 2, "facts": 2, "discrepancies": 0}
    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    assert all(rec["record_type"] == "fact" for rec in records)


def test_within_tolerance_values_emit_no_discrepancy(tmp_path: Path) -> None:
    base = 0.0125
    near = 0.0125 + 1e-13
    run_a, _, _ = _build_run_folder(
        tmp_path,
        name="tol_a",
        producer="stranske/Doc-Lineage",
        source_filename="a.pdf",
        source_bytes=b"tol-a",
        fact_specs=[{"value": base, "as_of": "2024-06-30"}],
    )
    run_b, _, _ = _build_run_folder(
        tmp_path,
        name="tol_b",
        producer="stranske/Inv-Man-Intake",
        source_filename="b.pdf",
        source_bytes=b"tol-b",
        fact_specs=[{"value": near, "as_of": "2026-03-04"}],
    )
    out_dir = tmp_path / "out"

    counts = import_runs([run_a, run_b], out_dir)
    assert counts["discrepancies"] == 0


def test_evidence_entity_ref_mismatch_is_rejected(tmp_path: Path) -> None:
    """Evidence with explicit entity_ref that differs from fact entity_ref is rejected."""
    source_bytes = b"entity-ref-mismatch-source"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    var_id = _make_var_id("entity_ref_mismatch")

    run_dir = tmp_path / "entity_ref_mismatch"
    source_dir = run_dir / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "doc.pdf").write_bytes(source_bytes)

    payload = {
        "schema_version": "fact-set/v1",
        "producer": "stranske/Doc-Lineage",
        "dictionary_version": "1",
        "facts": [
            {
                "schema_version": "tracked-variable/v1",
                "variable_id": var_id,
                "ontology_key": "fees.management_fee_rate",
                "entity_ref": FUND_REF,
                "document_id": f"document:{source_sha}",
                "status": "asserted",
                "value": 0.0125,
                "unit": "ratio_per_year",
                "as_of": "2024-06-30",
                "evidence": {
                    "schema_version": "evidence-object/v1",
                    "evidence_id": "ev:entity_ref_mismatch",
                    "fact_ref": var_id,
                    "source_id": source_sha,
                    "method": "text",
                    "excerpt": "Management fee text",
                    "locator": {"page": 0},
                    "entity_ref": "fund:different_fund",
                },
                "provenance": {"document": {}, "mirror": {}},
            }
        ],
    }
    (run_dir / "facts.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    with pytest.raises(FactFileError, match="evidence.entity_ref.*differs from fact entity_ref"):
        import_runs([run_dir], out_dir)
    assert not out_dir.exists()


def test_evidence_entity_ref_matching_is_accepted(tmp_path: Path) -> None:
    """Evidence with explicit entity_ref matching the fact entity_ref is accepted."""
    source_bytes = b"entity-ref-matching-source"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    var_id = _make_var_id("entity_ref_matching")

    run_dir = tmp_path / "entity_ref_matching"
    source_dir = run_dir / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "doc.pdf").write_bytes(source_bytes)

    payload = {
        "schema_version": "fact-set/v1",
        "producer": "stranske/Doc-Lineage",
        "dictionary_version": "1",
        "facts": [
            {
                "schema_version": "tracked-variable/v1",
                "variable_id": var_id,
                "ontology_key": "fees.management_fee_rate",
                "entity_ref": FUND_REF,
                "document_id": f"document:{source_sha}",
                "status": "asserted",
                "value": 0.0125,
                "unit": "ratio_per_year",
                "as_of": "2024-06-30",
                "evidence": {
                    "schema_version": "evidence-object/v1",
                    "evidence_id": "ev:entity_ref_matching",
                    "fact_ref": var_id,
                    "source_id": source_sha,
                    "method": "text",
                    "excerpt": "Management fee text",
                    "locator": {"page": 0},
                    "entity_ref": FUND_REF,
                },
                "provenance": {"document": {}, "mirror": {}},
            }
        ],
    }
    (run_dir / "facts.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    counts = import_runs([run_dir], out_dir)
    assert counts == {"groups": 1, "facts": 1, "discrepancies": 0}


def test_evidence_entity_ref_omitted_is_accepted(tmp_path: Path) -> None:
    """Evidence without entity_ref is accepted (backward compatibility)."""
    source_bytes = b"entity-ref-omitted-source"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    var_id = _make_var_id("entity_ref_omitted")

    run_dir = tmp_path / "entity_ref_omitted"
    source_dir = run_dir / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "doc.pdf").write_bytes(source_bytes)

    payload = {
        "schema_version": "fact-set/v1",
        "producer": "stranske/Doc-Lineage",
        "dictionary_version": "1",
        "facts": [
            {
                "schema_version": "tracked-variable/v1",
                "variable_id": var_id,
                "ontology_key": "fees.management_fee_rate",
                "entity_ref": FUND_REF,
                "document_id": f"document:{source_sha}",
                "status": "asserted",
                "value": 0.0125,
                "unit": "ratio_per_year",
                "as_of": "2024-06-30",
                "evidence": {
                    "schema_version": "evidence-object/v1",
                    "evidence_id": "ev:entity_ref_omitted",
                    "fact_ref": var_id,
                    "source_id": source_sha,
                    "method": "text",
                    "excerpt": "Management fee text",
                    "locator": {"page": 0},
                },
                "provenance": {"document": {}, "mirror": {}},
            }
        ],
    }
    (run_dir / "facts.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    counts = import_runs([run_dir], out_dir)
    assert counts == {"groups": 1, "facts": 1, "discrepancies": 0}


def test_evidence_document_ref_sha256_mismatch_is_rejected(tmp_path: Path) -> None:
    """Evidence with document_ref.sha256 differing from source_id is rejected."""
    source_bytes = b"document-ref-sha256-mismatch-source"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    var_id = _make_var_id("document_ref_sha256_mismatch")
    wrong_sha = "a" * 64

    run_dir = tmp_path / "document_ref_sha256_mismatch"
    source_dir = run_dir / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "doc.pdf").write_bytes(source_bytes)

    payload = {
        "schema_version": "fact-set/v1",
        "producer": "stranske/Doc-Lineage",
        "dictionary_version": "1",
        "facts": [
            {
                "schema_version": "tracked-variable/v1",
                "variable_id": var_id,
                "ontology_key": "fees.management_fee_rate",
                "entity_ref": FUND_REF,
                "document_id": f"document:{source_sha}",
                "status": "asserted",
                "value": 0.0125,
                "unit": "ratio_per_year",
                "as_of": "2024-06-30",
                "evidence": {
                    "schema_version": "evidence-object/v1",
                    "evidence_id": "ev:document_ref_sha256_mismatch",
                    "fact_ref": var_id,
                    "source_id": source_sha,
                    "method": "text",
                    "excerpt": "Management fee text",
                    "locator": {"page": 0},
                    "document_ref": {
                        "sha256": wrong_sha,
                        "doc_key": f"{FUND_REF}/legal_document/2024-06-30",
                        "doc_type": "legal_document",
                        "text_basis": "native",
                        "page": 0,
                    },
                },
                "provenance": {"document": {}, "mirror": {}},
            }
        ],
    }
    (run_dir / "facts.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    with pytest.raises(
        FactFileError, match="evidence.document_ref.sha256.*differs from evidence.source_id"
    ):
        import_runs([run_dir], out_dir)
    assert not out_dir.exists()


def test_evidence_document_ref_sha256_matching_is_accepted(tmp_path: Path) -> None:
    """Evidence with document_ref.sha256 matching source_id is accepted."""
    source_bytes = b"document-ref-sha256-matching-source"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    var_id = _make_var_id("document_ref_sha256_matching")

    run_dir = tmp_path / "document_ref_sha256_matching"
    source_dir = run_dir / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "doc.pdf").write_bytes(source_bytes)

    payload = {
        "schema_version": "fact-set/v1",
        "producer": "stranske/Doc-Lineage",
        "dictionary_version": "1",
        "facts": [
            {
                "schema_version": "tracked-variable/v1",
                "variable_id": var_id,
                "ontology_key": "fees.management_fee_rate",
                "entity_ref": FUND_REF,
                "document_id": f"document:{source_sha}",
                "status": "asserted",
                "value": 0.0125,
                "unit": "ratio_per_year",
                "as_of": "2024-06-30",
                "evidence": {
                    "schema_version": "evidence-object/v1",
                    "evidence_id": "ev:document_ref_sha256_matching",
                    "fact_ref": var_id,
                    "source_id": source_sha,
                    "method": "text",
                    "excerpt": "Management fee text",
                    "locator": {"page": 0},
                    "document_ref": {
                        "sha256": source_sha,
                        "doc_key": f"{FUND_REF}/legal_document/2024-06-30",
                        "doc_type": "legal_document",
                        "text_basis": "native",
                        "page": 0,
                    },
                },
                "provenance": {"document": {}, "mirror": {}},
            }
        ],
    }
    (run_dir / "facts.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    counts = import_runs([run_dir], out_dir)
    assert counts == {"groups": 1, "facts": 1, "discrepancies": 0}


def test_evidence_document_ref_omitted_is_accepted(tmp_path: Path) -> None:
    """Evidence without document_ref is accepted (backward compatibility)."""
    source_bytes = b"document-ref-omitted-source"
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    var_id = _make_var_id("document_ref_omitted")

    run_dir = tmp_path / "document_ref_omitted"
    source_dir = run_dir / "source"
    source_dir.mkdir(parents=True)
    (source_dir / "doc.pdf").write_bytes(source_bytes)

    payload = {
        "schema_version": "fact-set/v1",
        "producer": "stranske/Doc-Lineage",
        "dictionary_version": "1",
        "facts": [
            {
                "schema_version": "tracked-variable/v1",
                "variable_id": var_id,
                "ontology_key": "fees.management_fee_rate",
                "entity_ref": FUND_REF,
                "document_id": f"document:{source_sha}",
                "status": "asserted",
                "value": 0.0125,
                "unit": "ratio_per_year",
                "as_of": "2024-06-30",
                "evidence": {
                    "schema_version": "evidence-object/v1",
                    "evidence_id": "ev:document_ref_omitted",
                    "fact_ref": var_id,
                    "source_id": source_sha,
                    "method": "text",
                    "excerpt": "Management fee text",
                    "locator": {"page": 0},
                },
                "provenance": {"document": {}, "mirror": {}},
            }
        ],
    }
    (run_dir / "facts.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    counts = import_runs([run_dir], out_dir)
    assert counts == {"groups": 1, "facts": 1, "discrepancies": 0}


def test_fee_import_refuses_whitespace_only_primary_evidence_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad_var_id = _make_var_id("whitespace_evidence_id")
    fee_fact = _fixture_fact(_INV_MAN_REAL)
    fee_fact["variable_id"] = bad_var_id
    fee_fact["evidence"]["evidence_id"] = "  "
    fee_fact["evidence"]["fact_ref"] = bad_var_id
    run_dir = _write_run_from_fixture_source(
        tmp_path,
        "whitespace_evidence_id",
        fixture_dir=_INV_MAN_REAL,
        producer="stranske/Inv-Man-Intake",
        facts=[fee_fact],
    )
    out_dir = tmp_path / "out"

    with pytest.raises(FactFileError, match=bad_var_id) as exc_info:
        import_runs([run_dir], out_dir)
    assert "evidence_id must be a non-blank string" in str(exc_info.value)
    assert not out_dir.exists()

    assert main([str(run_dir), "--output", str(out_dir)]) == 2
    captured = capsys.readouterr()
    assert bad_var_id in captured.err
    assert "evidence_id must be a non-blank string" in captured.err
    assert not out_dir.exists()


def test_opaque_primary_evidence_id_survives_import_unchanged(tmp_path: Path) -> None:
    run_dir = UPSTREAM_DIR / "doc-lineage"
    input_facts = json.loads((run_dir / "facts.json").read_text(encoding="utf-8"))["facts"]
    out_dir = tmp_path / "out"

    counts = import_runs([run_dir], out_dir)

    assert counts == {"groups": 1, "facts": len(input_facts), "discrepancies": 0}
    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    fact_records = [rec for rec in records if rec["record_type"] == "fact"]
    imported_by_evidence_id = {
        rec["primary_evidence_id"]: rec["primary_evidence_id"] for rec in fact_records
    }
    for fact in input_facts:
        evidence_id = fact["evidence"]["evidence_id"]
        assert imported_by_evidence_id[evidence_id] == evidence_id


def test_two_tier_valid_reported_percentages_still_import(tmp_path: Path) -> None:
    run_dir, _, _ = _build_run_folder(
        tmp_path,
        name="two_tier_reported",
        producer="stranske/Doc-Lineage",
        source_filename="lpa.pdf",
        source_bytes=b"%PDF-1.4 two-tier reported fee schedule\n",
        fact_specs=[
            {
                "value": 0.0175,
                "as_reported_value": 1.75,
                "as_reported_unit": "percent_per_year",
                "as_of": "2024-06-30",
                "step": 0,
                "step_label": "Commitment Period",
            },
            {
                "value": 0.0125,
                "as_reported_value": 1.25,
                "as_reported_unit": "percent_per_year",
                "as_of": "2024-06-30",
                "step": 1,
                "step_label": "Post-Commitment Period",
            },
        ],
    )
    out_dir = tmp_path / "out"

    counts = import_runs([run_dir], out_dir)
    assert counts == {"groups": 1, "facts": 2, "discrepancies": 0}

    render_store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
    (entry,) = render_store["entries"]
    assert entry["thesis"] == (
        "Single producer (uncorroborated). "
        "stranske/Doc-Lineage (2024-06-30): 1.75% a year, then 1.25% a year."
    )
