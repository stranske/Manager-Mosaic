"""Offline join tests importing real producer reference run folders."""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from manager_mosaic.importer import FactFileError, import_runs, main

REPO_ROOT = Path(__file__).resolve().parents[1]
UPSTREAM_DIR = REPO_ROOT / "tests" / "fixtures" / "upstream"
PINS_PATH = UPSTREAM_DIR / "PINS.json"
JOINS_PATH = REPO_ROOT / "interop" / "joins.json"
REAL_DOCUMENT_EXPECTED_COMPARISON_BASES = ["cross_date"]
REAL_DOCUMENT_EXPECTED_STATEMENTS = [
    ("stranske/Doc-Lineage", "2025-02-26", [0.0155, 0.0135]),
    ("stranske/Inv-Man-Intake", "2025-01-23", [0.017]),
]
BPEA_INVESTMENT_PERIOD_VARIABLE_ID = (
    "var:c2cfaf545e83a37c4753714b0d45ccd59dd5045a10ea5c2e8886a06a9f7c0c8a"
)
BPEA_POST_INVESTMENT_VARIABLE_ID = (
    "var:22870f82857863611d0ea9a9eaf451a1eec44b94814e545d118e238822d6dbfb"
)


def _latest_as_of_per_producer(run_name: str) -> dict[str, str]:
    payload = json.loads((UPSTREAM_DIR / run_name / "facts.json").read_text(encoding="utf-8"))
    by_producer: dict[str, str] = {}
    for fact in payload["facts"]:
        producer = payload["producer"]
        as_of = fact["as_of"]
        if producer not in by_producer or as_of > by_producer[producer]:
            by_producer[producer] = as_of
    return by_producer


def test_real_document_fixture_dates_match_cross_date_decision() -> None:
    doc_dates = _latest_as_of_per_producer("doc-lineage-real-documents")
    inv_dates = _latest_as_of_per_producer("inv-man-intake-real-documents")
    assert doc_dates == {"stranske/Doc-Lineage": "2025-02-26"}
    assert inv_dates == {"stranske/Inv-Man-Intake": "2025-01-23"}
    assert doc_dates["stranske/Doc-Lineage"] != inv_dates["stranske/Inv-Man-Intake"]


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_zero_fee_bpea_variant_keeps_original_schedule_expectations(tmp_path: Path) -> None:
    copied_run = tmp_path / "doc-lineage-zero-fee"
    shutil.copytree(UPSTREAM_DIR / "doc-lineage-real-documents", copied_run)
    facts_path = copied_run / "facts.json"
    payload = json.loads(facts_path.read_text(encoding="utf-8"))
    step0 = next(fact for fact in payload["facts"] if fact.get("step") == 0)
    step0["value"] = 0.0
    step0["as_reported_value"] = 0.0
    facts_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    out_dir = tmp_path / "out_zero"
    counts = import_runs(
        [copied_run, UPSTREAM_DIR / "inv-man-intake-real-documents"],
        out_dir,
    )
    assert counts == {"groups": 1, "facts": 3, "discrepancies": 1}

    baseline_out = tmp_path / "out_baseline"
    baseline_counts = import_runs(
        [
            UPSTREAM_DIR / "doc-lineage-real-documents",
            UPSTREAM_DIR / "inv-man-intake-real-documents",
        ],
        baseline_out,
    )
    assert baseline_counts == {"groups": 1, "facts": 3, "discrepancies": 1}
    records = _load_jsonl(baseline_out / "mosaic-records.jsonl")
    discrepancy = next(rec for rec in records if rec["record_type"] == "discrepancy")
    assert [
        (stmt["producer"], stmt["as_of"], stmt["values"]) for stmt in discrepancy["statements"]
    ] == REAL_DOCUMENT_EXPECTED_STATEMENTS


