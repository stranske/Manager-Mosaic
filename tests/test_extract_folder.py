"""Tests for manager folder extraction."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from manager_mosaic import extract_folder as extract_folder_module
from manager_mosaic.documents import WORKER_VERSION, find_pdfs, resolve_as_of
from manager_mosaic.extract_folder import extract_folder, main

REPO_ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = REPO_ROOT / "tests" / "fixtures" / "upstream"

RI_PDF = UPSTREAM / "doc-lineage-real-documents" / "source" / "bpea-ix-staff-memo.pdf"
NJ_PDF = UPSTREAM / "inv-man-intake-real-documents" / "source" / "nj-doi-2025-01-23-bpea-ix.pdf"
RI_SHA = "176555769998f0823e4e3cc7545d3f65a327cdfa0f8ab6abbecb19b300db1dc3"
NJ_SHA = "7b1a46c2df6ab3663296d3d5a8603f24418d80a037697328db5e927040b54cc3"
ENTITY_REF = "fund:bpea_private_equity_fund_ix"

EMPTY_PDF = b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/MediaBox[0 0 612 792]/Parent 2 0 R/Contents 4 0 R>>endobj
4 0 obj<</Length 0>>stream
endstream
endobj
xref
0 5
0000000000 65535 f
0000000009 00000 n
0000000058 00000 n
0000000115 00000 n
0000000206 00000 n
trailer<</Size 5/Root 1 0 R>>
startxref
265
%%EOF
"""


def _fee_values(facts_path: Path) -> list[float]:
    payload = json.loads(facts_path.read_text(encoding="utf-8"))
    facts = [
        fact for fact in payload["facts"] if fact.get("ontology_key") == "fees.management_fee_rate"
    ]
    facts.sort(key=lambda item: item.get("step", 0))
    return [fact["value"] for fact in facts]


def _write_fund_map(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "funds": [
                    {
                        "fund": "BPEA Private Equity Fund IX",
                        "match": ["bpea-ix", "bpea"],
                    }
                ]
            }
        )
        + "\n",
        encoding="utf-8",
    )


def test_real_memos_give_expected_statements(
    producers_installed: None,
    tmp_path: Path,
) -> None:
    del producers_installed
    manager_dir = tmp_path / "EQT"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26-bpea-ix.pdf")
    shutil.copy(NJ_PDF, manager_dir / "nj-doi-2025-01-23-bpea-ix.pdf")
    fund_map = tmp_path / "fund-map.json"
    _write_fund_map(fund_map)
    out_dir = tmp_path / "out"

    counts = extract_folder(manager_dir, out_dir, fund_map=json.loads(fund_map.read_text()))

    assert counts == {"documents": 2, "errors": 0, "no_text_layer": 0, "with_fee_facts": 2}
    ri_facts = out_dir / "documents" / RI_SHA / "dl" / "facts.json"
    nj_facts = out_dir / "documents" / NJ_SHA / "imi" / "facts.json"
    assert _fee_values(ri_facts) == [0.0155, 0.0135]
    assert _fee_values(nj_facts) == [0.017]

    for facts_path in (ri_facts, nj_facts):
        payload = json.loads(facts_path.read_text(encoding="utf-8"))
        for fact in payload["facts"]:
            if fact.get("ontology_key") == "fees.management_fee_rate":
                assert fact["entity_ref"] == ENTITY_REF

    for sha in (RI_SHA, NJ_SHA):
        result = json.loads(
            (out_dir / "documents" / sha / "result.json").read_text(encoding="utf-8")
        )
        producers = result["producers"]
        for key in ("dl", "imi"):
            record = producers[key]
            assert record["status"] == "ok", (sha, key, record)


