"""Tests for the one-command manager folder run (``mosaic-run``)."""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import shutil
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

import manager_mosaic.run as run_module
from manager_mosaic.documents import WORKER_VERSION
from manager_mosaic.run import main

_RUNNER_MODULES = frozenset(module for _, module in run_module._RUNNER_IMPORTS)

REPO_ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = REPO_ROOT / "tests" / "fixtures" / "upstream"

RI_PDF = UPSTREAM / "doc-lineage-real-documents" / "source" / "bpea-ix-staff-memo.pdf"
NJ_PDF = UPSTREAM / "inv-man-intake-real-documents" / "source" / "nj-doi-2025-01-23-bpea-ix.pdf"
RI_SHA = "176555769998f0823e4e3cc7545d3f65a327cdfa0f8ab6abbecb19b300db1dc3"
NJ_SHA = "7b1a46c2df6ab3663296d3d5a8603f24418d80a037697328db5e927040b54cc3"
FUND_SLUG = "bpea_private_equity_fund_ix"


def _text_pdf(text: str) -> bytes:
    """Return a one-page PDF with a text layer holding ``text``."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/MediaBox[0 0 612 792]/Parent 2 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>/Contents 4 0 R>>",
        b"<</Length " + str(len(stream)).encode() + b">>stream\n" + stream + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    body = b"%PDF-1.4\n"
    offsets = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{number} 0 obj".encode() + obj + b"endobj\n"
    xref_at = len(body)
    body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        body += f"{offset:010d} 00000 n \n".encode()
    body += (
        f"trailer<</Size {len(objects) + 1}/Root 1 0 R>>\nstartxref\n{xref_at}\n%%EOF\n".encode()
    )
    return body


def _write_fund_map(path: Path, funds: list[tuple[str, list[str]]]) -> Path:
    payload = {"funds": [{"fund": name, "match": match} for name, match in funds]}
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return path


def _stdout_counts(capsys: pytest.CaptureFixture[str]) -> dict[str, int]:
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1, lines
    return json.loads(lines[0])


def test_two_real_memos_give_one_fund_page_with_links(
    producers_installed: None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del producers_installed
    manager_dir = tmp_path / "EQT"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26-bpea-ix.pdf")
    shutil.copy(NJ_PDF, manager_dir / "nj-doi-2025-01-23-bpea-ix.pdf")
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json", [("BPEA Private Equity Fund IX", ["bpea-ix", "bpea"])]
    )
    out_dir = tmp_path / "run"

    exit_code = main([str(manager_dir), "--output", str(out_dir), "--fund-map", str(fund_map)])

    assert exit_code == 0
    counts = _stdout_counts(capsys)
    assert counts["pages_written"] == 1
    pages = sorted(path.relative_to(out_dir).as_posix() for path in out_dir.rglob("*.html"))
    assert pages == [f"funds/{FUND_SLUG}/{FUND_SLUG}.html"]

    summary = json.loads(
        (out_dir / "funds" / FUND_SLUG / "summary.json").read_text(encoding="utf-8")
    )
    assert summary["importer_counts"]["groups"] == 1
    assert summary["importer_counts"]["discrepancies"] == 1
    assert summary["page"] == pages[0]
    assert sorted(summary["documents"]) == sorted([RI_SHA, NJ_SHA])

    html = (out_dir / pages[0]).read_text(encoding="utf-8")
    hrefs = set(re.findall(r'href="([^"]+)"', html))
    assert any(href.endswith(f"{RI_SHA}.pdf#page=3") for href in hrefs), hrefs
    hidden = {item["sha256"] for item in summary["statements_not_shown"]}
    if NJ_SHA not in hidden:
        assert any(href.endswith(f"{NJ_SHA}.pdf#page=4") for href in hrefs), hrefs

    run_summary = json.loads((out_dir / "run-summary.json").read_text(encoding="utf-8"))
    assert run_summary["pages_written"] == 1
    assert run_summary["fund_errors"] == []
    assert "schema_version" not in run_summary


def test_fund_without_fee_facts_gets_no_page_and_is_listed(
    producers_installed: None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del producers_installed
    manager_dir = tmp_path / "Quiet Partners"
    manager_dir.mkdir()
    (manager_dir / "letter-2025-03-31.pdf").write_bytes(
        _text_pdf("Quarterly letter to investors. The portfolio was unchanged this quarter.")
    )
    out_dir = tmp_path / "run"

    exit_code = main([str(manager_dir), "--output", str(out_dir)])

    assert exit_code == 0
    counts = _stdout_counts(capsys)
    assert counts["pages_written"] == 0
    assert list(out_dir.rglob("*.html")) == []
    run_summary = json.loads((out_dir / "run-summary.json").read_text(encoding="utf-8"))
    assert run_summary["funds_without_fee_facts"] == ["Quiet Partners"]
    assert run_summary["funds_with_fee_facts"] == 0


def test_importer_failure_for_one_fund_does_not_stop_the_next(
    producers_installed: None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del producers_installed
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26-alpha.pdf")
    shutil.copy(NJ_PDF, manager_dir / "nj-doi-2025-01-23-beta.pdf")
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json", [("Alpha Fund", ["alpha"]), ("Beta Fund", ["beta"])]
    )
    out_dir = tmp_path / "run"
    argv = [str(manager_dir), "--output", str(out_dir), "--fund-map", str(fund_map)]
    assert main(argv) == 0
    capsys.readouterr()

    # Alter every Alpha fact file so the importer rejects it; extraction is cached.
    for facts_path in (out_dir / "documents" / RI_SHA).glob("*/facts.json"):
        payload = json.loads(facts_path.read_text(encoding="utf-8"))
        payload["schema_version"] = "fact-set/v0"
        facts_path.write_text(json.dumps(payload), encoding="utf-8")

    exit_code = main(argv)

    assert exit_code == 1
    counts = _stdout_counts(capsys)
    assert counts["fund_errors"] == 1
    assert counts["pages_written"] == 1
    assert (out_dir / "funds" / "beta_fund" / "beta_fund.html").is_file()
    assert not (out_dir / "funds" / "alpha_fund" / "alpha_fund.html").exists()
    alpha = json.loads((out_dir / "funds" / "alpha_fund" / "summary.json").read_text())
    assert alpha["error"]["stage"] == "import"
    assert alpha["error"]["exit_code"] == 2
    assert "schema_version" in alpha["error"]["message"]
    run_summary = json.loads((out_dir / "run-summary.json").read_text(encoding="utf-8"))
    assert [error["fund"] for error in run_summary["fund_errors"]] == ["Alpha Fund"]


def _patch_import_module(
    monkeypatch: pytest.MonkeyPatch,
    *,
    blocked: frozenset[str],
) -> None:
    stub = ModuleType("producer_stub")
    original = importlib.import_module

    def import_module(name: str, package: str | None = None) -> ModuleType:
        del package
        if name in blocked:
            raise ImportError(f"simulated missing {name}")
        if name in _RUNNER_MODULES:
            return stub
        return original(name)

    monkeypatch.setattr(importlib, "import_module", import_module)


def test_mosaic_run_fails_fast_with_install_hint_when_runner_deps_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    contract = (REPO_ROOT / "docs" / "PRODUCT_CONTRACT.md").read_text(encoding="utf-8")
    for doc, label in ((readme, "README.md"), (contract, "docs/PRODUCT_CONTRACT.md")):
        assert "mosaic-run" in doc, label
        assert "runner-requirements.txt" in doc, label

    manager_dir = tmp_path / "manager"
    manager_dir.mkdir()
    (manager_dir / "memo.pdf").write_bytes(_text_pdf("Management fee 1.75% per annum."))
    out_dir = tmp_path / "run"

    _patch_import_module(monkeypatch, blocked=frozenset({"doc_lineage.ingest"}))
    exit_code = main([str(manager_dir), "--output", str(out_dir)])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "runner-requirements.txt" in captured.err
    assert "doc_lineage" in captured.err

    capsys.readouterr()
    _patch_import_module(monkeypatch, blocked=frozenset({"inv_man_intake.cli.ingest"}))
    exit_code = main([str(manager_dir), "--scan"])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "runner-requirements.txt" in captured.err
    assert "inv_man_intake" in captured.err

    capsys.readouterr()
    _patch_import_module(monkeypatch, blocked=frozenset({"deliverable_render.cli.render_html"}))
    exit_code = main([str(manager_dir), "--output", str(out_dir)])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "runner-requirements.txt" in captured.err
    assert "deliverable_render" in captured.err


def test_empty_folder_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    exit_code = main([str(empty), "--output", str(tmp_path / "run")])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert "no pdf" in captured.err.lower()


@pytest.fixture
def completed_two_fund_run(
    producers_installed: None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> tuple[list[str], Path]:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26-alpha.pdf")
    shutil.copy(NJ_PDF, manager_dir / "nj-doi-2025-01-23-beta.pdf")
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json", [("Alpha Fund", ["alpha"]), ("Beta Fund", ["beta"])]
    )
    out_dir = tmp_path / "run"
    argv = [str(manager_dir), "--output", str(out_dir), "--fund-map", str(fund_map)]
    assert main(argv) == 0
    assert _stdout_counts(capsys)["pages_written"] == 2
    return argv, out_dir


def test_corrupt_cached_facts_are_reported(
    completed_two_fund_run: tuple[list[str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    argv, out_dir = completed_two_fund_run
    (out_dir / "documents" / RI_SHA / "dl" / "facts.json").write_text("{", encoding="utf-8")

    assert main(argv) == 1
    assert _stdout_counts(capsys)["document_errors"] == 1
    summary = json.loads((out_dir / "run-summary.json").read_text())
    [error] = summary["document_errors"]
    assert error["sha256"] == RI_SHA
    assert error["stage"] == "read_facts"
    assert error["producer"] == "dl"
    assert summary["documents_without_fee_facts"] == []
    assert summary["funds_without_fee_facts"] == []
    assert (out_dir / "funds" / "beta_fund" / "beta_fund.html").is_file()


@pytest.mark.parametrize("status", ["error", "timeout", "worker_crash"])
def test_failed_extraction_is_reported_and_stale_facts_are_ignored(
    status: str,
    completed_two_fund_run: tuple[list[str], Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv, out_dir = completed_two_fund_run
    result_path = out_dir / "documents" / RI_SHA / "result.json"
    result = json.loads(result_path.read_text())
    result["status"] = status
    result_path.write_text(json.dumps(result), encoding="utf-8")

    assert main(argv) == 1
    captured = capsys.readouterr()
    assert f"memo-2025-02-26-alpha.pdf: {status}: {status}" in captured.err
    counts = json.loads(captured.out)
    assert counts["pages_written"] == 1
    assert counts["document_errors"] == 1
    summary = json.loads((out_dir / "run-summary.json").read_text())
    [error] = summary["document_errors"]
    assert error["sha256"] == RI_SHA
    assert error["paths"] == ["memo-2025-02-26-alpha.pdf"]
    assert error["stage"] == "extract"
    assert error["status"] == status
    assert summary["documents_without_fee_facts"] == []
    assert summary["funds_without_fee_facts"] == []
    assert not (out_dir / "funds" / "alpha_fund" / "alpha_fund.html").exists()
    assert (out_dir / "funds" / "beta_fund" / "beta_fund.html").is_file()


def test_unreadable_result_json_is_a_document_error(
    completed_two_fund_run: tuple[list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv, out_dir = completed_two_fund_run
    result_path = out_dir / "documents" / RI_SHA / "result.json"
    invalid_result = "{invalid"
    result_path.write_text(invalid_result, encoding="utf-8")
    with pytest.raises(json.JSONDecodeError) as decode_error:
        json.loads(invalid_result)

    def noop_extract_folder(*_: object, **__: object) -> dict[str, int]:
        return {"documents": 2, "no_text_layer": 0}

    monkeypatch.setattr(run_module, "extract_folder", noop_extract_folder)

    assert main(argv) == 1

    captured = capsys.readouterr()
    assert "memo-2025-02-26-alpha.pdf: read_facts:" in captured.err
    summary = json.loads((out_dir / "run-summary.json").read_text(encoding="utf-8"))
    assert summary["document_errors"]
    [read_error] = [row for row in summary["document_errors"] if row.get("stage") == "read_facts"]
    assert read_error["sha256"] == RI_SHA
    expected_message = f"invalid JSON in result.json ({decode_error.value})"
    assert read_error["message"] == expected_message
    assert expected_message in captured.err


_CORRUPT_RESULTS = {"non_object": b"[]", "invalid_json": b"{invalid", "invalid_utf8": b"{\xff}"}


@pytest.mark.parametrize("corrupt", _CORRUPT_RESULTS.values(), ids=_CORRUPT_RESULTS.keys())
def test_corrupt_cached_result_does_not_publish_old_fund_facts(
    corrupt: bytes,
    completed_two_fund_run: tuple[list[str], Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Facts cached for one fund must be re-extracted, not shown under a new fund's title."""
    argv, out_dir = completed_two_fund_run
    doc_dir = out_dir / "documents" / RI_SHA
    (doc_dir / "result.json").write_bytes(corrupt)
    _write_fund_map(
        tmp_path / "fund-map.json", [("Gamma Fund", ["alpha"]), ("Beta Fund", ["beta"])]
    )

    assert main(argv) == 0

    assert _stdout_counts(capsys)["pages_written"] == 2
    facts = [
        fact
        for facts_path in doc_dir.glob("*/facts.json")
        for fact in json.loads(facts_path.read_text(encoding="utf-8"))["facts"]
    ]
    assert {fact["entity_ref"] for fact in facts} == {"fund:gamma_fund"}
    result = json.loads((doc_dir / "result.json").read_text(encoding="utf-8"))
    assert result["entity_ref"] == "fund:gamma_fund"


