"""Tests for manager folder extraction."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from manager_mosaic import extract_folder as extract_folder_module
from manager_mosaic.documents import (
    WORKER_VERSION,
    find_pdfs,
    resolve_as_of,
    sha256_file,
)
from manager_mosaic.extract_folder import extract_folder, main

REPO_ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = REPO_ROOT / "tests" / "fixtures" / "upstream"

RI_PDF = UPSTREAM / "doc-lineage-real-documents" / "source" / "bpea-ix-staff-memo.pdf"
NJ_PDF = UPSTREAM / "inv-man-intake-real-documents" / "source" / "nj-doi-2025-01-23-bpea-ix.pdf"
RI_SHA = "176555769998f0823e4e3cc7545d3f65a327cdfa0f8ab6abbecb19b300db1dc3"
NJ_SHA = "7b1a46c2df6ab3663296d3d5a8603f24418d80a037697328db5e927040b54cc3"
ENTITY_REF = "fund:bpea_private_equity_fund_ix"


def _text_pdf(text: str) -> bytes:
    return _multipage_text_pdf([text])


def _multipage_text_pdf(pages: list[str]) -> bytes:
    page_count = len(pages)
    font_obj_num = 3 + 2 * page_count
    kid_refs = " ".join(f"{3 + 2 * idx} 0 R" for idx in range(page_count))
    objects: list[bytes] = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        f"<</Type/Pages/Kids[{kid_refs}]/Count {page_count}>>".encode(),
    ]
    for idx, text in enumerate(pages):
        content_obj_num = 4 + 2 * idx
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
        objects.append(
            f"<</Type/Page/MediaBox[0 0 612 792]/Parent 2 0 R"
            f"/Resources<</Font<</F1 {font_obj_num} 0 R>>>>/Contents {content_obj_num} 0 R>>".encode()
        )
        objects.append(
            b"<</Length " + str(len(stream)).encode() + b">>stream\n" + stream + b"\nendstream"
        )
    objects.append(b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")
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


@pytest.mark.parametrize("cli", [False, True], ids=["api", "cli"])
def test_extract_folder_rejects_colliding_fund_names_before_running_workers(
    cli: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "Atlas"
    manager_dir.mkdir()
    (manager_dir / "atlas-a-1-2025-01-01.pdf").write_bytes(_text_pdf("Management fee 1.00%"))
    (manager_dir / "atlas-a.1-2025-01-01.pdf").write_bytes(_text_pdf("Management fee 2.00%"))
    fund_map = {
        "funds": [
            {"fund": "Atlas Fund A-1", "match": ["atlas-a-1"]},
            {"fund": "Atlas Fund A.1", "match": ["atlas-a.1"]},
        ]
    }
    out_dir = tmp_path / "out"

    def unexpected_worker(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        pytest.fail("Extraction started with an ambiguous fund map")

    monkeypatch.setattr(extract_folder_module, "_run_worker", unexpected_worker)

    if cli:
        fund_map_path = tmp_path / "fund-map.json"
        fund_map_path.write_text(json.dumps(fund_map), encoding="utf-8")
        assert (
            main([str(manager_dir), "--output", str(out_dir), "--fund-map", str(fund_map_path)])
            == 2
        )
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "'Atlas Fund A-1' and 'Atlas Fund A.1'" in captured.err
        assert "both resolve to fund:atlas_fund_a_1" in captured.err
    else:
        with pytest.raises(ValueError, match=r"both resolve to fund:atlas_fund_a_1"):
            extract_folder(manager_dir, out_dir, fund_map=fund_map)

    assert not out_dir.exists()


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


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Quarterly letter. As of 2021-03-15.", "2021-03-15"),
        ("Report Date: March 15, 2021", "2021-03-15"),
        ("As of 15 March 2021 summary", "2021-03-15"),
        ("As of 30 Sept 2021", "2021-09-30"),
        ("Report Date: Sept 30, 2021", "2021-09-30"),
        ("Report Date: Sept. 30, 2021", "2021-09-30"),
        ("Report Date: March 15, 2021\nPerformance as of 2020-12-31", "2021-03-15"),
        ("Performance as of 2020-12-31\nDate of Report: March 15, 2021", "2021-03-15"),
        ("Report Date: 2021-03-15\nDate of Report: March 15, 2021", "2021-03-15"),
        ("As of March 15, 2021\nPerformance as of 2020-12-31", None),
        ("Report Date: March 15, 2021\nDate of Report: 2021-06-30", None),
        ("Report Date: 2021-03-15\nReport Date: 2021-06-30\nAs of 2021-03-15", None),
        ("No labeled calendar date 2021-03-15 here", None),
        (
            "ERSRI: The Private Equity allocation as of December 31, 2024, is 17.1%.",
            None,
        ),
        (
            "The Private Equity allocation as of December 31, 2024 is 17.1%.",
            None,
        ),
        (
            "The allocation, as of December 31, 2024, is 17.1%.",
            None,
        ),
        (
            "As of December 31, 2024, the Private Equity allocation is 17.1%.",
            None,
        ),
        (
            "As of December 31, 2024 the Private Equity allocation is 17.1%.",
            None,
        ),
        (
            "The Private Equity allocation\nas of December 31, 2024 is 17.1%.",
            None,
        ),
        (
            "The Private Equity allocation\nas of December 31, 2024.",
            None,
        ),
        (
            "The Private Equity allocation (as of December 31, 2024) is 17.1%.",
            None,
        ),
        (
            "The Private Equity allocation is 17.1% (as of December 31, 2024).",
            None,
        ),
        (
            "Total Firm AUM: $28.4 billion (as of December 31, 2024)",
            None,
        ),
        (
            "The Private Equity allocation is 17.1% (as of December 31, 2024)\ncompared to target.",
            None,
        ),
        ("(as of February 26, 2025)", "2025-02-26"),
        (
            "The fund (As of December 31, 2024) has $12.5 billion in commitments.",
            None,
        ),
        (
            "BPEA IX (As of December 31, 2024), the Private Equity allocation is 17.1%.",
            None,
        ),
        (
            "The allocation [as of December 31, 2024] was 17.1%.",
            None,
        ),
        (
            "The fund (as of December 31, 2024 the allocation is 17.1%).",
            None,
        ),
        ("U.S. as of December 31, 2024", None),
        ("Allocation: as of December 31, 2024", None),
        ("Allocation:\nas of December 31, 2024", None),
        ("Staff Recommendation\nas of February 26, 2025", "2025-02-26"),
        ("Staff Recommendation\nas of 2025-02-26", "2025-02-26"),
        ("\u00a0\nas of February 26, 2025", "2025-02-26"),
        ("\u00a0\nas of 2025-02-26", "2025-02-26"),
        ("Staff Recommendation | As of February 26, 2025", "2025-02-26"),
        ("BPEA IX (As of February 26, 2025)", "2025-02-26"),
        ("BPEA IX (As of February 26, 2025) | Staff Recommendation", "2025-02-26"),
        ("BPEA IX [As of February 26, 2025]", "2025-02-26"),
        ("BPEA IX — As of 2025-02-26", "2025-02-26"),
        ("BPEA IX - As of 2025-02-26", "2025-02-26"),
        ("- As of 2025-02-26", "2025-02-26"),
        ("year-end-as of 2025-02-26", None),
        (
            "As of 2024-12-31\nThe allocation as of December 31, 2024, is 17.1%.",
            "2024-12-31",
        ),
    ],
)
def test_extract_printed_as_of_reads_labeled_dates(text: str, expected: str | None) -> None:
    from manager_mosaic.documents import extract_printed_as_of

    assert extract_printed_as_of(text) == expected


def test_bpea_staff_memo_ignores_mid_sentence_as_of_and_keeps_filename_date(
    producers_installed: None,
    tmp_path: Path,
) -> None:
    del producers_installed
    from manager_mosaic.documents import (
        extract_printed_as_of,
        recover_cover_text,
        resolve_as_of_for_document,
    )
    from manager_mosaic.importer import import_runs

    manager_dir = tmp_path / "EQT"
    manager_dir.mkdir()
    ri_copy = manager_dir / "memo-2025-02-26-bpea-ix.pdf"
    nj_copy = manager_dir / "nj-doi-2025-01-23-bpea-ix.pdf"
    shutil.copy(RI_PDF, ri_copy)
    shutil.copy(NJ_PDF, nj_copy)

    cover_text = recover_cover_text(ri_copy)
    assert cover_text is not None
    assert "allocation as of December 31, 2024" in cover_text
    assert extract_printed_as_of(cover_text) is None
    assert resolve_as_of_for_document(ri_copy, ri_copy.relative_to(manager_dir)) == (
        "2025-02-26",
        "filename",
    )
    assert resolve_as_of_for_document(nj_copy, nj_copy.relative_to(manager_dir)) == (
        "2025-01-23",
        "filename",
    )

    fund_map = tmp_path / "fund-map.json"
    _write_fund_map(fund_map)
    out_dir = tmp_path / "out"
    counts = extract_folder(manager_dir, out_dir, fund_map=json.loads(fund_map.read_text()))
    assert counts == {"documents": 2, "errors": 0, "no_text_layer": 0, "with_fee_facts": 2}

    records = {
        rec["sha256"]: rec
        for rec in json.loads((out_dir / "documents.json").read_text(encoding="utf-8"))
    }
    assert records[RI_SHA]["as_of"] == "2025-02-26"
    assert records[RI_SHA]["as_of_basis"] == "filename"
    assert records[NJ_SHA]["as_of"] == "2025-01-23"
    assert records[NJ_SHA]["as_of_basis"] == "filename"

    ri_result = json.loads(
        (out_dir / "documents" / RI_SHA / "result.json").read_text(encoding="utf-8")
    )
    assert ri_result["as_of"] == "2025-02-26"
    assert ri_result["as_of_basis"] == "filename"

    import_dir = tmp_path / "imported"
    import_runs(
        [
            out_dir / "documents" / RI_SHA / "dl",
            out_dir / "documents" / RI_SHA / "imi",
            out_dir / "documents" / NJ_SHA / "imi",
        ],
        import_dir,
    )
    imported_records = [
        json.loads(line)
        for line in (import_dir / "mosaic-records.jsonl").read_text(encoding="utf-8").splitlines()
        if line
    ]
    imi_facts = [
        rec
        for rec in imported_records
        if rec["record_type"] == "fact" and rec["producer"] == "stranske/Inv-Man-Intake"
    ]
    assert imi_facts
    asserted_imi = [fact for fact in imi_facts if fact["status"] == "asserted"]
    superseded_imi = [fact for fact in imi_facts if fact["status"] == "superseded"]
    assert [(fact["period"], fact["document_id"]) for fact in asserted_imi] == [
        ("as_of:2025-02-26", f"document:{RI_SHA}")
    ]
    assert [(fact["period"], fact["document_id"]) for fact in superseded_imi] == [
        ("as_of:2025-01-23", f"document:{NJ_SHA}")
    ]
    discrepancies = [rec for rec in imported_records if rec["record_type"] == "discrepancy"]
    assert len(discrepancies) == 1
    imi_statements = [
        stmt
        for stmt in discrepancies[0]["statements"]
        if stmt["producer"] == "stranske/Inv-Man-Intake"
    ]
    assert [(stmt["as_of"], stmt["values"]) for stmt in imi_statements] == [
        ("2025-02-26", [0.0155])
    ]


def test_bpea_staff_memo_invalidates_stale_v1_cover_date_cache(
    producers_installed: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del producers_installed
    from manager_mosaic.documents import COVER_DATE_RESOLVER_VERSION

    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26-bpea-ix.pdf")

    out_dir = tmp_path / "out"
    doc_dir = out_dir / "documents" / RI_SHA
    doc_dir.mkdir(parents=True)
    cache_path = out_dir / "documents" / ".mosaic-cover-date-cache.json"
    cache_path.write_text(
        json.dumps(
            {
                RI_SHA: {
                    "resolver_version": "1",
                    "printed_as_of": "2024-12-31",
                }
            }
        ),
        encoding="utf-8",
    )
    _stub_worker_result(
        doc_dir,
        sha256=RI_SHA,
        entity_ref="fund:manager",
        as_of="2024-12-31",
        as_of_basis="document_text",
    )

    seen_args: list[tuple[str, str]] = []

    def fake_run_worker(
        command: list[str],
        *,
        timeout_seconds: int,
    ) -> tuple[int, str, str]:
        del timeout_seconds
        as_of = command[command.index("--as-of") + 1]
        as_of_basis = command[command.index("--as-of-basis") + 1]
        seen_args.append((as_of, as_of_basis))
        _stub_worker_result(
            doc_dir,
            sha256=RI_SHA,
            entity_ref="fund:manager",
            as_of=as_of,
            as_of_basis=as_of_basis,
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", fake_run_worker)
    extract_folder(manager_dir, out_dir)

    assert seen_args == [("2025-02-26", "filename")]
    refreshed_cache = json.loads(cache_path.read_text(encoding="utf-8"))
    assert refreshed_cache[RI_SHA] == {
        "resolver_version": COVER_DATE_RESOLVER_VERSION,
        "printed_as_of": None,
    }
    records = json.loads((out_dir / "documents.json").read_text(encoding="utf-8"))
    assert records[0]["as_of"] == "2025-02-26"
    assert records[0]["as_of_basis"] == "filename"


def test_printed_document_date_beats_mtime_and_folder(
    producers_installed: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del producers_installed
    import os

    from manager_mosaic.documents import resolve_as_of_for_document

    manager_dir = tmp_path / "2098"
    manager_dir.mkdir()
    pdf_path = manager_dir / "report-2099-12-31.pdf"
    pdf_path.write_bytes(_text_pdf("Investor memo. As of 2021-03-15."))
    newer_mtime = datetime(2025, 6, 1, 12, 0, tzinfo=UTC).timestamp()
    os.utime(pdf_path, (newer_mtime, newer_mtime))

    rel = pdf_path.relative_to(manager_dir)
    assert resolve_as_of(pdf_path, rel) == ("2099-12-31", "filename")
    assert resolve_as_of_for_document(pdf_path, rel) == ("2021-03-15", "document_text")

    out_dir = tmp_path / "out"
    printed_sha = sha256_file(pdf_path)

    def stub_worker(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del timeout_seconds
        as_of = command[command.index("--as-of") + 1]
        as_of_basis = command[command.index("--as-of-basis") + 1]
        doc_dir = Path(command[command.index("--out") + 1])
        pdf_arg = Path(command[command.index("--pdf") + 1])
        _stub_worker_result(
            doc_dir,
            sha256=sha256_file(pdf_arg),
            entity_ref="fund:manager",
            as_of=as_of,
            as_of_basis=as_of_basis,
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", stub_worker)
    counts = extract_folder(manager_dir, out_dir)
    assert counts["documents"] == 1
    records = json.loads((out_dir / "documents.json").read_text(encoding="utf-8"))
    assert records[0]["sha256"] == printed_sha
    assert records[0]["as_of"] == "2021-03-15"
    assert records[0]["as_of_basis"] == "document_text"
    result = json.loads(
        (out_dir / "documents" / printed_sha / "result.json").read_text(encoding="utf-8")
    )
    assert result["as_of"] == "2021-03-15"
    assert result["as_of_basis"] == "document_text"

    undated = manager_dir / "plain.pdf"
    undated.write_bytes(_text_pdf("Fee schedule without any report date."))
    fixed = datetime(2019, 3, 4, 12, 0, tzinfo=UTC).timestamp()
    os.utime(undated, (fixed, fixed))
    out_two = tmp_path / "out-two"
    counts = extract_folder(manager_dir, out_two)
    undated_records = [
        item
        for item in json.loads((out_two / "documents.json").read_text(encoding="utf-8"))
        if "plain.pdf" in item["paths"][0]
    ]
    assert undated_records[0]["as_of"] == "2019-03-04"
    assert undated_records[0]["as_of_basis"] == "file_mtime"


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


def test_resolve_as_of_for_document_falls_back_when_cover_text_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Printed-date path is skipped; filename → year folder → mtime order unchanged."""
    import manager_mosaic.documents as documents_module
    from manager_mosaic.documents import resolve_as_of_for_document

    root = tmp_path / "mgr"
    root.mkdir()
    pdf = root / "report-2024-06-15.pdf"
    pdf.write_bytes(b"%PDF-1.4 minimal")
    rel = pdf.relative_to(root)
    monkeypatch.setattr(documents_module, "recover_cover_text", lambda _path: None)
    assert resolve_as_of_for_document(pdf, rel) == resolve_as_of(pdf, rel)


