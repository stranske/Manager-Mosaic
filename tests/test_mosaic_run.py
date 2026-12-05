"""Tests for the one-command manager folder run (``mosaic-run``)."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from manager_mosaic.run import main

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


def test_empty_folder_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    exit_code = main([str(empty), "--output", str(tmp_path / "run")])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert "no pdf" in captured.err.lower()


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
                {"sha256": sha, "entity_ref": "fund:acme", "paths": [f"{sha}.pdf"], "as_of": as_of}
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


def test_same_as_of_is_ordered_by_document_id_like_the_importer() -> None:
    from manager_mosaic.run import _statements_not_shown

    statements = [
        {"sha256": "x", "producer": "p", "as_of": "2025-01-01", "document_id": "doc-b"},
        {"sha256": "y", "producer": "p", "as_of": "2025-01-01", "document_id": "doc-a"},
        {"sha256": "z", "producer": "q", "as_of": "2024-01-01", "document_id": "doc-c"},
    ]

    hidden = _statements_not_shown(statements)

    assert [(item["sha256"], item["shown_instead"]) for item in hidden] == [("y", "x")]