def test_pdf_without_text_is_counted_not_dropped(
    producers_installed: None,
    tmp_path: Path,
) -> None:
    del producers_installed
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    (manager_dir / "blank.pdf").write_bytes(EMPTY_PDF)
    out_dir = tmp_path / "out"
    counts = extract_folder(manager_dir, out_dir)
    assert counts["no_text_layer"] == 1
    documents = json.loads((out_dir / "documents.json").read_text(encoding="utf-8"))
    assert documents[0]["status"] == "no_text_layer"
    doc_dir = out_dir / "documents" / documents[0]["sha256"]
    assert not (doc_dir / "dl").exists()
    assert not (doc_dir / "imi").exists()
    result = json.loads((doc_dir / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == "no_text_layer"
    assert result["as_of_basis"] == documents[0]["as_of_basis"]


def test_same_bytes_in_two_paths_count_once(
    producers_installed: None,
    tmp_path: Path,
) -> None:
    del producers_installed
    manager_dir = tmp_path / "Manager"
    (manager_dir / "a").mkdir(parents=True)
    (manager_dir / "b").mkdir(parents=True)
    shutil.copy(RI_PDF, manager_dir / "a" / "one.pdf")
    shutil.copy(RI_PDF, manager_dir / "b" / "two.pdf")
    out_dir = tmp_path / "out"
    counts = extract_folder(manager_dir, out_dir)
    assert counts["documents"] == 1
    records = json.loads((out_dir / "documents.json").read_text(encoding="utf-8"))
    assert len(records[0]["paths"]) == 2


def test_second_run_does_not_rerun_documents(
    producers_installed: None,
    tmp_path: Path,
) -> None:
    del producers_installed
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26.pdf")
    out_dir = tmp_path / "out"
    counts = extract_folder(manager_dir, out_dir)
    assert counts["errors"] == 0
    result_path = out_dir / "documents" / RI_SHA / "result.json"
    first_mtime = result_path.stat().st_mtime_ns
    extract_folder(manager_dir, out_dir)
    second_mtime = result_path.stat().st_mtime_ns
    assert first_mtime == second_mtime


def test_as_of_order_filename_then_year_folder_then_mtime(
    producers_installed: None,
    tmp_path: Path,
) -> None:
    del producers_installed
    root = tmp_path / "mgr"
    root.mkdir()
    by_name = root / "report-2024-06-15.pdf"
    by_name.write_bytes(b"%PDF-1.4 minimal")
    as_of, basis = resolve_as_of(by_name, by_name.relative_to(root))
    assert as_of == "2024-06-15"
    assert basis == "filename"

    compact_name = root / "report-20240615.pdf"
    compact_name.write_bytes(b"%PDF-1.4 minimal")
    as_of_compact, basis_compact = resolve_as_of(compact_name, compact_name.relative_to(root))
    assert as_of_compact == "2024-06-15"
    assert basis_compact == "filename"

    year_dir = root / "2020"
    year_dir.mkdir()
    year_pdf = year_dir / "memo.pdf"
    year_pdf.write_bytes(b"%PDF-1.4 minimal")
    as_of_year, basis_year = resolve_as_of(year_pdf, year_pdf.relative_to(root))
    assert as_of_year == "2020-12-31"
    assert basis_year == "year_folder"

    mtime_pdf = root / "undated.pdf"
    mtime_pdf.write_bytes(b"%PDF-1.4 minimal")
    fixed = datetime(2019, 3, 4, 12, 0, tzinfo=UTC).timestamp()
    mtime_pdf.touch()
    Path(mtime_pdf).chmod(0o644)
    import os

    os.utime(mtime_pdf, (fixed, fixed))
    as_of_mtime, basis_mtime = resolve_as_of(mtime_pdf, mtime_pdf.relative_to(root))
    assert as_of_mtime == "2019-03-04"
    assert basis_mtime == "file_mtime"


def _stub_worker_result(
    doc_dir: Path,
    *,
    sha256: str,
    entity_ref: str,
    as_of: str,
    as_of_basis: str,
) -> None:
    payload = {
        "sha256": sha256,
        "entity_ref": entity_ref,
        "as_of": as_of,
        "as_of_basis": as_of_basis,
        "status": "ok",
        "worker_version": WORKER_VERSION,
        "producers": {
            "dl": {"status": "ok", "fact_count": 0, "message": None},
            "imi": {"status": "ok", "fact_count": 0, "message": None},
        },
    }
    extract_folder_module._write_result_json(doc_dir / "result.json", payload)


def test_malformed_cached_result_is_rerun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo.pdf")
    out_dir = tmp_path / "out"
    doc_dir = out_dir / "documents" / RI_SHA
    doc_dir.mkdir(parents=True)
    (doc_dir / "result.json").write_text("{ incomplete", encoding="utf-8")

    scheduled: list[bool] = []

    def fake_run_worker(
        command: list[str],
        *,
        timeout_seconds: int,
    ) -> tuple[int, str, str]:
        del command, timeout_seconds
        scheduled.append(True)
        _stub_worker_result(
            doc_dir,
            sha256=RI_SHA,
            entity_ref="fund:manager",
            as_of="2025-02-26",
            as_of_basis="filename",
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", fake_run_worker)
    counts = extract_folder(manager_dir, out_dir)
    assert scheduled
    assert counts["documents"] == 1
    assert counts["errors"] == 0


def test_worker_crash_increments_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo.pdf")
    out_dir = tmp_path / "out"

    def crash_worker(
        command: list[str],
        *,
        timeout_seconds: int,
    ) -> tuple[int, str, str]:
        del command, timeout_seconds
        return 1, "worker stderr line", "worker stderr line"

    monkeypatch.setattr(extract_folder_module, "_run_worker", crash_worker)
    counts = extract_folder(manager_dir, out_dir)
    assert counts["errors"] == 1
    doc_dir = out_dir / "documents" / RI_SHA
    result = json.loads((doc_dir / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == "worker_crash"
    assert result["message"] == "worker stderr line"
    records = json.loads((out_dir / "documents.json").read_text(encoding="utf-8"))
    assert records[0]["status"] == "worker_crash"


def test_worker_timeout_increments_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo.pdf")
    out_dir = tmp_path / "out"

    def timeout_worker(
        command: list[str],
        *,
        timeout_seconds: int,
    ) -> tuple[int, str, str]:
        del command, timeout_seconds
        raise subprocess.TimeoutExpired(cmd=["worker"], timeout=1)

    monkeypatch.setattr(extract_folder_module, "_run_worker", timeout_worker)
    counts = extract_folder(manager_dir, out_dir, timeout_seconds=1)
    assert counts["errors"] == 1
    doc_dir = out_dir / "documents" / RI_SHA
    result = json.loads((doc_dir / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == "timeout"
    records = json.loads((out_dir / "documents.json").read_text(encoding="utf-8"))
    assert records[0]["status"] == "timeout"


def test_stale_worker_version_invalidates_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26.pdf")
    out_dir = tmp_path / "out"
    doc_dir = out_dir / "documents" / RI_SHA
    doc_dir.mkdir(parents=True)
    payload = {
        "sha256": RI_SHA,
        "entity_ref": "fund:bpea_private_equity_fund_ix",
        "as_of": "2025-02-26",
        "as_of_basis": "filename",
        "status": "ok",
        "worker_version": "0",
        "producers": {
            "dl": {"status": "ok", "fact_count": 0, "message": None},
            "imi": {"status": "ok", "fact_count": 0, "message": None},
        },
    }
    extract_folder_module._write_result_json(doc_dir / "result.json", payload)

    scheduled: list[bool] = []

    def fake_run_worker(
        command: list[str],
        *,
        timeout_seconds: int,
    ) -> tuple[int, str, str]:
        del command, timeout_seconds
        scheduled.append(True)
        _stub_worker_result(
            doc_dir,
            sha256=RI_SHA,
            entity_ref="fund:bpea_private_equity_fund_ix",
            as_of="2025-02-26",
            as_of_basis="filename",
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", fake_run_worker)
    extract_folder(manager_dir, out_dir)
    assert scheduled


def test_stale_entity_ref_invalidates_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26.pdf")
    out_dir = tmp_path / "out"
    doc_dir = out_dir / "documents" / RI_SHA
    doc_dir.mkdir(parents=True)
    _stub_worker_result(
        doc_dir,
        sha256=RI_SHA,
        entity_ref="fund:stale",
        as_of="2025-02-26",
        as_of_basis="filename",
    )

    scheduled: list[bool] = []

    def fake_run_worker(
        command: list[str],
        *,
        timeout_seconds: int,
    ) -> tuple[int, str, str]:
        del command, timeout_seconds
        scheduled.append(True)
        _stub_worker_result(
            doc_dir,
            sha256=RI_SHA,
            entity_ref="fund:manager",
            as_of="2025-02-26",
            as_of_basis="filename",
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", fake_run_worker)
    extract_folder(manager_dir, out_dir)
    assert scheduled


def test_hidden_parent_directories_are_skipped(tmp_path: Path) -> None:
    root = tmp_path / "mgr"
    hidden = root / ".archive"
    hidden.mkdir(parents=True)
    (hidden / "memo.pdf").write_bytes(b"%PDF-1.4 minimal")
    assert find_pdfs(root) == []


def test_empty_manager_folder_exits_2_with_empty_stdout(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    exit_code = main([str(empty), "--output", str(tmp_path / "out")])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert "no pdf" in captured.err.lower()


def test_main_prints_single_json_summary_line(
    producers_installed: None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del producers_installed
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26.pdf")
    out_dir = tmp_path / "out"
    exit_code = main([str(manager_dir), "--output", str(out_dir)])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert lines == [lines[0]]
    payload = json.loads(lines[0])
    assert payload == {
        "documents": 1,
        "errors": 0,
        "no_text_layer": 0,
        "with_fee_facts": 1,
    }


def test_missing_folder_exits_2_with_empty_stdout(
    producers_installed: None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del producers_installed
    missing = tmp_path / "missing"
    exit_code = main([str(missing), "--output", str(tmp_path / "out")])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