def test_cover_text_from_ingest_dir_limits_to_cover_pages(tmp_path: Path) -> None:
    from manager_mosaic.documents import cover_text_from_ingest_dir

    ingest_dir = tmp_path / "ingest"
    ingest_dir.mkdir()
    payload = {
        "segments": [
            {"page": 1, "order": 1, "text": "Quarterly letter. As of 2021-03-15."},
            {"page": 2, "order": 1, "text": "Table of contents"},
            {"page": 3, "order": 1, "text": "As of 2099-12-31 bogus"},
        ]
    }
    (ingest_dir / "segments.json").write_text(json.dumps(payload), encoding="utf-8")
    text = cover_text_from_ingest_dir(ingest_dir)
    assert "2021-03-15" in text
    assert "Table of contents" in text
    assert "2099-12-31" not in text


def test_cover_page_boundaries_and_mixed_format_conflict_fallback(
    producers_installed: None,
    tmp_path: Path,
) -> None:
    del producers_installed
    from manager_mosaic.documents import resolve_as_of_for_document

    root = tmp_path / "mgr"
    root.mkdir()

    page2_pdf = root / "report-2099-12-31.pdf"
    page2_pdf.write_bytes(
        _multipage_text_pdf(["Cover page", "Investor memo. As of 30 Sept 2021.", "Appendix"])
    )
    assert resolve_as_of_for_document(page2_pdf, page2_pdf.relative_to(root)) == (
        "2021-09-30",
        "document_text",
    )

    page3_only_pdf = root / "page3-2099-12-31.pdf"
    page3_only_pdf.write_bytes(
        _multipage_text_pdf(["Cover page", "Table of contents", "As of 2021-03-15"])
    )
    assert resolve_as_of_for_document(page3_only_pdf, page3_only_pdf.relative_to(root)) == (
        "2099-12-31",
        "filename",
    )

    conflict_pdf = root / "conflict-2099-12-31.pdf"
    conflict_pdf.write_bytes(_text_pdf("As of March 15, 2021. Performance as of 2020-12-31."))
    assert resolve_as_of_for_document(conflict_pdf, conflict_pdf.relative_to(root)) == (
        "2099-12-31",
        "filename",
    )


