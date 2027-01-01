"""Synthetic ingest fixtures validated against checked-in schemas, offline."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from manager_mosaic import validate_evidence_object

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "backplane"
SCHEMAS = ROOT / "docs" / "contracts" / "schemas"


def _fixture(name: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return document


def _validator() -> Draft202012Validator:
    schema = json.loads((SCHEMAS / "evidence-object-v1.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


@pytest.fixture
def cli_without_optional_format_providers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Make the optional imports fail in a fresh interpreter, even when installed.
    for module in ("rfc3339_validator", "rfc3986_validator"):
        (tmp_path / f"{module}.py").write_text(
            f"raise ModuleNotFoundError(name={module!r})\n", encoding="utf-8"
        )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)


def test_valid_evidence_object_fixture_loads() -> None:
    document = _fixture("valid_evidence_object.json")
    assert document["schema_version"] == "evidence-object/v1"
    _validator().validate(document)


def test_missing_excerpt_fixture_is_rejected() -> None:
    document = _fixture("invalid_evidence_object_missing_excerpt.json")
    valid = _fixture("valid_evidence_object.json")
    assert document == {key: value for key, value in valid.items() if key != "excerpt"}
    errors = list(_validator().iter_errors(document))
    assert len(errors) == 1
    assert errors[0].validator == "required"
    assert "excerpt" in errors[0].message


def _cli_report(tmp_path: Path, *arguments: str, conformant: bool) -> dict[str, Any]:
    report_path = tmp_path / "report.json"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "validate_run_contract.py"),
            *arguments,
            "--schema-dir",
            str(SCHEMAS),
            "--report-json",
            str(report_path),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    diagnostics = result.stdout + result.stderr
    assert result.returncode == (0 if conformant else 1), diagnostics
    # An unhandled exception also exits with status 1. Require the CLI report.
    assert report_path.is_file(), diagnostics
    report: dict[str, Any] = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["conformant"] is conformant
    return report


def _consumer_cli_report(
    input_path: Path,
    tmp_path: Path,
    *,
    conformant: bool,
    registry_path: Path = ROOT / "config" / "backplane_participants.json",
) -> dict[str, Any]:
    report = _cli_report(
        tmp_path,
        str(input_path),
        "--registry",
        str(registry_path),
        "--repo",
        "stranske/Manager-Mosaic",
        conformant=conformant,
    )
    assert report["role"] == "consumer"
    assert report["skipped"] is False
    return report


@pytest.mark.usefixtures("cli_without_optional_format_providers")
@pytest.mark.parametrize(
    ("filename", "conformant"),
    [
        ("valid_evidence_object.json", True),
        ("invalid_evidence_object_missing_excerpt.json", False),
    ],
)
def test_consumer_cli_validates_evidence_fixture(
    filename: str, conformant: bool, tmp_path: Path
) -> None:
    report = _consumer_cli_report(FIXTURES / filename, tmp_path, conformant=conformant)
    assert (validate_evidence_object(_fixture(filename)) == []) is conformant
    assert report["violations"] == (
        []
        if conformant
        else [{"path": "", "message": "ingested-as-evidence-object/v1: (required:excerpt)"}]
    )


@pytest.mark.usefixtures("cli_without_optional_format_providers")
def test_consumer_cli_accepts_manifest_without_optional_timestamp(tmp_path: Path) -> None:
    fixture = FIXTURES.parent / "upstream" / "doc-lineage" / "manifest.json"
    document = json.loads(fixture.read_text(encoding="utf-8"))
    document.pop("created_at", None)
    input_path = tmp_path / "manifest.json"
    input_path.write_text(json.dumps(document), encoding="utf-8")

    report = _consumer_cli_report(input_path, tmp_path, conformant=True)
    assert report["violations"] == []


@pytest.mark.usefixtures("cli_without_optional_format_providers")
@pytest.mark.parametrize(
    ("filename", "timestamp_field"), [("run.json", "recorded_at"), ("manifest.json", "created_at")]
)
@pytest.mark.parametrize(
    ("timestamp", "violation"),
    [
        pytest.param("2024-02-29T12:00:00.123+05:30", None, id="valid-timestamp"),
        pytest.param("2024-02-29t23:59:59.123456789-00:00", None, id="unknown-local-offset"),
        pytest.param("2024-02-30T12:00:00Z", "format", id="invalid-calendar-date"),
        pytest.param("2024-02-29T12:00:00+00:60", "format", id="invalid-offset-minute"),
        pytest.param(1709217600, "type", id="numeric-timestamp"),
    ],
)
def test_consumer_cli_validates_ingested_timestamp_without_optional_provider(
    filename: str, timestamp_field: str, timestamp: str | int, violation: str | None, tmp_path: Path
) -> None:
    fixture = FIXTURES.parent / "upstream" / "doc-lineage" / filename
    document = json.loads(fixture.read_text(encoding="utf-8"))
    document[timestamp_field] = timestamp
    input_path = tmp_path / filename
    input_path.write_text(json.dumps(document), encoding="utf-8")

    report = _consumer_cli_report(input_path, tmp_path, conformant=violation is None)
    assert report["violations"] == (
        []
        if violation is None
        else [
            {
                "path": f"/{timestamp_field}",
                "message": f"ingested-as-{document['schema_version']}: ({violation})",
            }
        ]
    )


@pytest.mark.usefixtures("cli_without_optional_format_providers")
@pytest.mark.parametrize("invalid_field", [None, "recorded_at", "created_at"])
def test_producer_cli_validates_run_and_manifest_without_optional_provider(
    invalid_field: str | None, tmp_path: Path
) -> None:
    fixture_dir = FIXTURES.parent / "upstream" / "doc-lineage"
    run_path = tmp_path / "run.json"
    manifest_path = tmp_path / "manifest.json"
    for path, field in [(run_path, "recorded_at"), (manifest_path, "created_at")]:
        document = json.loads((fixture_dir / path.name).read_text(encoding="utf-8"))
        document[field] = (
            "2024-02-30T12:00:00Z" if field == invalid_field else "2024-02-29T12:00:00Z"
        )
        path.write_text(json.dumps(document), encoding="utf-8")

    repo = "stranske/Doc-Lineage"
    registry_path = tmp_path / "participants.json"
    registry_path.write_text(
        json.dumps({"participants": [{"repo": repo, "role": "producer", "status": "conformant"}]}),
        encoding="utf-8",
    )
    report = _cli_report(
        tmp_path,
        str(run_path),
        "--manifest",
        str(manifest_path),
        "--registry",
        str(registry_path),
        "--repo",
        repo,
        conformant=invalid_field is None,
    )
    assert report["role"] == "producer"
    assert report["skipped"] is False
    assert [item["path"] for item in report["violations"]] == (
        [] if invalid_field is None else [invalid_field]
    )


@pytest.mark.usefixtures("cli_without_optional_format_providers")
@pytest.mark.parametrize(
    ("published_at", "conformant"),
    [
        pytest.param("2024-02-29T12:00:00Z", True, id="leap-day-utc"),
        pytest.param("2024-02-29T12:00:00+05:30", True, id="numeric-offset"),
        pytest.param("2024-02-30T12:00:00Z", False, id="invalid-calendar-date"),
        pytest.param("2024-02-29T12:00:00", False, id="missing-offset"),
    ],
)
def test_identity_map_cli_validates_timestamp_without_optional_provider(
    published_at: str, conformant: bool, tmp_path: Path
) -> None:
    identity_map = {
        "schema_version": "identity-map/v1",
        "entity_type": "fund",
        "publisher": "stranske/Manager-Mosaic",
        "published_at": published_at,
        "entries": [
            {"canonical_id": "fund:demo", "aliases": ["Demo"], "native_keys": {}, "confidence": 1}
        ],
    }
    input_path = tmp_path / "identity-map.json"
    input_path.write_text(json.dumps(identity_map), encoding="utf-8")
    report = _cli_report(tmp_path, "--identity-map", str(input_path), conformant=conformant)
    assert [item["path"] for item in report["violations"]] == (
        [] if conformant else [f"{input_path}:/published_at"]
    )


@pytest.mark.usefixtures("cli_without_optional_format_providers")
@pytest.mark.parametrize("standalone", [False, True], ids=["fact-set", "tracked-variable"])
@pytest.mark.parametrize(
    "timestamp_path",
    [("extracted_at",), ("provenance", "source_system", "exported_at")],
    ids=["extracted-at", "source-exported-at"],
)
@pytest.mark.parametrize(
    ("timestamp", "conformant"),
    [
        pytest.param("2024-02-29T12:00:00Z", True, id="valid-timestamp"),
        pytest.param("2024-02-29t12:00:00z", True, id="lowercase-timestamp"),
        pytest.param("2024-02-30T12:00:00Z", False, id="invalid-calendar-date"),
    ],
)
def test_cli_validates_tracked_variable_timestamp_without_optional_providers(
    standalone: bool,
    timestamp_path: tuple[str, ...],
    timestamp: str,
    conformant: bool,
    tmp_path: Path,
) -> None:
    fixture = FIXTURES.parent / "upstream" / "doc-lineage" / "facts.json"
    fact_set = json.loads(fixture.read_text(encoding="utf-8"))
    fact = fact_set["facts"][0]
    timestamp_parent = fact
    for key in timestamp_path[:-1]:
        timestamp_parent = timestamp_parent.setdefault(key, {})
    timestamp_parent[timestamp_path[-1]] = timestamp

    if standalone:
        input_path = tmp_path / "tracked-variable.json"
        input_path.write_text(json.dumps(fact), encoding="utf-8")
        report = _cli_report(
            tmp_path, "--tracked-variables", str(input_path), conformant=conformant
        )
        assert [item["path"] for item in report["violations"]] == (
            [] if conformant else ["/".join(timestamp_path)]
        )
        return

    input_path = tmp_path / "facts.json"
    input_path.write_text(json.dumps(fact_set), encoding="utf-8")

    report = _cli_report(tmp_path, "--fact-set", str(input_path), conformant=conformant)
    assert report["violations"] == (
        []
        if conformant
        else [
            {
                "path": f"{input_path}:/facts/0/{'/'.join(timestamp_path)}",
                "message": "fact-set schema validation failed (format)",
            }
        ]
    )


@pytest.mark.usefixtures("cli_without_optional_format_providers")
@pytest.mark.parametrize("consumer", [False, True], ids=["standalone", "consumer"])
@pytest.mark.parametrize("date_field", ["as_of", "period_end"])
@pytest.mark.parametrize(
    ("calendar_date", "conformant"),
    [("2024-02-29", True), ("2023-02-29", False)],
    ids=["leap-day", "impossible-date"],
)
def test_cli_checks_tracked_variable_calendar_date(
    consumer: bool, date_field: str, calendar_date: str, conformant: bool, tmp_path: Path
) -> None:
    fixture = FIXTURES.parent / "upstream" / "doc-lineage" / "facts.json"
    fact = json.loads(fixture.read_text(encoding="utf-8"))["facts"][0]
    fact[date_field] = calendar_date
    input_path = tmp_path / "tracked-variable.json"
    input_path.write_text(json.dumps(fact), encoding="utf-8")

    if consumer:
        registry_path = tmp_path / "participants.json"
        participant = {
            "repo": "stranske/Manager-Mosaic",
            "role": "consumer",
            "status": "conformant",
            "ingests": ["tracked-variable/v1"],
        }
        registry_path.write_text(json.dumps({"participants": [participant]}), encoding="utf-8")
        report = _consumer_cli_report(
            input_path, tmp_path, conformant=conformant, registry_path=registry_path
        )
    else:
        report = _cli_report(
            tmp_path, "--tracked-variables", str(input_path), conformant=conformant
        )

    assert [item["path"] for item in report["violations"]] == ([] if conformant else [date_field])


@pytest.mark.parametrize("omit_as_reported_value", [False, True], ids=["explicit-null", "omitted"])
def test_fact_set_cli_distinguishes_null_and_omitted_as_reported_value(
    omit_as_reported_value: bool, tmp_path: Path
) -> None:
    fixture = FIXTURES.parent / "upstream" / "doc-lineage" / "facts.json"
    fact_set = json.loads(fixture.read_text(encoding="utf-8"))
    fact = fact_set["facts"][0]
    if omit_as_reported_value:
        del fact["as_reported_value"]
    else:
        fact["as_reported_value"] = None
    input_path = tmp_path / "facts.json"
    input_path.write_text(json.dumps(fact_set), encoding="utf-8")

    report = _cli_report(tmp_path, "--fact-set", str(input_path), conformant=omit_as_reported_value)
    assert [item["path"] for item in report["violations"]] == (
        [] if omit_as_reported_value else [f"{input_path}:/facts/0/as_reported_value"]
    )


@pytest.mark.parametrize(
    "defects",
    [(), ("page",), ("date",), ("supersedes",), ("page", "date", "supersedes")],
    ids=["valid", "page", "date", "supersedes", "combined"],
)
def test_package_and_standalone_identity_validation_agree(
    defects: tuple[str, ...], tmp_path: Path
) -> None:
    payload = _fixture("valid_evidence_object.json")
    payload["locator"] = {"page": 0}
    payload["document_ref"] = {
        "sha256": "a" * 64,
        "doc_key": "manager:demo/manager_letter/2024-02-29",
        "doc_type": "manager_letter",
        "page": 0,
        "text_basis": "native",
        "supersedes": "b" * 64,
        "supersession_evidence": {"mechanism": "owner_assertion", "detail": "Earlier bytes"},
    }
    if "page" in defects:
        payload["document_ref"]["page"] = 7
    if "date" in defects:
        payload["document_ref"]["doc_key"] = "manager:demo/manager_letter/2025-02-31"
    if "supersedes" in defects:
        payload["document_ref"]["supersedes"] = "a" * 64
    # Each defect must exercise the semantic checks rather than schema rejection.
    _validator().validate(payload)
    fixture = tmp_path / "identity.json"
    fixture.write_text(json.dumps(payload))
    report_path = tmp_path / "report.json"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/validate_run_contract.py"),
            "--evidence-objects",
            str(fixture),
            "--schema-dir",
            str(SCHEMAS),
            "--report-json",
            str(report_path),
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert result.returncode == (1 if defects else 0), result.stdout + result.stderr
    report = json.loads(report_path.read_text(encoding="utf-8"))
    cli_violations = [item["message"] for item in report["violations"]]
    assert len(cli_violations) == len(defects)
    assert sorted(validate_evidence_object(payload)) == sorted(cli_violations)