@pytest.mark.parametrize("corrupt", _CORRUPT_RESULTS.values(), ids=_CORRUPT_RESULTS.keys())
def test_corrupt_result_json_withholds_only_its_own_document(
    corrupt: bytes,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A result that is unusable after extraction is reported and the other funds still render."""
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    out_dir = tmp_path / "run"
    documents = [
        (RI_SHA, "alpha", "dl", "doc-lineage-real-documents", "2025-02-26"),
        (NJ_SHA, "beta", "imi", "inv-man-intake-real-documents", "2025-01-23"),
    ]
    records = []
    for sha, fund, producer, fixture, as_of in documents:
        doc_dir = out_dir / "documents" / sha
        shutil.copytree(UPSTREAM / fixture, doc_dir / producer)
        (doc_dir / "result.json").write_text("{}", encoding="utf-8")
        records.append(
            {
                "sha256": sha,
                "paths": [f"{fund}.pdf"],
                "entity_ref": f"fund:{fund}_fund",
                "as_of": as_of,
                "status": "ok",
            }
        )
    (out_dir / "documents.json").write_text(json.dumps(records), encoding="utf-8")

    run_stage = run_module._run_stage

    def stub_renderer(command: list[str]) -> tuple[int, str, str]:
        if command[2] == "deliverable_render.cli.render_html":
            page = Path(command[command.index("--out") + 1])
            page.write_text(command[-1], encoding="utf-8")
            return 0, "", ""
        return run_stage(command)

    monkeypatch.setattr(
        run_module, "extract_folder", lambda *_, **__: {"documents": 2, "no_text_layer": 0}
    )
    monkeypatch.setattr(run_module, "_run_stage", stub_renderer)
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json", [("Alpha Fund", ["alpha"]), ("Beta Fund", ["beta"])]
    )
    argv = [str(manager_dir), "--output", str(out_dir), "--fund-map", str(fund_map)]
    summary_path = out_dir / "run-summary.json"
    alpha_page = out_dir / "funds" / "alpha_fund" / "alpha_fund.html"
    beta_page = out_dir / "funds" / "beta_fund" / "beta_fund.html"

    assert main(argv) == 0
    assert _stdout_counts(capsys)["pages_written"] == 2
    assert json.loads(summary_path.read_text(encoding="utf-8"))["pages_written"] == 2
    assert alpha_page.is_file()
    beta_page.unlink()

    (out_dir / "documents" / RI_SHA / "result.json").write_bytes(corrupt)

    assert main(argv) == 1
    assert _stdout_counts(capsys)["pages_written"] == 1
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["pages_written"] == 1
    [error] = summary["document_errors"]
    assert error["sha256"] == RI_SHA
    assert error["stage"] == "read_facts"
    assert "result.json" in error["message"]
    assert not alpha_page.exists()
    assert beta_page.read_text(encoding="utf-8") == "Beta Fund"


@pytest.mark.parametrize("failed_status", ["error", "entity_ref_mismatch"])
def test_one_producer_error_with_other_empty_facts_is_a_document_error(
    failed_status: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """When only one producer fails but the document status stays ok, mosaic-run must exit 1."""
    manager_dir = tmp_path / "Quiet Partners"
    manager_dir.mkdir()
    pdf_name = "letter-2025-03-31.pdf"
    (manager_dir / pdf_name).write_bytes(
        _text_pdf("Quarterly letter to investors. The portfolio was unchanged this quarter.")
    )
    out_dir = tmp_path / "run"
    sha = hashlib.sha256((manager_dir / pdf_name).read_bytes()).hexdigest()
    entity_ref = "fund:quiet_partners"
    dl_message = "dl parse error" if failed_status == "error" else None
    dl_producer_meta: dict[str, object] = {
        "status": failed_status,
        "fact_count": 1 if failed_status == "entity_ref_mismatch" else 0,
        "message": dl_message,
    }

    def fake_extract_folder(manager_path: Path, output_path: Path, **_: object) -> dict[str, int]:
        doc_dir = output_path / "documents" / sha
        imi_dir = doc_dir / "imi"
        imi_dir.mkdir(parents=True)
        (imi_dir / "facts.json").write_text(
            json.dumps(
                {
                    "schema_version": "fact-set/v1",
                    "producer": "stranske/Inv-Man-Intake",
                    "dictionary_version": "1",
                    "facts": [],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        dl_dir = doc_dir / "dl"
        dl_dir.mkdir(parents=True)
        (dl_dir / "facts.json").write_text(
            json.dumps(
                {
                    "schema_version": "fact-set/v1",
                    "producer": "stranske/Doc-Lineage",
                    "dictionary_version": "1",
                    "facts": [
                        {
                            "ontology_key": "fees.management_fee_rate",
                            "as_of": "2025-03-31",
                            "document_id": "letter",
                            "value": 0.02,
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        result = {
            "sha256": sha,
            "entity_ref": entity_ref,
            "as_of": "2025-03-31",
            "as_of_basis": "filename",
            "status": "ok",
            "worker_version": WORKER_VERSION,
            "producers": {
                "dl": dl_producer_meta,
                "imi": {"status": "ok", "fact_count": 0, "message": None},
            },
        }
        (doc_dir / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        records = [
            {
                "sha256": sha,
                "entity_ref": entity_ref,
                "paths": [pdf_name],
                "as_of": "2025-03-31",
                "as_of_basis": "filename",
                "fund_basis": "manager_folder",
                "status": "ok",
            }
        ]
        (output_path / "documents.json").write_text(
            json.dumps(records, indent=2) + "\n", encoding="utf-8"
        )
        return {"documents": len(records), "no_text_layer": 0}

    _patch_import_module(monkeypatch, blocked=frozenset())
    monkeypatch.setattr(run_module, "extract_folder", fake_extract_folder)

    exit_code = main([str(manager_dir), "--output", str(out_dir)])

    assert exit_code == 1
    captured = capsys.readouterr()
    if failed_status == "error":
        assert f"{pdf_name}: dl error: {dl_message}" in captured.err
        expected_message = dl_message
    else:
        assert f"{pdf_name}: dl entity_ref_mismatch:" in captured.err
        expected_message = f"fact entity_ref differs from expected {entity_ref}"
    counts = json.loads(captured.out)
    assert counts["document_errors"] == 1
    assert counts["pages_written"] == 0
    summary = json.loads((out_dir / "run-summary.json").read_text(encoding="utf-8"))
    assert summary["documents_without_fee_facts"] == []
    [error] = summary["document_errors"]
    assert error["sha256"] == sha
    assert error["paths"] == [pdf_name]
    assert error["producer"] == "dl"
    assert error["status"] == failed_status
    assert error["message"] == expected_message
    assert summary["funds_without_fee_facts"] == []
    fund_summary = json.loads(
        (out_dir / "funds" / "quiet_partners" / "summary.json").read_text(encoding="utf-8")
    )
    assert fund_summary["document_errors"] == summary["document_errors"]


def test_one_producer_error_with_surviving_fee_still_writes_page_and_exits_1(
    completed_two_fund_run: tuple[list[str], Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv, out_dir = completed_two_fund_run
    dl_message = "dl parse error"
    result_path = out_dir / "documents" / RI_SHA / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result.setdefault("producers", {})
    result["producers"]["dl"] = {"status": "error", "fact_count": 0, "message": dl_message}
    result["producers"]["imi"] = result["producers"].get(
        "imi", {"status": "ok", "fact_count": 1, "message": None}
    )
    result_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    exit_code = main(argv)

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "memo-2025-02-26-alpha.pdf: dl error: dl parse error" in captured.err
    counts = json.loads(captured.out)
    assert counts["document_errors"] == 1
    assert counts["pages_written"] == 2
    run_summary = json.loads((out_dir / "run-summary.json").read_text(encoding="utf-8"))
    [error] = run_summary["document_errors"]
    assert error["sha256"] == RI_SHA
    assert error["producer"] == "dl"
    assert error["message"] == dl_message
    assert run_summary["documents_without_fee_facts"] == []
    alpha_summary = json.loads(
        (out_dir / "funds" / "alpha_fund" / "summary.json").read_text(encoding="utf-8")
    )
    assert alpha_summary["page"] == "funds/alpha_fund/alpha_fund.html"
    assert alpha_summary["document_errors"] == [error]
    assert (out_dir / "funds" / "beta_fund" / "beta_fund.html").is_file()


def test_entity_ref_mismatch_on_one_producer_is_a_document_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "Quiet Partners"
    manager_dir.mkdir()
    pdf_name = "letter-2025-03-31.pdf"
    (manager_dir / pdf_name).write_bytes(
        _text_pdf("Quarterly letter to investors. The portfolio was unchanged this quarter.")
    )
    out_dir = tmp_path / "run"
    sha = hashlib.sha256((manager_dir / pdf_name).read_bytes()).hexdigest()
    entity_ref = "fund:quiet_partners"

    def fake_extract_folder(manager_path: Path, output_path: Path, **_: object) -> dict[str, int]:
        doc_dir = output_path / "documents" / sha
        imi_dir = doc_dir / "imi"
        imi_dir.mkdir(parents=True)
        (imi_dir / "facts.json").write_text(
            json.dumps(
                {
                    "schema_version": "fact-set/v1",
                    "producer": "stranske/Inv-Man-Intake",
                    "dictionary_version": "1",
                    "facts": [],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        result = {
            "sha256": sha,
            "entity_ref": entity_ref,
            "as_of": "2025-03-31",
            "as_of_basis": "filename",
            "status": "ok",
            "worker_version": WORKER_VERSION,
            "producers": {
                "dl": {"status": "entity_ref_mismatch", "fact_count": 1, "message": None},
                "imi": {"status": "ok", "fact_count": 0, "message": None},
            },
        }
        (doc_dir / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        records = [
            {
                "sha256": sha,
                "entity_ref": entity_ref,
                "paths": [pdf_name],
                "as_of": "2025-03-31",
                "as_of_basis": "filename",
                "fund_basis": "manager_folder",
                "status": "ok",
            }
        ]
        (output_path / "documents.json").write_text(
            json.dumps(records, indent=2) + "\n", encoding="utf-8"
        )
        return {"documents": len(records), "no_text_layer": 0}

    _patch_import_module(monkeypatch, blocked=frozenset())
    monkeypatch.setattr(run_module, "extract_folder", fake_extract_folder)

    exit_code = main([str(manager_dir), "--output", str(out_dir)])

    assert exit_code == 1
    captured = capsys.readouterr()
    counts = json.loads(captured.out)
    assert counts["document_errors"] == 1
    assert counts["documents_without_fee_facts"] == 0
    assert f"{pdf_name}: dl entity_ref_mismatch:" in captured.err
    summary = json.loads((out_dir / "run-summary.json").read_text(encoding="utf-8"))
    assert summary["documents_without_fee_facts"] == []
    [error] = summary["document_errors"]
    assert error["producer"] == "dl"
    assert error["status"] == "entity_ref_mismatch"
    assert error["message"] == f"fact entity_ref differs from expected {entity_ref}"
    fund_summary = json.loads(
        (out_dir / "funds" / "quiet_partners" / "summary.json").read_text(encoding="utf-8")
    )
    assert fund_summary["document_errors"] == [error]


def test_both_producers_succeed_leaves_summary_unchanged(
    producers_installed: None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del producers_installed
    manager_dir = tmp_path / "EQT"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26-bpea-ix.pdf")
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json", [("BPEA Private Equity Fund IX", ["bpea-ix", "bpea"])]
    )
    out_dir = tmp_path / "run"

    exit_code = main([str(manager_dir), "--output", str(out_dir), "--fund-map", str(fund_map)])

    assert exit_code == 0
    counts = _stdout_counts(capsys)
    assert counts["document_errors"] == 0
    run_summary = json.loads((out_dir / "run-summary.json").read_text(encoding="utf-8"))
    assert run_summary["document_errors"] == []
    fund_summary = json.loads(
        (out_dir / "funds" / FUND_SLUG / "summary.json").read_text(encoding="utf-8")
    )
    assert "document_errors" not in fund_summary
    assert fund_summary["page"] is not None


def test_no_fee_rerun_clears_previous_page_and_summary(
    completed_two_fund_run: tuple[list[str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    argv, out_dir = completed_two_fund_run
    (Path(argv[0]) / "memo-2025-02-26-alpha.pdf").write_bytes(
        _text_pdf("Quarterly letter to investors. The portfolio was unchanged this quarter.")
    )

    assert main(argv) == 0
    assert _stdout_counts(capsys)["pages_written"] == 1
    fund_dir = out_dir / "funds" / "alpha_fund"
    assert not (fund_dir / "alpha_fund.html").exists()
    fund_summary = json.loads((fund_dir / "summary.json").read_text())
    assert fund_summary["page"] is None
    assert fund_summary["importer_counts"] is None
    assert fund_summary["documents"] == []
    summary = json.loads((out_dir / "run-summary.json").read_text())
    assert len(summary["documents_without_fee_facts"]) == 1
    assert summary["documents_without_fee_facts"][0]["paths"] == ["memo-2025-02-26-alpha.pdf"]
    assert summary["funds_without_fee_facts"] == ["Alpha Fund"]


@pytest.mark.parametrize(("exit_code", "message"), [(2, "render failed"), (0, "no page written")])
def test_render_failure_for_one_fund_does_not_stop_the_next(
    exit_code: int,
    message: str,
    completed_two_fund_run: tuple[list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import manager_mosaic.run as run_module

    argv, out_dir = completed_two_fund_run
    run_stage = run_module._run_stage

    def fail_alpha_render(command: list[str]) -> tuple[int, str, str]:
        if "deliverable_render.cli.render_html" in command and command[-1] == "Alpha Fund":
            page = Path(command[command.index("--out") + 1])
            assert not page.exists()
            if exit_code:
                page.write_text("incomplete output", encoding="utf-8")
                script = (
                    "import sys\n"
                    "print('render started', file=sys.stderr)\n"
                    f"print({message!r}, file=sys.stderr)\n"
                    f"sys.exit({exit_code})\n"
                )
                return run_stage([command[0], "-c", script])
            return run_stage([command[0], "-c", "pass"])
        return run_stage(command)

    monkeypatch.setattr(run_module, "_run_stage", fail_alpha_render)

    assert main(argv) == 1
    counts = _stdout_counts(capsys)
    assert counts["pages_written"] == 1
    assert counts["fund_errors"] == 1
    fund_dir = out_dir / "funds" / "alpha_fund"
    assert not (fund_dir / "alpha_fund.html").exists()
    summary = json.loads((fund_dir / "summary.json").read_text())
    assert summary["page"] is None
    assert summary["error"] == {"stage": "render", "exit_code": exit_code, "message": message}
    run_summary = json.loads((out_dir / "run-summary.json").read_text())
    [error] = run_summary["fund_errors"]
    assert error == {
        "fund": "Alpha Fund",
        "entity_ref": "fund:alpha_fund",
        **summary["error"],
    }
    assert (out_dir / "funds" / "beta_fund" / "beta_fund.html").is_file()


def test_older_statement_of_a_producer_is_listed_as_not_shown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import manager_mosaic.run as run_module

    manager_dir = tmp_path / "Acme"
    manager_dir.mkdir()
    out_dir = tmp_path / "run"
    docs = [("a" * 64, "2025-01-01", "doc-old"), ("b" * 64, "2025-03-31", "doc-new")]

    def fake_extract_folder(manager_path: Path, output_path: Path, **_: object) -> dict[str, int]:
        records = []
        for sha, as_of, document_id in docs:
            run_dir = output_path / "documents" / sha / "dl"
            run_dir.mkdir(parents=True)
            fact = {
                "ontology_key": "fees.management_fee_rate",
                "as_of": as_of,
                "document_id": document_id,
            }
            payload = {"producer": "doc-lineage", "facts": [fact]}
            (run_dir / "facts.json").write_text(json.dumps(payload), encoding="utf-8")
            records.append(
                {
                    "sha256": sha,
                    "entity_ref": "fund:acme",
                    "paths": [f"{sha}.pdf"],
                    "as_of": as_of,
                    "status": "ok",
                }
            )
        (output_path / "documents.json").write_text(json.dumps(records), encoding="utf-8")
        return {"documents": len(records), "no_text_layer": 0}

    def fake_run_stage(command: list[str]) -> tuple[int, str, str]:
        if "manager_mosaic.importer" in command:
            return 0, json.dumps({"groups": 1, "discrepancies": 0}) + "\n", ""
        Path(command[command.index("--out") + 1]).write_text("<html></html>", encoding="utf-8")
        return 0, "", ""

    monkeypatch.setattr(run_module, "extract_folder", fake_extract_folder)
    monkeypatch.setattr(run_module, "_run_stage", fake_run_stage)

    exit_code = main([str(manager_dir), "--output", str(out_dir)])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out.strip())["pages_written"] == 1
    assert "Acme: 1 statement(s) with fee facts not shown" in captured.err
    summary = json.loads((out_dir / "funds" / "acme" / "summary.json").read_text())
    assert summary["fund"] == "Acme"
    assert summary["entity_ref"] == "fund:acme"
    assert summary["documents"] == ["a" * 64, "b" * 64]
    assert summary["producers"] == ["doc-lineage"]
    assert summary["importer_counts"] == {"groups": 1, "discrepancies": 0}
    assert summary["page"] == "funds/acme/acme.html"
    assert summary["statements_not_shown"] == [
        {
            "sha256": "a" * 64,
            "producer": "doc-lineage",
            "as_of": "2025-01-01",
            "shown_instead": "b" * 64,
        }
    ]


def test_same_as_of_disagreement_is_shown_not_hidden_like_the_importer() -> None:
    from manager_mosaic.run import _same_date_conflicts, _statements_not_shown

    statements = [
        {"sha256": "x", "producer": "p", "as_of": "2025-01-01", "document_id": "doc-b"},
        {"sha256": "y", "producer": "p", "as_of": "2025-01-01", "document_id": "doc-a"},
        {"sha256": "z", "producer": "q", "as_of": "2024-01-01", "document_id": "doc-c"},
    ]
    values = {"x": [0.02], "y": [0.015], "z": [0.01]}
    for statement in statements:
        statement["values"] = values[statement["sha256"]]

    assert _statements_not_shown(statements) == []
    assert _same_date_conflicts(statements) == [
        {"producer": "p", "as_of": "2025-01-01", "documents": ["x", "y"]}
    ]

    # Same-date statements that agree are one statement; the other copy is not shown.
    values["y"][:] = [0.02 + 1e-13]
    hidden = _statements_not_shown(statements)
    assert [(item["sha256"], item["shown_instead"]) for item in hidden] == [("y", "x")]
    assert _same_date_conflicts(statements) == []


def test_same_date_disagreement_is_listed_in_summary_and_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import manager_mosaic.run as run_module

    manager_dir = tmp_path / "Acme"
    manager_dir.mkdir()
    out_dir = tmp_path / "run"
    docs = [
        ("a" * 64, "2025-01-01", "doc-old", 0.02),
        ("b" * 64, "2025-03-31", "doc-b", 0.0175),
        ("c" * 64, "2025-03-31", "doc-c", 0.015),
    ]

    def fake_extract_folder(manager_path: Path, output_path: Path, **_: object) -> dict[str, int]:
        records = []
        for sha, as_of, document_id, value in docs:
            run_dir = output_path / "documents" / sha / "dl"
            run_dir.mkdir(parents=True)
            fact = {
                "ontology_key": "fees.management_fee_rate",
                "as_of": as_of,
                "document_id": document_id,
                "value": value,
            }
            payload = {"producer": "doc-lineage", "facts": [fact]}
            (run_dir / "facts.json").write_text(json.dumps(payload), encoding="utf-8")
            records.append(
                {
                    "sha256": sha,
                    "entity_ref": "fund:acme",
                    "paths": [f"{sha}.pdf"],
                    "as_of": as_of,
                    "status": "ok",
                }
            )
        (output_path / "documents.json").write_text(json.dumps(records), encoding="utf-8")
        return {"documents": len(records), "no_text_layer": 0}

    def fake_run_stage(command: list[str]) -> tuple[int, str, str]:
        if "manager_mosaic.importer" in command:
            return 0, json.dumps({"groups": 1, "discrepancies": 1}) + "\n", ""
        Path(command[command.index("--out") + 1]).write_text("<html></html>", encoding="utf-8")
        return 0, "", ""

    monkeypatch.setattr(run_module, "extract_folder", fake_extract_folder)
    monkeypatch.setattr(run_module, "_run_stage", fake_run_stage)

    exit_code = main([str(manager_dir), "--output", str(out_dir)])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert (
        "Acme: doc-lineage gave 2 conflicting fee statements dated 2025-03-31; "
        "all are shown as a discrepancy" in captured.err
    )
    summary = json.loads((out_dir / "funds" / "acme" / "summary.json").read_text())
    assert summary["same_date_conflicts"] == [
        {"producer": "doc-lineage", "as_of": "2025-03-31", "documents": ["b" * 64, "c" * 64]}
    ]
    assert summary["statements_not_shown"] == [
        {
            "sha256": "a" * 64,
            "producer": "doc-lineage",
            "as_of": "2025-01-01",
            "shown_instead": "c" * 64,
        }
    ]


def _apply_document_supersedes_to_payload(
    replacement_payload: dict[str, Any], old_payload: dict[str, Any]
) -> None:
    replacement = replacement_payload["facts"][0]
    replacement.pop("supersedes_variable_id", None)
    old_sha = str(old_payload["facts"][0]["document_id"]).removeprefix("document:")
    evidence = replacement["evidence"]
    evidence["document_ref"] = {
        "sha256": evidence["source_id"],
        "doc_key": f"manager:demo/internal_diligence_report/{replacement['as_of']}",
        "doc_type": "internal_diligence_report",
        "page": evidence["locator"]["page"],
        "text_basis": "native",
        "supersedes": old_sha,
        "supersession_evidence": {
            "mechanism": "owner_assertion",
            "detail": "Corrected staff memo supersedes prior NJ filing bytes.",
        },
    }


@pytest.mark.parametrize("linked", [True, False], ids=["replacement", "unlinked"])
def test_document_supersedes_beats_document_id_in_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: bool
) -> None:
    import manager_mosaic.run as run_module

    manager_dir = tmp_path / "EQT"
    manager_dir.mkdir()
    out_dir = tmp_path / "run"
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json", [("BPEA Private Equity Fund IX", ["bpea-ix"])]
    )
    as_of = "2025-01-23"
    producer = "stranske/Doc-Lineage"
    old_payload = json.loads((NJ_PDF.parents[1] / "facts.json").read_text(encoding="utf-8"))
    new_payload = json.loads((RI_PDF.parents[1] / "facts.json").read_text(encoding="utf-8"))
    if linked:
        _apply_document_supersedes_to_payload(new_payload, old_payload)
    else:
        replacement = new_payload["facts"][0]
        replacement.pop("supersedes_variable_id", None)
        evidence = replacement.get("evidence")
        if isinstance(evidence, dict):
            document_ref = evidence.get("document_ref")
            if isinstance(document_ref, dict):
                document_ref.pop("supersedes", None)
                document_ref.pop("supersession_evidence", None)
    assert new_payload["facts"][0]["document_id"] < old_payload["facts"][0]["document_id"]

    def fake_extract_folder(manager_path: Path, output_path: Path, **_: object) -> dict[str, int]:
        records = []
        for sha, pdf, payload in ((NJ_SHA, NJ_PDF, old_payload), (RI_SHA, RI_PDF, new_payload)):
            run_dir = output_path / "documents" / sha / "dl"
            (run_dir / "source").mkdir(parents=True)
            shutil.copy(pdf, run_dir / "source")
            payload = json.loads(json.dumps(payload))
            payload["producer"] = producer
            for fact in payload["facts"]:
                fact["as_of"] = as_of
            (run_dir / "facts.json").write_text(json.dumps(payload), encoding="utf-8")
            records.append(
                {
                    "sha256": sha,
                    "entity_ref": f"fund:{FUND_SLUG}",
                    "paths": [str(manager_path / pdf.name)],
                    "as_of": as_of,
                    "status": "ok",
                }
            )
        (output_path / "documents.json").write_text(json.dumps(records), encoding="utf-8")
        return {"documents": len(records), "no_text_layer": 0}

    run_stage = run_module._run_stage

    def render_stub(command: list[str]) -> tuple[int, str, str]:
        if command[2] == "deliverable_render.cli.render_html":
            Path(command[command.index("--out") + 1]).write_text("<html></html>", encoding="utf-8")
            return 0, "", ""
        return run_stage(command)

    monkeypatch.setattr(run_module, "extract_folder", fake_extract_folder)
    monkeypatch.setattr(run_module, "_run_stage", render_stub)

    assert main([str(manager_dir), "--output", str(out_dir), "--fund-map", str(fund_map)]) == 0

    fund_dir = out_dir / "funds" / FUND_SLUG
    summary = json.loads((fund_dir / "summary.json").read_text(encoding="utf-8"))
    records = (fund_dir / "mosaic" / "mosaic-records.jsonl").read_text(encoding="utf-8")
    facts = [
        record
        for record in map(json.loads, records.splitlines())
        if record["record_type"] == "fact"
    ]
    assert {(fact["document_id"], fact["status"]) for fact in facts} == {
        (f"document:{RI_SHA}", "asserted"),
        (f"document:{NJ_SHA}", "superseded" if linked else "asserted"),
    }
    if linked:
        assert summary["statements_not_shown"] == [
            {"sha256": NJ_SHA, "producer": producer, "as_of": as_of, "shown_instead": RI_SHA}
        ]
        assert summary["same_date_conflicts"] == []
    else:
        assert summary["statements_not_shown"] == []
        assert summary["same_date_conflicts"] == [
            {"producer": producer, "as_of": as_of, "documents": [RI_SHA, NJ_SHA]}
        ]


@pytest.mark.parametrize("linked", [True, False], ids=["replacement", "unlinked"])
def test_explicit_replacement_beats_document_id_in_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: bool
) -> None:
    import manager_mosaic.run as run_module

    manager_dir = tmp_path / "EQT"
    manager_dir.mkdir()
    out_dir = tmp_path / "run"
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json", [("BPEA Private Equity Fund IX", ["bpea-ix"])]
    )
    as_of = "2025-01-23"
    producer = "stranske/Doc-Lineage"
    old_payload = json.loads((NJ_PDF.parents[1] / "facts.json").read_text(encoding="utf-8"))
    new_payload = json.loads((RI_PDF.parents[1] / "facts.json").read_text(encoding="utf-8"))
    replacement = new_payload["facts"][0]
    if linked:
        replacement["supersedes_variable_id"] = old_payload["facts"][0]["variable_id"]
    else:
        replacement.pop("supersedes_variable_id", None)
    assert replacement["document_id"] < old_payload["facts"][0]["document_id"]

    def fake_extract_folder(manager_path: Path, output_path: Path, **_: object) -> dict[str, int]:
        records = []
        for sha, pdf, payload in ((NJ_SHA, NJ_PDF, old_payload), (RI_SHA, RI_PDF, new_payload)):
            run_dir = output_path / "documents" / sha / "dl"
            (run_dir / "source").mkdir(parents=True)
            shutil.copy(pdf, run_dir / "source")
            payload["producer"] = producer
            for fact in payload["facts"]:
                fact["as_of"] = as_of
            (run_dir / "facts.json").write_text(json.dumps(payload), encoding="utf-8")
            records.append(
                {
                    "sha256": sha,
                    "entity_ref": f"fund:{FUND_SLUG}",
                    "paths": [str(manager_path / pdf.name)],
                    "as_of": as_of,
                    "status": "ok",
                }
            )
        (output_path / "documents.json").write_text(json.dumps(records), encoding="utf-8")
        return {"documents": len(records), "no_text_layer": 0}

    run_stage = run_module._run_stage

    def render_stub(command: list[str]) -> tuple[int, str, str]:
        if command[2] == "deliverable_render.cli.render_html":
            Path(command[command.index("--out") + 1]).write_text("<html></html>", encoding="utf-8")
            return 0, "", ""
        return run_stage(command)

    monkeypatch.setattr(run_module, "extract_folder", fake_extract_folder)
    monkeypatch.setattr(run_module, "_run_stage", render_stub)

    assert main([str(manager_dir), "--output", str(out_dir), "--fund-map", str(fund_map)]) == 0

    fund_dir = out_dir / "funds" / FUND_SLUG
    summary = json.loads((fund_dir / "summary.json").read_text(encoding="utf-8"))
    records = (fund_dir / "mosaic" / "mosaic-records.jsonl").read_text(encoding="utf-8")
    facts = [
        record
        for record in map(json.loads, records.splitlines())
        if record["record_type"] == "fact"
    ]
    assert {(fact["document_id"], fact["status"]) for fact in facts} == {
        (f"document:{RI_SHA}", "asserted"),
        (f"document:{NJ_SHA}", "superseded" if linked else "asserted"),
    }
    if linked:
        assert summary["statements_not_shown"] == [
            {"sha256": NJ_SHA, "producer": producer, "as_of": as_of, "shown_instead": RI_SHA}
        ]
        assert summary["same_date_conflicts"] == []
    else:
        assert summary["statements_not_shown"] == []
        assert summary["same_date_conflicts"] == [
            {"producer": producer, "as_of": as_of, "documents": [RI_SHA, NJ_SHA]}
        ]


def _make_var_id(seed: str) -> str:
    return f"var:{hashlib.sha256(seed.encode('utf-8')).hexdigest()}"


def test_run_manager_supersedes_link_sets_shown_instead_via_collected_facts(
    producers_installed: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Hidden-statement summary uses facts collected in run_manager, not document_id alone."""
    del producers_installed
    manager_dir = tmp_path / "EQT"
    manager_dir.mkdir()
    out_dir = tmp_path / "run"
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json", [("BPEA Private Equity Fund IX", ["bpea-ix"])]
    )
    as_of = "2025-01-23"
    producer = "stranske/Doc-Lineage"
    old_payload = json.loads((NJ_PDF.parents[1] / "facts.json").read_text(encoding="utf-8"))
    new_payload = json.loads((RI_PDF.parents[1] / "facts.json").read_text(encoding="utf-8"))
    assert new_payload["facts"][0]["document_id"] < old_payload["facts"][0]["document_id"]

    def fake_extract_folder(manager_path: Path, output_path: Path, **_: object) -> dict[str, int]:
        records = []
        for sha, pdf, payload in ((NJ_SHA, NJ_PDF, old_payload), (RI_SHA, RI_PDF, new_payload)):
            run_dir = output_path / "documents" / sha / "dl"
            (run_dir / "source").mkdir(parents=True)
            shutil.copy(pdf, run_dir / "source")
            payload = json.loads(json.dumps(payload))
            payload["producer"] = producer
            if sha == RI_SHA:
                payload["facts"][0]["supersedes_variable_id"] = old_payload["facts"][0][
                    "variable_id"
                ]
            for fact in payload["facts"]:
                fact["as_of"] = as_of
            (run_dir / "facts.json").write_text(json.dumps(payload), encoding="utf-8")
            records.append(
                {
                    "sha256": sha,
                    "entity_ref": f"fund:{FUND_SLUG}",
                    "paths": [str(manager_path / pdf.name)],
                    "as_of": as_of,
                    "status": "ok",
                }
            )
        (output_path / "documents.json").write_text(json.dumps(records), encoding="utf-8")
        return {"documents": len(records), "no_text_layer": 0}

    run_stage = run_module._run_stage

    def render_stub(command: list[str]) -> tuple[int, str, str]:
        if command[2] == "deliverable_render.cli.render_html":
            Path(command[command.index("--out") + 1]).write_text("<html></html>", encoding="utf-8")
            return 0, "", ""
        return run_stage(command)

    monkeypatch.setattr(run_module, "extract_folder", fake_extract_folder)
    monkeypatch.setattr(run_module, "_run_stage", render_stub)

    assert main([str(manager_dir), "--output", str(out_dir), "--fund-map", str(fund_map)]) == 0
    summary = json.loads(
        (out_dir / "funds" / FUND_SLUG / "summary.json").read_text(encoding="utf-8")
    )
    # Without statement facts, document_id tie-break would show NJ_SHA instead of RI_SHA.
    assert summary["statements_not_shown"] == [
        {"sha256": NJ_SHA, "producer": producer, "as_of": as_of, "shown_instead": RI_SHA}
    ]
    assert _stdout_counts(capsys)["pages_written"] == 1