def test_real_documents_give_one_group_and_one_discrepancy(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    counts = import_runs(
        [
            UPSTREAM_DIR / "doc-lineage-real-documents",
            UPSTREAM_DIR / "inv-man-intake-real-documents",
        ],
        out_dir,
    )

    assert counts == {"groups": 1, "facts": 3, "discrepancies": 1}

    records = _load_jsonl(out_dir / "mosaic-records.jsonl")
    fact_records = [rec for rec in records if rec["record_type"] == "fact"]
    discrepancy_records = [rec for rec in records if rec["record_type"] == "discrepancy"]

    assert len(records) == 4
    assert len(fact_records) == 3
    assert all(rec["unit"] == "ratio_per_year" for rec in fact_records)
    assert all(rec["entity_ref"] == "fund:bpea_private_equity_fund_ix" for rec in fact_records)

    doc_lineage_doc_id = "document:176555769998f0823e4e3cc7545d3f65a327cdfa0f8ab6abbecb19b300db1dc3"
    inv_man_doc_id = "document:7b1a46c2df6ab3663296d3d5a8603f24418d80a037697328db5e927040b54cc3"
    doc_ids = {rec["document_id"] for rec in fact_records}
    assert doc_ids == {doc_lineage_doc_id, inv_man_doc_id}

    doc_lineage_facts = [
        rec
        for rec in fact_records
        if rec["producer"] == "stranske/Doc-Lineage" and rec["document_id"] == doc_lineage_doc_id
    ]
    assert len(doc_lineage_facts) == 2
    tier_variable_ids = {rec["source_variable_id"] for rec in doc_lineage_facts}
    assert tier_variable_ids == {
        BPEA_INVESTMENT_PERIOD_VARIABLE_ID,
        BPEA_POST_INVESTMENT_VARIABLE_ID,
    }
    tier_by_value = {rec["value"]: rec["source_variable_id"] for rec in doc_lineage_facts}
    assert tier_by_value[0.0155] == BPEA_INVESTMENT_PERIOD_VARIABLE_ID
    assert tier_by_value[0.0135] == BPEA_POST_INVESTMENT_VARIABLE_ID

    for rec in fact_records:
        if rec["producer"] == "stranske/Doc-Lineage":
            assert rec["document_id"] == doc_lineage_doc_id
        elif rec["producer"] == "stranske/Inv-Man-Intake":
            assert rec["document_id"] == inv_man_doc_id

    assert len(discrepancy_records) == 1
    discrepancy = discrepancy_records[0]
    assert discrepancy["comparison_bases"] == REAL_DOCUMENT_EXPECTED_COMPARISON_BASES
    assert discrepancy["fact_ids"] == sorted(rec["fact_id"] for rec in fact_records)
    statements = discrepancy["statements"]
    assert [
        (stmt["producer"], stmt["as_of"], stmt["values"]) for stmt in statements
    ] == REAL_DOCUMENT_EXPECTED_STATEMENTS
    fact_by_id = {rec["fact_id"]: rec for rec in fact_records}
    for statement in statements:
        for fact_id in statement["fact_ids"]:
            assert fact_by_id[fact_id]["primary_evidence_id"]
    store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
    (entry,) = store["entries"]
    assert entry["thesis"].startswith("Sources differ in cross-date comparisons.")
    assert "stranske/Doc-Lineage (2025-02-26)" in entry["thesis"]
    assert "stranske/Inv-Man-Intake (2025-01-23)" in entry["thesis"]
    mention_evidence_ids = {mention["src"]["evidence_id"] for mention in entry["mentions"]}
    assert mention_evidence_ids == {
        rec["primary_evidence_id"] for rec in fact_records if rec["status"] == "asserted"
    }
    assert [
        (mention["q"], mention["src"]["source_id"], mention["src"]["locator"]["page"])
        for mention in entry["mentions"]
    ] == [
        ("2025-02-26", doc_lineage_doc_id.removeprefix("document:"), 2),
        ("2025-02-26", doc_lineage_doc_id.removeprefix("document:"), 2),
        ("2025-01-23", inv_man_doc_id.removeprefix("document:"), 3),
    ]
    assert all("basis" not in rec for rec in fact_records)
    assert "(inferred)" not in entry["thesis"]
    assert all("inferred by" not in mention["text"] for mention in entry["mentions"])


def test_real_documents_inferred_step_zero_keeps_provenance(tmp_path: Path) -> None:
    copied_run = tmp_path / "doc-lineage-inferred-step0"
    shutil.copytree(UPSTREAM_DIR / "doc-lineage-real-documents", copied_run)
    facts_path = copied_run / "facts.json"
    payload = json.loads(facts_path.read_text(encoding="utf-8"))
    step0 = next(fact for fact in payload["facts"] if fact.get("step") == 0)
    assert step0["value"] == 0.0155
    step0_variable_id = step0["variable_id"]
    step0_evidence = copy.deepcopy(step0["evidence"])
    step0["status"] = "inferred"
    facts_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    doc_run = UPSTREAM_DIR / "doc-lineage-real-documents"
    inv_run = UPSTREAM_DIR / "inv-man-intake-real-documents"
    baseline_out = tmp_path / "out_unmarked"
    baseline_counts = import_runs([doc_run, inv_run], baseline_out)
    assert baseline_counts == {"groups": 1, "facts": 3, "discrepancies": 1}

    out_dir = tmp_path / "out"
    counts = import_runs([copied_run, inv_run], out_dir)
    assert counts == baseline_counts

    facts_jsonl = out_dir / "mosaic-records.jsonl"
    records = _load_jsonl(facts_jsonl)
    fact_records = [rec for rec in records if rec["record_type"] == "fact"]
    inferred_records = [rec for rec in fact_records if rec.get("basis") == "inferred"]
    assert len(inferred_records) == 1
    inferred_fact = inferred_records[0]
    assert inferred_fact["value"] == 0.0155
    assert inferred_fact["status"] == "asserted"
    assert inferred_fact["basis"] == "inferred"
    assert inferred_fact["primary_evidence_id"] == step0_evidence["evidence_id"]
    assert inferred_fact["source_variable_id"] == step0_variable_id
    assert all(
        "basis" not in rec for rec in fact_records if rec["fact_id"] != inferred_fact["fact_id"]
    )

    store = json.loads((out_dir / "render-store.json").read_text(encoding="utf-8"))
    (entry,) = store["entries"]
    mentions_for_155 = [m for m in entry["mentions"] if m.get("value") == 0.0155]
    assert len(mentions_for_155) == 1
    mention = mentions_for_155[0]
    assert mention["src"] == step0_evidence
    assert "inferred by" in mention["text"]
    assert mention["text"] == "1.55% a year (investment period), inferred by stranske/Doc-Lineage"

    other_mentions = [m for m in entry["mentions"] if m.get("value") != 0.0155]
    assert all("inferred by" not in m["text"] for m in other_mentions)
    assert all("stated by" in m["text"] for m in other_mentions)

    assert "1.55% a year (inferred)" in entry["thesis"]
    assert entry["thesis"].count("(inferred)") == 1


def test_valid_reported_percentage_displays_as_reported(tmp_path: Path) -> None:
    doc_run = UPSTREAM_DIR / "doc-lineage-real-documents"
    inv_run = UPSTREAM_DIR / "inv-man-intake-real-documents"

    out_reported = tmp_path / "out_reported"
    import_runs([doc_run, inv_run], out_reported)
    store_reported = json.loads((out_reported / "render-store.json").read_text(encoding="utf-8"))
    (entry_reported,) = store_reported["entries"]
    assert "1.55% a year" in entry_reported["thesis"]

    copied_run = tmp_path / "doc-lineage-omitted-reported"
    shutil.copytree(doc_run, copied_run)
    facts_path = copied_run / "facts.json"
    payload = json.loads(facts_path.read_text(encoding="utf-8"))
    first_fact = payload["facts"][0]
    assert first_fact["value"] == 0.0155
    first_fact.pop("as_reported_value", None)
    first_fact.pop("as_reported_unit", None)
    facts_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    out_omitted = tmp_path / "out_omitted"
    import_runs([copied_run, inv_run], out_omitted)
    store_omitted = json.loads((out_omitted / "render-store.json").read_text(encoding="utf-8"))
    (entry_omitted,) = store_omitted["entries"]
    assert "0.0155 ratio_per_year" in entry_omitted["thesis"]


def test_altered_unit_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    copied_run = tmp_path / "inv-man-intake-real-documents"
    shutil.copytree(UPSTREAM_DIR / "inv-man-intake-real-documents", copied_run)

    facts_path = copied_run / "facts.json"
    payload = json.loads(facts_path.read_text(encoding="utf-8"))
    assert len(payload["facts"]) == 1
    payload["facts"][0]["unit"] = "percent_per_year"
    facts_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    expected_msg = (
        "unit must be 'ratio_per_year' for 'fees.management_fee_rate', got 'percent_per_year'"
    )

    with pytest.raises(FactFileError, match=expected_msg):
        import_runs([copied_run], out_dir)
    assert not out_dir.exists()

    rc = main([str(copied_run), "--output", str(out_dir)])
    captured = capsys.readouterr()
    assert rc == 2
    assert expected_msg in captured.err
    assert not out_dir.exists()


@pytest.mark.parametrize(
    "defect",
    [
        pytest.param("remove_locator", id="remove_locator"),
        pytest.param("remove_page", id="remove_page"),
    ],
)
def test_missing_evidence_locator_page_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    defect: str,
) -> None:
    copied_run = tmp_path / "doc-lineage-real-documents"
    shutil.copytree(UPSTREAM_DIR / "doc-lineage-real-documents", copied_run)
    inv_run = UPSTREAM_DIR / "inv-man-intake-real-documents"

    facts_path = copied_run / "facts.json"
    payload = json.loads(facts_path.read_text(encoding="utf-8"))
    first_evidence = payload["facts"][0]["evidence"]
    variable_id = payload["facts"][0]["variable_id"]
    if defect == "remove_locator":
        first_evidence.pop("locator", None)
    else:
        locator = first_evidence["locator"]
        locator.pop("page", None)
        assert "order" in locator
    facts_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    expected_fragment = "locator.page"

    with pytest.raises(FactFileError) as exc_info:
        import_runs([copied_run, inv_run], out_dir)
    error_text = str(exc_info.value)
    assert variable_id in error_text
    assert expected_fragment in error_text
    assert not out_dir.exists()

    rc = main([str(copied_run), str(inv_run), "--output", str(out_dir)])
    captured = capsys.readouterr()
    assert rc == 2
    assert variable_id in captured.err
    assert expected_fragment in captured.err
    assert not out_dir.exists()