def test_worker_resolved_date_propagates_to_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import manager_mosaic.documents as documents_module

    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    pdf_path = manager_dir / "report-2099-12-31.pdf"
    pdf_path.write_bytes(_text_pdf("Undated cover"))
    doc_sha = sha256_file(pdf_path)

    monkeypatch.setattr(
        documents_module,
        "_recover_cover_text_with_status",
        lambda _path: (None, True),
    )

    def override_worker(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del timeout_seconds
        doc_dir = Path(command[command.index("--out") + 1])
        assert command[command.index("--as-of") + 1] == "2099-12-31"
        assert command[command.index("--as-of-basis") + 1] == "filename"
        _stub_worker_result(
            doc_dir,
            sha256=doc_sha,
            entity_ref="fund:manager",
            as_of="2020-06-30",
            as_of_basis="document_text",
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", override_worker)
    out_dir = tmp_path / "out"
    extract_folder(manager_dir, out_dir)

    records = json.loads((out_dir / "documents.json").read_text(encoding="utf-8"))
    assert records[0]["as_of"] == "2020-06-30"
    assert records[0]["as_of_basis"] == "document_text"


def test_cover_text_recovery_diagnoses_failures_without_warning_on_no_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging
    import sys
    from types import ModuleType

    from manager_mosaic.documents import (
        _recover_cover_text_with_status,
        cover_text_from_ingest_dir,
    )

    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 minimal")

    ingest_mod = ModuleType("doc_lineage.ingest")
    pkg_doc_lineage = ModuleType("doc_lineage")
    monkeypatch.setitem(sys.modules, "doc_lineage", pkg_doc_lineage)
    monkeypatch.setitem(sys.modules, "doc_lineage.ingest", ingest_mod)

    def no_text_ingest(
        pdf: Path,
        *,
        output_dir: Path,
        allow_docling: bool,
        ocr_enabled: bool,
    ) -> None:
        del pdf, output_dir, allow_docling, ocr_enabled
        raise ValueError("no text segments recovered from document")

    monkeypatch.setattr(ingest_mod, "ingest_document", no_text_ingest, raising=False)
    with caplog.at_level(logging.WARNING, logger="manager_mosaic.documents"):
        assert _recover_cover_text_with_status(pdf_path) == (None, True)
    assert not caplog.records

    def unexpected_value_error(
        pdf: Path,
        *,
        output_dir: Path,
        allow_docling: bool,
        ocr_enabled: bool,
    ) -> None:
        del pdf, output_dir, allow_docling, ocr_enabled
        raise ValueError("unexpected parser failure")

    monkeypatch.setattr(ingest_mod, "ingest_document", unexpected_value_error, raising=False)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="manager_mosaic.documents"):
        assert _recover_cover_text_with_status(pdf_path) == (None, False)
    assert any("unexpected parser failure" in rec.message for rec in caplog.records)

    corrupt_dir = tmp_path / "corrupt-ingest"
    corrupt_dir.mkdir()
    (corrupt_dir / "segments.json").write_text("{not json", encoding="utf-8")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="manager_mosaic.documents"):
        assert cover_text_from_ingest_dir(corrupt_dir) == ""
    assert any("failed to read cover segments" in rec.message for rec in caplog.records)