@pytest.mark.parametrize(
    "bad_variable_id",
    [pytest.param(None, id="missing"), pytest.param([], id="unhashable")],
)
def test_malformed_variable_id_with_supersedes_does_not_abort_manager_run(
    bad_variable_id: object,
    producers_installed: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del producers_installed
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26-alpha.pdf")
    shutil.copy(NJ_PDF, manager_dir / "nj-doi-2025-01-23-beta.pdf")
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json", [("Alpha Fund", ["alpha"]), ("Beta Fund", ["beta"])]
    )
    out_dir = tmp_path / "run"
    argv = [str(manager_dir), "--output", str(out_dir), "--fund-map", str(fund_map)]
    as_of = "2025-01-23"
    linked_var = _make_var_id("alpha-linked-target")
    replacement_var = _make_var_id("alpha-replacement")

    beta_template = json.loads((NJ_PDF.parents[1] / "facts.json").read_text(encoding="utf-8"))

    def fake_extract_folder(manager_path: Path, output_path: Path, **_: object) -> dict[str, int]:
        records = []
        alpha_specs = (
            ("c" * 64, "document:alpha-high", None),
            ("d" * 64, "document:alpha-low", replacement_var),
        )
        for sha, document_id, variable_id in alpha_specs:
            run_dir = output_path / "documents" / sha / "dl"
            run_dir.mkdir(parents=True)
            fact = {
                "ontology_key": "fees.management_fee_rate",
                "as_of": as_of,
                "document_id": document_id,
                "value": 0.02,
                "unit": "ratio_per_year",
            }
            if variable_id is not None:
                fact["variable_id"] = variable_id
                if variable_id == replacement_var:
                    fact["supersedes_variable_id"] = linked_var
            elif bad_variable_id is not None:
                fact["variable_id"] = bad_variable_id
            payload = {"producer": "doc-lineage", "schema_version": "fact-set/v1", "facts": [fact]}
            (run_dir / "facts.json").write_text(json.dumps(payload), encoding="utf-8")
            records.append(
                {
                    "sha256": sha,
                    "entity_ref": "fund:alpha_fund",
                    "paths": [f"{manager_path}/memo-2025-02-26-alpha.pdf"],
                    "as_of": as_of,
                    "status": "ok",
                }
            )

        beta_sha = NJ_SHA
        run_dir = output_path / "documents" / beta_sha / "dl"
        (run_dir / "source").mkdir(parents=True)
        shutil.copy(NJ_PDF, run_dir / "source")
        beta_payload = json.loads(json.dumps(beta_template))
        beta_payload["producer"] = beta_template["producer"]
        for fact in beta_payload["facts"]:
            fact["entity_ref"] = "fund:beta_fund"
            fact["as_of"] = as_of
        (run_dir / "facts.json").write_text(json.dumps(beta_payload), encoding="utf-8")
        records.append(
            {
                "sha256": beta_sha,
                "entity_ref": "fund:beta_fund",
                "paths": [f"{manager_path}/nj-doi-2025-01-23-beta.pdf"],
                "as_of": as_of,
                "status": "ok",
            }
        )
        (output_path / "documents.json").write_text(json.dumps(records), encoding="utf-8")
        return {"documents": len(records), "no_text_layer": 0}

    monkeypatch.setattr(run_module, "extract_folder", fake_extract_folder)

    assert main(argv) == 1
    counts = _stdout_counts(capsys)
    assert counts["fund_errors"] == 1
    assert counts["pages_written"] == 1
    assert (out_dir / "funds" / "beta_fund" / "beta_fund.html").is_file()
    assert not (out_dir / "funds" / "alpha_fund" / "alpha_fund.html").exists()
    alpha_summary = json.loads((out_dir / "funds" / "alpha_fund" / "summary.json").read_text())
    assert alpha_summary["error"]["stage"] == "import"
    assert (out_dir / "run-summary.json").is_file()
    run_summary = json.loads((out_dir / "run-summary.json").read_text())
    assert [error["fund"] for error in run_summary["fund_errors"]] == ["Alpha Fund"]