def test_committed_fact_files_match_their_pins() -> None:
    pins_payload = json.loads(PINS_PATH.read_text(encoding="utf-8"))
    pins = pins_payload["pins"]
    assert pins
    expected_pin_names = {
        "doc-lineage",
        "inv-man-intake",
        "doc-lineage-real-documents",
        "inv-man-intake-real-documents",
    }
    assert {entry["name"] for entry in pins} == expected_pin_names

    for entry in pins:
        facts_path = UPSTREAM_DIR / entry["name"] / "facts.json"
        assert facts_path.is_file(), f"Missing committed facts.json for {entry['name']}"

        actual_sha = hashlib.sha256(facts_path.read_bytes()).hexdigest()
        assert actual_sha == entry["facts_sha256"]

        facts_payload = json.loads(facts_path.read_text(encoding="utf-8"))
        assert facts_payload["producer"] == entry["repo"]


def test_joins_file_declares_j1r_and_j2r() -> None:
    joins_payload = json.loads(JOINS_PATH.read_text(encoding="utf-8"))
    joins = joins_payload["joins"]

    real_doc_joins = [join for join in joins if join["stage"] == "real_documents"]
    assert len(real_doc_joins) == 2
    assert [(join["id"], join["upstream"], join["stage"]) for join in real_doc_joins] == [
        ("J1R", "stranske/Doc-Lineage", "real_documents"),
        ("J2R", "stranske/Inv-Man-Intake", "real_documents"),
    ]

    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    defined_functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    for join in real_doc_joins:
        test_file, sep, func_name = join["test"].partition("::")
        assert sep == "::"
        assert test_file == "tests/test_join_real_documents.py"
        assert func_name in defined_functions
        assert func_name == "test_real_documents_give_one_group_and_one_discrepancy"