def test_cached_rerun_reuses_cover_date_evidence_and_retries_failed_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import sys
    from types import ModuleType

    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    printed_pdf = manager_dir / "printed-2099-12-31.pdf"
    printed_pdf.write_bytes(_text_pdf("Printed doc"))
    undated_pdf = manager_dir / "undated.pdf"
    undated_pdf.write_bytes(_text_pdf("Undated doc"))
    retry_pdf = manager_dir / "retry.pdf"
    retry_pdf.write_bytes(_text_pdf("Retry doc"))

    first_mtime = datetime(2020, 1, 15, 12, 0, tzinfo=UTC).timestamp()
    for pdf in (undated_pdf, retry_pdf):
        os.utime(pdf, (first_mtime, first_mtime))

    ingest_counts: dict[str, int] = {}
    retry_should_fail = {"value": True}

    def fake_ingest(
        pdf: Path,
        *,
        output_dir: Path,
        allow_docling: bool,
        ocr_enabled: bool,
    ) -> None:
        del allow_docling, ocr_enabled
        ingest_counts[pdf.name] = ingest_counts.get(pdf.name, 0) + 1
        output_dir.mkdir(parents=True, exist_ok=True)
        if pdf.name == "printed-2099-12-31.pdf":
            text = "Report Date: 30 Sept 2021"
        elif pdf.name == "undated.pdf":
            raise ValueError("no text segments recovered from document")
        elif retry_should_fail["value"]:
            raise RuntimeError("transient ingest crash")
        else:
            text = "As of 2022-05-01"
        payload = {"segments": [{"page": 1, "order": 1, "text": text}]}
        (output_dir / "segments.json").write_text(json.dumps(payload), encoding="utf-8")

    ingest_mod = ModuleType("doc_lineage.ingest")
    monkeypatch.setattr(ingest_mod, "ingest_document", fake_ingest, raising=False)
    pkg_doc_lineage = ModuleType("doc_lineage")
    monkeypatch.setitem(sys.modules, "doc_lineage", pkg_doc_lineage)
    monkeypatch.setitem(sys.modules, "doc_lineage.ingest", ingest_mod)

    worker_calls: list[str] = []

    def stub_worker(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del timeout_seconds
        pdf_arg = Path(command[command.index("--pdf") + 1])
        worker_calls.append(pdf_arg.name)
        _stub_worker_result(
            Path(command[command.index("--out") + 1]),
            sha256=sha256_file(pdf_arg),
            entity_ref=command[command.index("--entity-ref") + 1],
            as_of=command[command.index("--as-of") + 1],
            as_of_basis=command[command.index("--as-of-basis") + 1],
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", stub_worker)
    out_dir = tmp_path / "out"

    # Run 1: all three ingest once; retry_pdf fails recovery and falls back to file_mtime.
    extract_folder(manager_dir, out_dir)
    assert ingest_counts == {
        "printed-2099-12-31.pdf": 1,
        "undated.pdf": 1,
        "retry.pdf": 1,
    }
    assert sorted(worker_calls) == ["printed-2099-12-31.pdf", "retry.pdf", "undated.pdf"]

    # Run 2: cached rerun reuses printed and no-text evidence (0 new ingests for them),
    # retries failed recovery for retry.pdf, and invalidates its stale file_mtime cache.
    retry_should_fail["value"] = False
    worker_calls.clear()
    extract_folder(manager_dir, out_dir)
    assert ingest_counts == {
        "printed-2099-12-31.pdf": 1,
        "undated.pdf": 1,
        "retry.pdf": 2,
    }
    assert worker_calls == ["retry.pdf"]
    records = {
        rec["paths"][0]: rec
        for rec in json.loads((out_dir / "documents.json").read_text(encoding="utf-8"))
    }
    assert records["printed-2099-12-31.pdf"]["as_of"] == "2021-09-30"
    assert records["printed-2099-12-31.pdf"]["as_of_basis"] == "document_text"
    assert records["undated.pdf"]["as_of"] == "2020-01-15"
    assert records["undated.pdf"]["as_of_basis"] == "file_mtime"
    assert records["retry.pdf"]["as_of"] == "2022-05-01"
    assert records["retry.pdf"]["as_of_basis"] == "document_text"

    # Run 3: touch undated.pdf mtime -> still 0 new ingests, metadata fallback recomputes and reruns worker.
    second_mtime = datetime(2023, 7, 4, 12, 0, tzinfo=UTC).timestamp()
    os.utime(undated_pdf, (second_mtime, second_mtime))
    worker_calls.clear()
    extract_folder(manager_dir, out_dir)
    assert ingest_counts == {
        "printed-2099-12-31.pdf": 1,
        "undated.pdf": 1,
        "retry.pdf": 2,
    }
    assert worker_calls == ["undated.pdf"]
    records_after = {
        rec["paths"][0]: rec
        for rec in json.loads((out_dir / "documents.json").read_text(encoding="utf-8"))
    }
    assert records_after["undated.pdf"]["as_of"] == "2023-07-04"
    assert records_after["undated.pdf"]["as_of_basis"] == "file_mtime"

    # Run 4: stale resolver version invalidates cached cover-date evidence and re-ingests.
    cache_path = out_dir / "documents" / ".mosaic-cover-date-cache.json"
    cache_payload = json.loads(cache_path.read_text(encoding="utf-8"))
    printed_sha = sha256_file(printed_pdf)
    cache_payload[printed_sha]["resolver_version"] = "0"
    cache_path.write_text(json.dumps(cache_payload), encoding="utf-8")
    worker_calls.clear()
    extract_folder(manager_dir, out_dir)
    assert ingest_counts["printed-2099-12-31.pdf"] == 2
    assert worker_calls == []


def test_resolve_as_of_for_document_prefers_printed_cover_date(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import manager_mosaic.documents as documents_module
    from manager_mosaic.documents import resolve_as_of_for_document

    root = tmp_path / "mgr"
    root.mkdir()
    pdf = root / "report-2099-12-31.pdf"
    pdf.write_bytes(b"%PDF-1.4 minimal")
    rel = pdf.relative_to(root)
    monkeypatch.setattr(
        documents_module,
        "recover_cover_text",
        lambda _path: "Quarterly letter. As of 2021-03-15.",
    )
    assert resolve_as_of_for_document(pdf, rel) == ("2021-03-15", "document_text")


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


@pytest.mark.parametrize("cached_result", [b"{ incomplete", b"[]", b"{\xff}"])
def test_malformed_cached_result_is_rerun(
    cached_result: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo.pdf")
    out_dir = tmp_path / "out"
    doc_dir = out_dir / "documents" / RI_SHA
    cached_run = doc_dir / "dl"
    cached_run.mkdir(parents=True)
    shutil.copy(UPSTREAM / "doc-lineage-real-documents" / "facts.json", cached_run)
    (doc_dir / "result.json").write_bytes(cached_result)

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
        "entity_ref": "fund:manager",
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
        del timeout_seconds
        assert command[command.index("--as-of") + 1] == "2025-02-26"
        assert command[command.index("--as-of-basis") + 1] == "filename"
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
    assert scheduled == [True]

    scheduled.clear()
    extract_folder(manager_dir, out_dir)
    assert scheduled == []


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
        del timeout_seconds
        assert command[command.index("--as-of") + 1] == "2025-02-26"
        assert command[command.index("--as-of-basis") + 1] == "filename"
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
    assert scheduled == [True]

    scheduled.clear()
    extract_folder(manager_dir, out_dir)
    assert scheduled == []


def test_stale_cached_as_of_mtime_reruns_for_printed_document_date(
    producers_installed: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del producers_installed
    manager_dir = tmp_path / "2098"
    manager_dir.mkdir()
    pdf_path = manager_dir / "report-2099-12-31.pdf"
    pdf_path.write_bytes(_text_pdf("Investor memo. As of 2021-03-15."))
    out_dir = tmp_path / "out"
    doc_sha = sha256_file(pdf_path)
    doc_dir = out_dir / "documents" / doc_sha
    doc_dir.mkdir(parents=True)
    _stub_worker_result(
        doc_dir,
        sha256=doc_sha,
        entity_ref="fund:manager",
        as_of="2025-06-01",
        as_of_basis="file_mtime",
    )

    scheduled: list[bool] = []

    def fake_run_worker(
        command: list[str],
        *,
        timeout_seconds: int,
    ) -> tuple[int, str, str]:
        del timeout_seconds
        scheduled.append(True)
        as_of = command[command.index("--as-of") + 1]
        as_of_basis = command[command.index("--as-of-basis") + 1]
        assert as_of == "2021-03-15"
        assert as_of_basis == "document_text"
        _stub_worker_result(
            doc_dir,
            sha256=doc_sha,
            entity_ref="fund:manager",
            as_of=as_of,
            as_of_basis=as_of_basis,
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", fake_run_worker)
    extract_folder(manager_dir, out_dir)
    assert scheduled
    records = json.loads((out_dir / "documents.json").read_text(encoding="utf-8"))
    assert records[0]["as_of"] == "2021-03-15"
    assert records[0]["as_of_basis"] == "document_text"
    result = json.loads((doc_dir / "result.json").read_text(encoding="utf-8"))
    assert result["as_of_basis"] == "document_text"


def test_stale_as_of_basis_invalidates_cache(
    producers_installed: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del producers_installed
    manager_dir = tmp_path / "2098"
    manager_dir.mkdir()
    pdf_path = manager_dir / "report-2099-12-31.pdf"
    pdf_path.write_bytes(_text_pdf("Investor memo. As of 2021-03-15."))
    out_dir = tmp_path / "out"
    doc_sha = sha256_file(pdf_path)
    doc_dir = out_dir / "documents" / doc_sha
    doc_dir.mkdir(parents=True)
    _stub_worker_result(
        doc_dir,
        sha256=doc_sha,
        entity_ref="fund:manager",
        as_of="2021-03-15",
        as_of_basis="file_mtime",
    )

    scheduled: list[bool] = []

    def fake_run_worker(
        command: list[str],
        *,
        timeout_seconds: int,
    ) -> tuple[int, str, str]:
        del timeout_seconds
        scheduled.append(True)
        as_of = command[command.index("--as-of") + 1]
        as_of_basis = command[command.index("--as-of-basis") + 1]
        _stub_worker_result(
            doc_dir,
            sha256=doc_sha,
            entity_ref="fund:manager",
            as_of=as_of,
            as_of_basis=as_of_basis,
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", fake_run_worker)
    extract_folder(manager_dir, out_dir)
    assert scheduled
    result = json.loads((doc_dir / "result.json").read_text(encoding="utf-8"))
    assert result["as_of_basis"] == "document_text"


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
