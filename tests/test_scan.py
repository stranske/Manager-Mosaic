"""Tests for ``mosaic-run --scan`` and ``manager_mosaic.scan``."""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from manager_mosaic import extract_folder as extract_folder_module
from manager_mosaic import run as run_module
from manager_mosaic import scan
from manager_mosaic.documents import WORKER_VERSION, group_by_content
from manager_mosaic.run import main

REPO_ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = REPO_ROOT / "tests" / "fixtures" / "upstream"

RI_DIR = UPSTREAM / "doc-lineage-real-documents"
NJ_DIR = UPSTREAM / "inv-man-intake-real-documents"
RI_PDF = RI_DIR / "source" / "bpea-ix-staff-memo.pdf"
NJ_PDF = NJ_DIR / "source" / "nj-doi-2025-01-23-bpea-ix.pdf"
RI_SHA = "176555769998f0823e4e3cc7545d3f65a327cdfa0f8ab6abbecb19b300db1dc3"
NJ_SHA = "7b1a46c2df6ab3663296d3d5a8603f24418d80a037697328db5e927040b54cc3"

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


def _text_pdf(text: str) -> bytes:
    """Return a minimal valid one-page PDF with a text layer."""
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


def _write_valid_fact_set(
    run_dir: Path,
    *,
    pdf_path: Path,
    producer: str,
    entity_ref: str,
    as_of: str,
    values: list[float],
    reverse_fact_order: bool = False,
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    source_dir = run_dir / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    copied_pdf = source_dir / pdf_path.name
    shutil.copy2(pdf_path, copied_pdf)
    sha256 = hashlib.sha256(copied_pdf.read_bytes()).hexdigest()

    facts: list[dict[str, Any]] = []
    for idx, value in enumerate(values):
        var_id = f"var:{sha256[:12]}_{producer}_{idx}"
        fact: dict[str, Any] = {
            "schema_version": "tracked-variable/v1",
            "variable_id": var_id,
            "ontology_key": "fees.management_fee_rate",
            "entity_ref": entity_ref,
            "document_id": f"document:{sha256}",
            "value": value,
            "unit": "ratio_per_year",
            "as_of": as_of,
            "evidence": {
                "schema_version": "evidence-object/v1",
                "evidence_id": f"ev:{sha256[:12]}_{idx}",
                "fact_ref": var_id,
                "source_id": sha256,
                "method": "text",
                "locator": {"page": 0},
                "excerpt": f"Management fee {value * 100:.2f}%",
            },
        }
        if len(values) > 1:
            fact["step"] = idx
            fact["step_label"] = f"step {idx}"
        facts.append(fact)

    if reverse_fact_order:
        facts.reverse()

    payload = {
        "schema_version": "fact-set/v1",
        "producer": producer,
        "dictionary_version": "1",
        "facts": facts,
    }
    (run_dir / "facts.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _install_fake_worker(
    monkeypatch: pytest.MonkeyPatch,
    values_by_pdf: dict[str, list[float]],
    *,
    no_text_names: set[str] | None = None,
    pdf_root: Path | None = None,
) -> None:
    """Stub ``extract_folder._run_worker`` while exercising real discovery, hashing, and validation."""
    no_text = no_text_names or set()

    def fake_run_worker(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del timeout_seconds
        pdf_path = Path(command[command.index("--pdf") + 1])
        doc_dir = Path(command[command.index("--out") + 1])
        entity_ref = command[command.index("--entity-ref") + 1]
        as_of = command[command.index("--as-of") + 1]
        as_of_basis = command[command.index("--as-of-basis") + 1]
        sha256 = hashlib.sha256(pdf_path.read_bytes()).hexdigest()

        if pdf_path.name in no_text:
            result: dict[str, Any] = {
                "sha256": sha256,
                "entity_ref": entity_ref,
                "as_of": as_of,
                "as_of_basis": as_of_basis,
                "status": "no_text_layer",
                "worker_version": WORKER_VERSION,
                "producers": {},
            }
            extract_folder_module._write_result_json(doc_dir / "result.json", result)
            return 0, "", ""

        pdf_key = pdf_path.relative_to(pdf_root).as_posix() if pdf_root else pdf_path.name
        fee_values = values_by_pdf.get(pdf_key, [])
        _write_valid_fact_set(
            doc_dir / "dl",
            pdf_path=pdf_path,
            producer="stranske/Doc-Lineage",
            entity_ref=entity_ref,
            as_of=as_of,
            values=fee_values,
        )
        _write_valid_fact_set(
            doc_dir / "imi",
            pdf_path=pdf_path,
            producer="stranske/Inv-Man-Intake",
            entity_ref=entity_ref,
            as_of=as_of,
            values=[],
        )
        result = {
            "sha256": sha256,
            "entity_ref": entity_ref,
            "as_of": as_of,
            "as_of_basis": as_of_basis,
            "status": "ok",
            "worker_version": WORKER_VERSION,
            "producers": {
                "dl": {"status": "ok", "fact_count": len(fee_values), "message": None},
                "imi": {"status": "ok", "fact_count": 0, "message": None},
            },
        }
        extract_folder_module._write_result_json(doc_dir / "result.json", result)
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", fake_run_worker)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_scan_line_for_real_memo_pair(
    producers_installed: None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del producers_installed
    manager_dir = tmp_path / "EQT"
    manager_dir.mkdir()
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26-bpea-ix.pdf")
    shutil.copy(NJ_PDF, manager_dir / "nj-doi-2025-01-23-bpea-ix.pdf")
    (manager_dir / "blank.pdf").write_bytes(EMPTY_PDF)
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json",
        [("BPEA Private Equity Fund IX", ["bpea-ix", "bpea"])],
    )
    out_dir = tmp_path / "scan-run"

    exit_code = main(
        ["--scan", str(manager_dir), "--output", str(out_dir), "--fund-map", str(fund_map)]
    )

    assert exit_code == 0
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert lines == [
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 3; "
        "skipped without a text layer: 1"
    ]
    assert (out_dir / "scan-detail.csv").is_file()
    assert (out_dir / "scan-errors.csv").is_file()
    assert not (out_dir / "funds").exists()


@pytest.mark.parametrize("layout", ["manager", "tree", "multi-manager-tree"])
@pytest.mark.parametrize("reuse_output", [False, True], ids=["fresh", "cached"])
@pytest.mark.parametrize(
    ("first_path", "second_path"),
    [
        ("atlas-a-1-2025-01-01.pdf", "atlas-a.1-2025-01-01.pdf"),
        ("atlas-a-1/memo-2025-01-01.pdf", "atlas-a.1/memo-2025-01-01.pdf"),
    ],
    ids=["filename-fragments", "subfolder-fragments"],
)
def test_scan_rejects_fund_map_slug_collision(
    layout: str,
    reuse_output: bool,
    first_path: str,
    second_path: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tree_root = tmp_path / "managers"
    manager_dir = tree_root / "Atlas"
    second_manager_dir = (
        tree_root / "Other Manager" if layout == "multi-manager-tree" else manager_dir
    )
    first_pdf = manager_dir / first_path
    second_pdf = second_manager_dir / second_path
    for pdf in (first_pdf, second_pdf):
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(_text_pdf(pdf.relative_to(tree_root).as_posix()))
    monkeypatch.setattr(run_module, "_runner_preflight_message", lambda: None)
    _install_fake_worker(
        monkeypatch,
        {
            first_pdf.relative_to(tree_root).as_posix(): [0.01],
            second_pdf.relative_to(tree_root).as_posix(): [0.02],
        },
        pdf_root=tree_root,
    )
    fund_map = tmp_path / "fund-map.json"
    out_dir = tmp_path / "scan-run"
    detail_path = out_dir / "scan-detail.csv"
    target_args = [str(manager_dir)] if layout == "manager" else ["--tree", str(tree_root)]
    scan_args = ["--scan", *target_args, "--output", str(out_dir), "--fund-map", str(fund_map)]
    valid_funds = [
        ("Atlas Fund A-1", ["atlas-a-1"]),
        ("Atlas Fund A.1 Offshore", ["atlas-a.1"]),
    ]
    if reuse_output:
        # Two entries with the exact same name may intentionally identify one fund.
        _write_fund_map(
            fund_map,
            [("Atlas Fund A-1", ["atlas-a-1"]), ("Atlas Fund A-1", ["atlas-a.1"])],
        )
        assert main(scan_args) == 0
        assert "of those disagreeing: 1;" in capsys.readouterr().out
        previous_rows = _read_csv(detail_path)

    _write_fund_map(
        fund_map,
        [("Atlas Fund A-1", ["atlas-a-1"]), ("Atlas Fund A.1", ["atlas-a.1"])],
    )
    exit_code = main(scan_args)

    captured = capsys.readouterr()
    assert captured.out == ""
    assert exit_code == 2
    assert "Atlas Fund A-1" in captured.err
    assert "Atlas Fund A.1" in captured.err
    assert "fund:atlas_fund_a_1" in captured.err
    if reuse_output:
        assert _read_csv(detail_path) == previous_rows
    else:
        assert not out_dir.exists()

    _write_fund_map(fund_map, valid_funds)
    assert main(scan_args) == 0

    assert capsys.readouterr().out.splitlines() == [
        "funds with a management fee stated in two or more documents: 0; "
        "of those disagreeing: 0; PDFs scanned: 2; skipped without a text layer: 0"
    ]
    rows = _read_csv(detail_path)
    assert {row["entity_ref"]: row["values"] for row in rows} == {
        "fund:atlas_fund_a_1": "[0.01]",
        "fund:atlas_fund_a_1_offshore": "[0.02]",
    }


@pytest.mark.parametrize("tree", [False, True], ids=["manager", "tree"])
@pytest.mark.parametrize("reuse_output", [False, True], ids=["fresh", "cached"])
def test_scan_keeps_unmatched_pdfs_out_of_fund_comparisons(
    tree: bool,
    reuse_output: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "managers" / "Atlas Fund A"
    manager_dir.mkdir(parents=True)
    fees = {
        "atlas-a-memo-2025-01-01.pdf": [0.01],
        "atlas-a-report-2025-01-01.pdf": [0.01],
        "atlas-b-memo-2025-01-01.pdf": [0.02],
        "letter-2025-01-01.pdf": [0.015],
        "update-2025-01-01.pdf": [0.02],
    }
    for filename in fees:
        (manager_dir / filename).write_bytes(_text_pdf(filename))
    monkeypatch.setattr(run_module, "_runner_preflight_message", lambda: None)
    _install_fake_worker(monkeypatch, fees)
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json",
        [("Atlas Fund A", ["atlas-a-"]), ("Atlas Fund B", ["atlas-b-"])],
    )
    out_dir = tmp_path / "scan-run"
    target_args = ["--tree", str(manager_dir.parent)] if tree else [str(manager_dir)]
    scan_args = ["--scan", *target_args, "--output", str(out_dir)]
    if reuse_output:
        # Populate the cache with manager-wide identities before applying the map.
        assert main(scan_args) == 0
        assert "of those disagreeing: 1;" in capsys.readouterr().out

    mapped_scan_args = [*scan_args, "--fund-map", str(fund_map)]
    assert main(mapped_scan_args) == 0

    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 0; PDFs scanned: 5; skipped without a text layer: 0"
    ]
    assert "2 PDFs did not match the fund map" in captured.err
    rows = _read_csv(out_dir / "scan-detail.csv")
    unmapped = [row for row in rows if row["fund_basis"] == "unmapped"]
    path_prefix = Path(manager_dir.name) if tree else Path()
    assert {Path(row["paths"]): row["values"] for row in unmapped} == {
        path_prefix / "letter-2025-01-01.pdf": "[0.015]",
        path_prefix / "update-2025-01-01.pdf": "[0.02]",
    }
    assert len({row["entity_ref"] for row in unmapped}) == 2
    assert {row["entity_ref"] for row in rows if row["fund_basis"] == "fund_map"} == {
        "fund:atlas_fund_a",
        "fund:atlas_fund_b",
    }

    _write_fund_map(
        fund_map,
        [
            ("Atlas Fund A", ["atlas-a-", "letter-2025-01-01.pdf"]),
            ("Atlas Fund B", ["atlas-b-", "update-2025-01-01.pdf"]),
        ],
    )
    assert main(mapped_scan_args) == 0

    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 2; "
        "of those disagreeing: 1; PDFs scanned: 5; skipped without a text layer: 0"
    ]
    assert "did not match the fund map" not in captured.err
    rows = _read_csv(out_dir / "scan-detail.csv")
    assert {row["fund_basis"] for row in rows} == {"fund_map"}
    assert {Path(row["paths"]): row["entity_ref"] for row in rows} == {
        path_prefix / "atlas-a-memo-2025-01-01.pdf": "fund:atlas_fund_a",
        path_prefix / "atlas-a-report-2025-01-01.pdf": "fund:atlas_fund_a",
        path_prefix / "atlas-b-memo-2025-01-01.pdf": "fund:atlas_fund_b",
        path_prefix / "letter-2025-01-01.pdf": "fund:atlas_fund_a",
        path_prefix / "update-2025-01-01.pdf": "fund:atlas_fund_b",
    }


@pytest.mark.parametrize("tree", [False, True], ids=["manager", "tree"])
def test_scan_reports_no_disagreement_when_all_pdfs_are_unmapped(
    tree: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scan_root = tmp_path / "managers" if tree else tmp_path / "Atlas"
    manager_dir = scan_root / "Atlas" if tree else scan_root
    first_pdf = manager_dir / "packet-1" / "report-2025-01-01.pdf"
    second_pdf = manager_dir / "packet-2" / "report-2025-01-01.pdf"
    fees = {first_pdf: 0.01, second_pdf: 0.02}
    for pdf, fee in fees.items():
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(_text_pdf(f"Management fee {fee:.2%}"))
    copy_dir = scan_root / "Other Manager" if tree else manager_dir / "packet-3"
    copy_dir.mkdir()
    copy_path = copy_dir / first_pdf.name
    shutil.copyfile(first_pdf, copy_path)
    fees[copy_path] = fees[first_pdf]
    monkeypatch.setattr(run_module, "_runner_preflight_message", lambda: None)
    _install_fake_worker(
        monkeypatch,
        {pdf.relative_to(scan_root).as_posix(): [fee] for pdf, fee in fees.items()},
        pdf_root=scan_root,
    )
    fund_map = _write_fund_map(
        tmp_path / "fund-map.json",
        [("Atlas Fund A", ["atlas-a-"]), ("Atlas Fund B", ["atlas-b-"])],
    )
    out_dir = tmp_path / "scan-run"

    target_args = ["--tree", str(scan_root)] if tree else [str(scan_root)]
    assert (
        main(["--scan", *target_args, "--output", str(out_dir), "--fund-map", str(fund_map)]) == 0
    )

    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 0; "
        "of those disagreeing: 0; PDFs scanned: 2; skipped without a text layer: 0"
    ]
    assert "2 PDFs did not match the fund map" in captured.err
    rows = _read_csv(out_dir / "scan-detail.csv")
    assert {
        tuple(Path(path) for path in row["paths"].split("; ")): (row["fund_basis"], row["values"])
        for row in rows
    } == {
        (first_pdf.relative_to(scan_root), copy_path.relative_to(scan_root)): (
            "unmapped",
            "[0.01]",
        ),
        (second_pdf.relative_to(scan_root),): ("unmapped", "[0.02]"),
    }
    assert len({row["entity_ref"] for row in rows}) == len(rows) == 2


def test_zero_is_printed_not_omitted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "Quiet Partners"
    manager_dir.mkdir()
    (manager_dir / "letter-2025-03-31.pdf").write_bytes(
        _text_pdf("Quarterly letter to investors. Portfolio unchanged.")
    )
    _install_fake_worker(monkeypatch, {})
    out_dir = tmp_path / "scan-run"

    exit_code = main(["--scan", str(manager_dir), "--output", str(out_dir)])

    assert exit_code == 0
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert len(lines) == 1
    assert ": 0; of those disagreeing: 0;" in lines[0]
    assert lines[0] == (
        "funds with a management fee stated in two or more documents: 0; "
        "of those disagreeing: 0; "
        "PDFs scanned: 1; "
        "skipped without a text layer: 0"
    )


def test_empty_folder_prints_nothing_and_exits_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    out_dir = tmp_path / "scan-run"

    exit_code = main(["--scan", str(empty), "--output", str(out_dir)])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert "no pdf" in captured.err.lower()


def test_same_values_in_two_documents_do_not_disagree() -> None:
    rows = [
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "a" * 64,
            "producer": "stranske/Doc-Lineage",
            "values": [0.0175],
            "as_of": "2025-01-01",
        },
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "b" * 64,
            "producer": "stranske/Inv-Man-Intake",
            "values": [0.0175],
            "as_of": "2025-02-01",
        },
    ]

    n, d, m, k = scan.count(rows, set(), ["a" * 64, "b" * 64])

    assert (n, d, m, k) == (1, 0, 2, 0)


def test_stepped_statement_differs_from_single_step_with_same_first_value() -> None:
    rows = [
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "a" * 64,
            "producer": "stranske/Doc-Lineage",
            "values": [0.0175, 0.0125],
            "as_of": "2025-01-01",
        },
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "b" * 64,
            "producer": "stranske/Inv-Man-Intake",
            "values": [0.0175],
            "as_of": "2025-02-01",
        },
    ]

    n, d, m, k = scan.count(rows, set(), ["a" * 64, "b" * 64])

    assert (n, d, m, k) == (1, 1, 2, 0)


def test_same_bytes_at_two_paths_count_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "Manager"
    (manager_dir / "a").mkdir(parents=True)
    (manager_dir / "b").mkdir(parents=True)
    same_bytes = _text_pdf("Identical memo bytes.")
    (manager_dir / "a" / "copy1.pdf").write_bytes(same_bytes)
    (manager_dir / "b" / "copy2.pdf").write_bytes(same_bytes)
    _install_fake_worker(monkeypatch, {"copy1.pdf": [0.02], "copy2.pdf": [0.02]})
    out_dir = tmp_path / "scan-run"

    exit_code = main(["--scan", str(manager_dir), "--output", str(out_dir)])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 0; "
        "of those disagreeing: 0; "
        "PDFs scanned: 1; "
        "skipped without a text layer: 0"
    ]
    detail_rows = _read_csv(out_dir / "scan-detail.csv")
    assert len(detail_rows) == 1
    assert str(Path("a") / "copy1.pdf") in detail_rows[0]["paths"]
    assert str(Path("b") / "copy2.pdf") in detail_rows[0]["paths"]


def test_default_fund_is_the_manager_folder_and_says_so_on_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "Acme Capital"
    manager_dir.mkdir()
    (manager_dir / "memo-2025-01-01.pdf").write_bytes(_text_pdf("Memo one"))
    (manager_dir / "memo-2025-02-01.pdf").write_bytes(_text_pdf("Memo two"))
    _install_fake_worker(
        monkeypatch,
        {"memo-2025-01-01.pdf": [0.0175], "memo-2025-02-01.pdf": [0.015]},
    )
    out_dir = tmp_path / "scan-run"

    exit_code = main(["--scan", str(manager_dir), "--output", str(out_dir)])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 2; "
        "skipped without a text layer: 0"
    ]
    assert "no fund map: each manager folder is counted as one fund" in captured.err
    assert str(out_dir / "scan-detail.csv") in captured.err
    detail_rows = _read_csv(out_dir / "scan-detail.csv")
    assert {row["entity_ref"] for row in detail_rows} == {"fund:acme_capital"}
    assert {row["fund_basis"] for row in detail_rows} == {"manager_folder"}


def test_tree_mode_treats_each_subfolder_as_a_manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Managers"
    alpha = root / "Alpha Capital"
    beta = root / "Beta Partners"
    empty = root / "Empty Manager"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    empty.mkdir(parents=True)

    (alpha / "alpha-2025-01-01.pdf").write_bytes(_text_pdf("Alpha memo 1"))
    (alpha / "alpha-2025-06-01.pdf").write_bytes(_text_pdf("Alpha memo 2"))
    (beta / "beta-2025-01-01.pdf").write_bytes(_text_pdf("Beta memo 1"))
    (beta / "beta-2025-06-01.pdf").write_bytes(_text_pdf("Beta memo 2"))
    _install_fake_worker(
        monkeypatch,
        {
            "alpha-2025-01-01.pdf": [0.02],
            "alpha-2025-06-01.pdf": [0.0175],
            "beta-2025-01-01.pdf": [0.015],
            "beta-2025-06-01.pdf": [0.015],
        },
    )
    out_dir = tmp_path / "tree-scan"

    exit_code = main(["--scan", "--tree", str(root), "--output", str(out_dir)])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 2; "
        "of those disagreeing: 1; "
        "PDFs scanned: 4; "
        "skipped without a text layer: 0"
    ]
    detail_rows = _read_csv(out_dir / "scan-detail.csv")
    assert {row["entity_ref"] for row in detail_rows} == {
        "fund:alpha_capital",
        "fund:beta_partners",
    }
    assert any(Path(row["paths"]).parts[0] == "Alpha Capital" for row in detail_rows)
    assert any(Path(row["paths"]).parts[0] == "Beta Partners" for row in detail_rows)


def test_output_folder_inside_scan_root_is_not_rediscovered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Managers"
    alpha = root / "Alpha"
    alpha.mkdir(parents=True)
    (alpha / "memo-2025-01-01.pdf").write_bytes(_text_pdf("Alpha memo 1"))
    (alpha / "memo-2025-02-01.pdf").write_bytes(_text_pdf("Alpha memo 2"))
    _install_fake_worker(
        monkeypatch,
        {"memo-2025-01-01.pdf": [0.015], "memo-2025-02-01.pdf": [0.0175]},
    )

    tree_out = root / "mosaic-scan-run"
    assert main(["--scan", "--tree", str(root), "--output", str(tree_out)]) == 0
    first_out = capsys.readouterr().out
    assert main(["--scan", "--tree", str(root), "--output", str(tree_out)]) == 0
    second_out = capsys.readouterr().out
    assert second_out == first_out
    assert second_out.splitlines() == [
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 2; "
        "skipped without a text layer: 0"
    ]
    tree_detail = _read_csv(tree_out / "scan-detail.csv")
    assert {row["entity_ref"] for row in tree_detail} == {"fund:alpha"}

    single_out = alpha / "mosaic-scan-run"
    assert main(["--scan", str(alpha), "--output", str(single_out)]) == 0
    capsys.readouterr()
    assert main(["--scan", str(alpha), "--output", str(single_out)]) == 0
    single_second = capsys.readouterr().out
    assert single_second.splitlines() == [
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 2; "
        "skipped without a text layer: 0"
    ]
    single_detail = _read_csv(single_out / "scan-detail.csv")
    assert len(single_detail) == 2
    assert all("mosaic-scan-run" not in row["paths"] for row in single_detail)


def test_tree_output_nested_inside_manager_folder_is_not_rediscovered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Managers"
    alpha = root / "Alpha"
    beta = root / "Beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    (alpha / "alpha-2025-01-01.pdf").write_bytes(_text_pdf("Alpha memo 1"))
    (alpha / "alpha-2025-02-01.pdf").write_bytes(_text_pdf("Alpha memo 2"))
    (beta / "beta-2025-01-01.pdf").write_bytes(_text_pdf("Beta memo 1"))
    _install_fake_worker(
        monkeypatch,
        {
            "alpha-2025-01-01.pdf": [0.015],
            "alpha-2025-02-01.pdf": [0.0175],
            "beta-2025-01-01.pdf": [0.02],
        },
    )

    nested_out = beta / "nested-scan-run"
    expected_line = (
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 3; "
        "skipped without a text layer: 0"
    )
    assert main(["--scan", "--tree", str(root), "--output", str(nested_out)]) == 0
    first_out = capsys.readouterr().out
    assert first_out.splitlines() == [expected_line]

    assert main(["--scan", "--tree", str(root), "--output", str(nested_out)]) == 0
    second_out = capsys.readouterr().out
    assert second_out == first_out
    assert second_out.splitlines() == [expected_line]

    detail = _read_csv(nested_out / "scan-detail.csv")
    assert len(detail) == 3
    assert {row["entity_ref"] for row in detail} == {"fund:alpha", "fund:beta"}
    assert all("nested-scan-run" not in row["paths"] for row in detail)
    beta_rows = [row for row in detail if row["entity_ref"] == "fund:beta"]
    assert len(beta_rows) == 1
    assert beta_rows[0]["paths"] == str(Path("Beta") / "beta-2025-01-01.pdf")


def test_tree_output_equal_to_scan_root_is_not_rediscovered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Managers"
    alpha = root / "Alpha"
    alpha.mkdir(parents=True)
    (alpha / "alpha-2025-01-01.pdf").write_bytes(_text_pdf("Alpha memo 1"))
    (alpha / "alpha-2025-02-01.pdf").write_bytes(_text_pdf("Alpha memo 2"))
    _install_fake_worker(
        monkeypatch,
        {"alpha-2025-01-01.pdf": [0.015], "alpha-2025-02-01.pdf": [0.0175]},
    )

    expected_line = (
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 2; "
        "skipped without a text layer: 0"
    )
    assert main(["--scan", "--tree", str(root), "--output", str(root)]) == 0
    first_out = capsys.readouterr().out
    assert first_out.splitlines() == [expected_line]
    assert (root / "managers" / "Alpha").is_dir()

    assert main(["--scan", "--tree", str(root), "--output", str(root)]) == 0
    second_out = capsys.readouterr().out
    assert second_out == first_out
    assert second_out.splitlines() == [expected_line]

    detail = _read_csv(root / "scan-detail.csv")
    assert len(detail) == 2
    assert {row["entity_ref"] for row in detail} == {"fund:alpha"}
    assert all(Path(row["paths"]).parts[0] == "Alpha" for row in detail)


def test_tree_without_scan_and_empty_tree_exit_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_tree = tmp_path / "EmptyTree"
    empty_tree.mkdir()

    assert main(["--tree", str(empty_tree), "--output", str(tmp_path / "out")]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--tree requires --scan" in captured.err

    assert main(["--scan", "--tree", str(empty_tree), "--output", str(tmp_path / "out")]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no manager subfolders" in captured.err.lower()

    (empty_tree / "Alpha").mkdir()
    assert main(["--scan", "--tree", str(empty_tree), "--output", str(tmp_path / "out")]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no pdf" in captured.err.lower()


def test_tree_mode_preserves_each_managers_association_with_shared_pdf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Managers"
    alpha = root / "Alpha"
    beta = root / "Beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)

    shared_bytes = _text_pdf("Shared LPA fee schedule")
    (alpha / "shared-2025-01-01.pdf").write_bytes(shared_bytes)
    (alpha / "alpha-2025-06-01.pdf").write_bytes(_text_pdf("Alpha letter"))
    (beta / "shared-2025-01-01.pdf").write_bytes(shared_bytes)
    (beta / "beta-2025-06-01.pdf").write_bytes(_text_pdf("Beta letter"))
    _install_fake_worker(
        monkeypatch,
        {
            "shared-2025-01-01.pdf": [0.015],
            "alpha-2025-06-01.pdf": [0.02],
            "beta-2025-06-01.pdf": [0.015],
        },
    )
    out_dir = tmp_path / "tree-shared"

    exit_code = main(["--scan", "--tree", str(root), "--output", str(out_dir)])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 2; "
        "of those disagreeing: 1; "
        "PDFs scanned: 3; "
        "skipped without a text layer: 0"
    ]
    detail_rows = _read_csv(out_dir / "scan-detail.csv")
    shared_sha = hashlib.sha256(shared_bytes).hexdigest()
    shared_rows = [row for row in detail_rows if row["document_sha256"] == shared_sha]
    assert {(row["entity_ref"], row["paths"]) for row in shared_rows} == {
        ("fund:alpha", str(Path("Alpha") / "shared-2025-01-01.pdf")),
        ("fund:beta", str(Path("Beta") / "shared-2025-01-01.pdf")),
    }


def test_committed_real_memo_fixtures_produce_expected_scan_line(tmp_path: Path) -> None:
    """Verify ``statements``, ``count``, ``format_line``, and ``write_detail`` on real fixtures."""
    docs_dir = tmp_path / "documents"
    shutil.copytree(RI_DIR, docs_dir / RI_SHA / "dl")
    shutil.copytree(NJ_DIR, docs_dir / NJ_SHA / "imi")
    blank_sha = hashlib.sha256(EMPTY_PDF).hexdigest()
    (docs_dir / blank_sha).mkdir(parents=True)

    documents = [
        {
            "sha256": RI_SHA,
            "paths": ["memo-2025-02-26-bpea-ix.pdf"],
            "entity_ref": "fund:bpea_private_equity_fund_ix",
            "fund_basis": "fund_map",
            "as_of": "2025-02-26",
            "as_of_basis": "filename",
            "status": "ok",
        },
        {
            "sha256": NJ_SHA,
            "paths": ["nj-doi-2025-01-23-bpea-ix.pdf"],
            "entity_ref": "fund:bpea_private_equity_fund_ix",
            "fund_basis": "fund_map",
            "as_of": "2025-01-23",
            "as_of_basis": "filename",
            "status": "ok",
        },
        {
            "sha256": blank_sha,
            "paths": ["blank.pdf"],
            "entity_ref": "fund:eqt",
            "fund_basis": "manager_folder",
            "as_of": "2025-01-01",
            "as_of_basis": "file_mtime",
            "status": "no_text_layer",
        },
    ]

    rows = scan.statements(docs_dir)
    n, d, m, k = scan.count(rows, {blank_sha}, documents)
    assert scan.format_line(n, d, m, k) == (
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 3; "
        "skipped without a text layer: 1"
    )

    detail_path, errors_path = scan.write_detail(tmp_path / "scan-detail.csv", rows, documents)
    detail_rows = _read_csv(detail_path)
    assert len(detail_rows) == 3
    blank_row = next(row for row in detail_rows if row["document_sha256"] == blank_sha)
    assert blank_row["values"] == ""
    assert blank_row["status"] == "no_text_layer"
    assert _read_csv(errors_path) == []


def test_same_document_producer_disagreement_does_not_add_to_d(tmp_path: Path) -> None:
    single_doc_rows = [
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "a" * 64,
            "producer": "stranske/Doc-Lineage",
            "values": [0.015],
            "as_of": "2025-01-01",
        },
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "a" * 64,
            "producer": "stranske/Inv-Man-Intake",
            "values": [0.0175],
            "as_of": "2025-01-01",
        },
    ]
    assert scan.count(single_doc_rows, set(), ["a" * 64]) == (0, 0, 1, 0)

    two_doc_same_split_rows = [
        *single_doc_rows,
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "b" * 64,
            "producer": "stranske/Doc-Lineage",
            "values": [0.015],
            "as_of": "2025-02-01",
        },
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "b" * 64,
            "producer": "stranske/Inv-Man-Intake",
            "values": [0.0175],
            "as_of": "2025-02-01",
        },
    ]
    assert scan.count(two_doc_same_split_rows, set(), ["a" * 64, "b" * 64]) == (1, 0, 2, 0)

    asymmetric_single_doc_split_rows = [
        *single_doc_rows,
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "b" * 64,
            "producer": "stranske/Doc-Lineage",
            "values": [0.015],
            "as_of": "2025-02-01",
        },
    ]
    assert scan.count(asymmetric_single_doc_split_rows, set(), ["a" * 64, "b" * 64]) == (
        1,
        0,
        2,
        0,
    )

    asymmetric_real_cross_doc_diff_rows = [
        *single_doc_rows,
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "b" * 64,
            "producer": "stranske/Inv-Man-Intake",
            "values": [0.015],
            "as_of": "2025-02-01",
        },
    ]
    assert scan.count(asymmetric_real_cross_doc_diff_rows, set(), ["a" * 64, "b" * 64]) == (
        1,
        1,
        2,
        0,
    )

    swapped_producers_rows = [
        *single_doc_rows,
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "b" * 64,
            "producer": "stranske/Doc-Lineage",
            "values": [0.0175],
            "as_of": "2025-02-01",
        },
        {
            "entity_ref": "fund:alpha",
            "document_id": "document:" + "b" * 64,
            "producer": "stranske/Inv-Man-Intake",
            "values": [0.015],
            "as_of": "2025-02-01",
        },
    ]
    assert scan.count(swapped_producers_rows, set(), ["a" * 64, "b" * 64]) == (1, 1, 2, 0)

    docs = [
        {
            "sha256": "a" * 64,
            "paths": ["doc1.pdf"],
            "entity_ref": "fund:alpha",
            "fund_basis": "manager_folder",
            "as_of": "2025-01-01",
            "as_of_basis": "filename",
            "status": "ok",
        }
    ]
    detail_path, _ = scan.write_detail(tmp_path / "scan-detail.csv", single_doc_rows, docs)
    detail_rows = _read_csv(detail_path)
    assert len(detail_rows) == 2
    assert {row["producer"] for row in detail_rows} == {
        "stranske/Doc-Lineage",
        "stranske/Inv-Man-Intake",
    }


@pytest.mark.parametrize("workers", ["0", "-1"])
def test_scan_rejects_workers_below_1(
    workers: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()

    exit_code = main(
        ["--scan", str(manager_dir), "--output", str(tmp_path / "out"), "--workers", workers]
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert "--workers" in captured.err


def test_scan_rejects_missing_folder(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "does-not-exist"

    exit_code = main(["--scan", str(missing), "--output", str(tmp_path / "out")])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert "not found" in captured.err.lower()


def test_scan_default_output_is_mosaic_scan_run_in_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    (manager_dir / "memo.pdf").write_bytes(_text_pdf("Memo text"))
    _install_fake_worker(monkeypatch, {})
    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)

    exit_code = main(["--scan", str(manager_dir)])

    assert exit_code == 0
    captured = capsys.readouterr()
    expected_detail = (work_dir / "mosaic-scan-run" / "scan-detail.csv").resolve()
    assert expected_detail.is_file()
    assert str(expected_detail) in captured.err


def test_format_run_document_error_stderr() -> None:
    error = {
        "sha256": "a" * 64,
        "paths": ["letter.pdf"],
        "producer": "dl",
        "status": "error",
        "message": "dl parse error",
    }
    assert scan.format_run_document_error_stderr(error) == "letter.pdf: dl error: dl parse error"
    assert scan.format_run_document_error_stderr({"producer": ""}) is None
    assert (
        scan.format_run_document_error_stderr(
            {"producer": "imi", "sha256": "b" * 64, "stage": "extract"}
        )
        == f"{'b' * 64}: imi extract: extract"
    )
    assert (
        scan.format_run_document_error_stderr(
            {
                "sha256": "c" * 64,
                "paths": ["letter.pdf"],
                "stage": "extract",
                "status": "worker_crash",
            }
        )
        == "letter.pdf: worker_crash: worker_crash"
    )
    assert (
        scan.format_run_document_error_stderr(
            {"paths": ["x.pdf"], "stage": "read_facts", "message": "bad json"}
        )
        == "x.pdf: read_facts: bad json"
    )


def test_iter_producer_errors_matches_collect_errors_producer_rows() -> None:
    entity_ref = "fund:alpha"
    producers_meta = {
        "imi": {"status": "ok", "fact_count": 0, "message": None},
        "dl": {"status": "error", "fact_count": 0, "message": "dl parse error"},
    }
    rows = list(scan.iter_producer_errors(producers_meta, entity_ref=entity_ref))
    assert rows == [("dl", "error", "dl parse error")]

    mismatch_meta = {
        "dl": {"status": "entity_ref_mismatch", "fact_count": 1, "message": None},
    }
    assert list(scan.iter_producer_errors(mismatch_meta, entity_ref=entity_ref)) == [
        (
            "dl",
            "entity_ref_mismatch",
            f"fact entity_ref differs from expected {entity_ref}",
        )
    ]


def test_scan_errors_csv_records_all_error_types(tmp_path: Path) -> None:
    docs_dir = tmp_path / "documents"
    for sha, payload in [
        (
            "1" * 64,
            {"status": "timeout", "producers": {}},
        ),
        (
            "2" * 64,
            {"status": "worker_crash", "producers": {}, "message": "segfault in worker"},
        ),
        (
            "3" * 64,
            {
                "status": "error",
                "producers": {
                    "dl": {"status": "error", "fact_count": 0, "message": "dl parse error"},
                    "imi": {"status": "error", "fact_count": 0, "message": "imi exit 1"},
                },
            },
        ),
        (
            "4" * 64,
            {
                "status": "ok",
                "producers": {
                    "dl": {"status": "entity_ref_mismatch", "fact_count": 1, "message": None},
                    "imi": {"status": "ok", "fact_count": 0, "message": None},
                },
            },
        ),
    ]:
        doc_dir = docs_dir / sha
        doc_dir.mkdir(parents=True)
        (doc_dir / "result.json").write_text(json.dumps(payload), encoding="utf-8")

    documents = [
        {
            "sha256": "1" * 64,
            "paths": ["t.pdf"],
            "entity_ref": "fund:a",
            "fund_basis": "manager_folder",
            "as_of": "2025-01-01",
            "as_of_basis": "filename",
            "status": "timeout",
        },
        {
            "sha256": "2" * 64,
            "paths": ["c.pdf"],
            "entity_ref": "fund:a",
            "fund_basis": "manager_folder",
            "as_of": "2025-01-01",
            "as_of_basis": "filename",
            "status": "worker_crash",
        },
        {
            "sha256": "3" * 64,
            "paths": ["e.pdf"],
            "entity_ref": "fund:a",
            "fund_basis": "manager_folder",
            "as_of": "2025-01-01",
            "as_of_basis": "filename",
            "status": "error",
        },
        {
            "sha256": "4" * 64,
            "paths": ["m.pdf"],
            "entity_ref": "fund:a",
            "fund_basis": "manager_folder",
            "as_of": "2025-01-01",
            "as_of_basis": "filename",
            "status": "ok",
        },
    ]

    _, errors_path = scan.write_detail(tmp_path / "scan-detail.csv", [], documents)
    error_rows = _read_csv(errors_path)
    statuses = {row["status"] for row in error_rows}
    assert statuses == {"timeout", "worker_crash", "error", "entity_ref_mismatch"}
    crash_row = next(row for row in error_rows if row["status"] == "worker_crash")
    assert crash_row["message"] == "segfault in worker"
    dl_error = next(
        row for row in error_rows if row["status"] == "error" and row["producer"] == "dl"
    )
    assert dl_error["message"] == "dl parse error"
    mismatch_row = next(row for row in error_rows if row["status"] == "entity_ref_mismatch")
    assert mismatch_row["producer"] == "dl"
    assert mismatch_row["message"] != ""


def test_statements_skips_invalid_facts_and_rounds_stepped_values(tmp_path: Path) -> None:
    pdf_path = tmp_path / "memo.pdf"
    pdf_path.write_bytes(_text_pdf("Stepped memo"))
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    docs_dir = tmp_path / "documents"

    _write_valid_fact_set(
        docs_dir / sha / "dl",
        pdf_path=pdf_path,
        producer="stranske/Doc-Lineage",
        entity_ref="fund:alpha",
        as_of="2025-01-01",
        values=[0.01750000004, 0.01250000006],
        reverse_fact_order=True,
    )
    written_dl = json.loads((docs_dir / sha / "dl" / "facts.json").read_text(encoding="utf-8"))
    assert [fact["step"] for fact in written_dl["facts"]] == [1, 0]
    bad_dir = docs_dir / sha / "imi"
    bad_dir.mkdir(parents=True)
    (bad_dir / "facts.json").write_text(json.dumps({"schema_version": "bad"}), encoding="utf-8")

    rows = scan.statements(docs_dir)
    assert len(rows) == 1
    assert rows[0]["values"] == [0.0175, 0.0125000001]
    assert rows[0]["as_of"] == "2025-01-01"
    assert rows[0]["producer"] == "stranske/Doc-Lineage"

    (docs_dir / sha / "result.json").write_text(
        json.dumps(
            {
                "status": "ok",
                "producers": {
                    "dl": {"status": "ok", "fact_count": 2, "message": None},
                    "imi": {"status": "ok", "fact_count": 1, "message": None},
                },
            }
        ),
        encoding="utf-8",
    )
    documents = [
        {
            "sha256": sha,
            "paths": ["memo.pdf"],
            "entity_ref": "fund:alpha",
            "fund_basis": "manager_folder",
            "as_of": "2025-01-01",
            "as_of_basis": "filename",
            "status": "ok",
        }
    ]
    assert scan.count(rows, set(), documents) == (0, 0, 1, 0)
    _, errors_path = scan.write_detail(tmp_path / "scan-detail.csv", rows, documents)
    error_rows = _read_csv(errors_path)
    assert len(error_rows) == 1
    assert error_rows[0]["document_sha256"] == sha
    assert error_rows[0]["producer"] == "imi"
    assert error_rows[0]["status"] == "error"
    assert "schema_version" in error_rows[0]["message"]


def test_single_manager_output_equal_to_target_preserves_managers_subdir_and_rejects_documents_collision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager = tmp_path / "Manager"
    (manager / "managers").mkdir(parents=True)
    (manager / "memo-a.pdf").write_bytes(_text_pdf("Memo A"))
    (manager / "managers" / "memo-b.pdf").write_bytes(_text_pdf("Memo B"))
    _install_fake_worker(
        monkeypatch,
        {"memo-a.pdf": [0.015], "memo-b.pdf": [0.02]},
    )

    expected_line = (
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 2; "
        "skipped without a text layer: 0"
    )
    assert main(["--scan", str(manager), "--output", str(manager)]) == 0
    assert capsys.readouterr().out.splitlines() == [expected_line]

    assert main(["--scan", str(manager), "--output", str(manager)]) == 0
    assert capsys.readouterr().out.splitlines() == [expected_line]

    detail = _read_csv(manager / "scan-detail.csv")
    assert {row["paths"] for row in detail} == {
        "memo-a.pdf",
        str(Path("managers") / "memo-b.pdf"),
    }

    colliding = tmp_path / "Colliding"
    (colliding / "documents").mkdir(parents=True)
    (colliding / "memo-a.pdf").write_bytes(_text_pdf("Memo A"))
    (colliding / "documents" / "memo-b.pdf").write_bytes(_text_pdf("Memo B"))
    assert main(["--scan", str(colliding), "--output", str(colliding)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()


def test_tree_scan_rejects_output_aliasing_existing_manager_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Root"
    alpha = root / "Alpha"
    beta = root / "Beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    (alpha / "alpha.pdf").write_bytes(_text_pdf("Alpha memo"))
    (beta / "beta.pdf").write_bytes(_text_pdf("Beta memo"))
    _install_fake_worker(monkeypatch, {"alpha.pdf": [0.015], "beta.pdf": [0.02]})

    assert main(["--scan", "--tree", str(root), "--output", str(alpha)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()

    existing_managers = root / "managers"
    existing_managers.mkdir()
    (existing_managers / "memo.pdf").write_bytes(_text_pdf("Existing managers folder"))
    assert main(["--scan", "--tree", str(root), "--output", str(root)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()

    # An existing manager folder previously scanned in-place contains
    # documents/.mosaic-extract-output alongside source PDFs and must still be rejected.
    assert main(["--scan", str(alpha), "--output", str(alpha)]) == 0
    capsys.readouterr()
    assert (alpha / "documents" / ".mosaic-extract-output").is_file()
    assert main(["--scan", "--tree", str(root), "--output", str(alpha)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()

    # Output whose generated managers/ directory would enclose the scan root must also be rejected.
    nested_root = existing_managers / "SubRoot"
    (nested_root / "Gamma").mkdir(parents=True)
    (nested_root / "Gamma" / "gamma.pdf").write_bytes(_text_pdf("Gamma memo"))
    assert main(["--scan", "--tree", str(nested_root), "--output", str(root)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()


def test_tree_mode_keeps_same_slug_manager_folders_distinct(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Managers"
    alpha_space = root / "Alpha Fund"
    alpha_dash = root / "Alpha-Fund"
    alpha_space.mkdir(parents=True)
    alpha_dash.mkdir(parents=True)
    (alpha_space / "a1-2025-01-01.pdf").write_bytes(_text_pdf("Alpha space 1"))
    (alpha_space / "a2-2025-02-01.pdf").write_bytes(_text_pdf("Alpha space 2"))
    (alpha_dash / "b1-2025-01-01.pdf").write_bytes(_text_pdf("Alpha dash 1"))
    (alpha_dash / "b2-2025-02-01.pdf").write_bytes(_text_pdf("Alpha dash 2"))
    _install_fake_worker(
        monkeypatch,
        {
            "a1-2025-01-01.pdf": [0.015],
            "a2-2025-02-01.pdf": [0.015],
            "b1-2025-01-01.pdf": [0.02],
            "b2-2025-02-01.pdf": [0.02],
        },
    )
    out_dir = tmp_path / "tree-out"

    exit_code = main(["--scan", "--tree", str(root), "--output", str(out_dir)])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 2; "
        "of those disagreeing: 0; "
        "PDFs scanned: 4; "
        "skipped without a text layer: 0"
    ]
    detail_rows = _read_csv(out_dir / "scan-detail.csv")
    entity_refs = {row["entity_ref"] for row in detail_rows}
    assert len(entity_refs) == 2
    assert all(ref.startswith("fund:alpha_fund_") for ref in entity_refs)


def test_real_producers_preserve_disambiguated_entity_ref_for_colliding_slugs(
    producers_installed: None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del producers_installed
    root = tmp_path / "Managers"
    alpha_space = root / "Alpha Fund"
    alpha_dash = root / "Alpha-Fund"
    alpha_space.mkdir(parents=True)
    alpha_dash.mkdir(parents=True)
    shutil.copy(NJ_PDF, alpha_space / "nj-doi-2025-01-23-bpea-ix.pdf")
    shutil.copy(RI_PDF, alpha_dash / "memo-2025-02-26-bpea-ix.pdf")
    shutil.copy(NJ_PDF, alpha_dash / "nj-doi-2025-01-23-bpea-ix.pdf")
    out_dir = tmp_path / "tree-real-colliding"

    exit_code = main(["--scan", "--tree", str(root), "--output", str(out_dir)])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 2; "
        "skipped without a text layer: 0"
    ]
    assert _read_csv(out_dir / "scan-errors.csv") == []
    detail_rows = _read_csv(out_dir / "scan-detail.csv")
    entity_refs = {row["entity_ref"] for row in detail_rows}
    assert len(entity_refs) == 2
    assert all(ref.startswith("fund:alpha_fund_") for ref in entity_refs)
    imi_rows = [row for row in detail_rows if row["producer"] == "stranske/Inv-Man-Intake"]
    assert {row["entity_ref"] for row in imi_rows} == entity_refs


def test_tree_error_merge_preserves_semicolon_in_manager_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Managers"
    mgr_b = root / "B"
    mgr_semi = root / "Z; A"
    mgr_b.mkdir(parents=True)
    mgr_semi.mkdir(parents=True)
    shared = _text_pdf("Shared failing PDF")
    (mgr_b / "memo.pdf").write_bytes(shared)
    (mgr_semi / "memo.pdf").write_bytes(shared)
    fund_map = _write_fund_map(tmp_path / "fund-map.json", [("Shared Fund", ["memo.pdf"])])

    def failing_worker(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del command, timeout_seconds
        return 1, "boom\n", "boom"

    monkeypatch.setattr(extract_folder_module, "_run_worker", failing_worker)
    out_dir = tmp_path / "tree-errors"

    exit_code = main(
        ["--scan", "--tree", str(root), "--output", str(out_dir), "--fund-map", str(fund_map)]
    )

    assert exit_code == 1
    capsys.readouterr()
    error_rows = _read_csv(out_dir / "scan-errors.csv")
    assert len(error_rows) == 1
    assert error_rows[0]["status"] == "worker_crash"
    assert error_rows[0]["message"] == "boom"
    assert error_rows[0]["paths"] == f"{Path('B') / 'memo.pdf'}; {Path('Z; A') / 'memo.pdf'}"


@pytest.mark.parametrize(
    ("setup", "errors_expected"),
    [
        ("worker_crash", True),
        ("no_text_layer", False),
    ],
)
def test_scan_exits_nonzero_when_no_pdf_could_be_read(
    setup: str,
    errors_expected: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    producers_installed: None,
) -> None:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    if setup == "worker_crash":
        del producers_installed
        (manager_dir / "memo.pdf").write_bytes(_text_pdf("Memo text"))

        def failing_worker(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
            del command, timeout_seconds
            return 1, "boom\n", "boom"

        monkeypatch.setattr(extract_folder_module, "_run_worker", failing_worker)
    else:
        (manager_dir / "blank.pdf").write_bytes(EMPTY_PDF)

    out_dir = tmp_path / "scan-out"
    exit_code = main(["--scan", str(manager_dir), "--output", str(out_dir)])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "no pdfs could be read" in captured.err.lower()
    assert "0 of 1 discovered" in captured.err.lower()
    assert (out_dir / "scan-detail.csv").is_file()
    assert (out_dir / "scan-errors.csv").is_file()
    error_rows = _read_csv(out_dir / "scan-errors.csv")
    if errors_expected:
        assert len(error_rows) >= 1
        assert error_rows[0]["status"] == "worker_crash"
    else:
        assert error_rows == []


def test_scan_does_not_mark_preexisting_nonempty_output_dir_as_generated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    corpus = tmp_path / "Corpus"
    root = corpus / "Root"
    alpha = root / "Alpha"
    beta = root / "Beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    (alpha / "alpha.pdf").write_bytes(_text_pdf("Alpha memo"))
    (beta / "beta.pdf").write_bytes(_text_pdf("Beta memo"))
    _install_fake_worker(monkeypatch, {"alpha.pdf": [0.015], "beta.pdf": [0.02]})

    # Scanning a single manager into an existing non-empty ancestor folder must not tag that
    # ancestor as generated output.
    assert main(["--scan", str(alpha), "--output", str(root)]) == 0
    capsys.readouterr()
    assert not (root / ".mosaic-scan-output").exists()
    assert not (root / ".mosaic-extract-output").exists()
    assert (root / "documents" / ".mosaic-extract-output").is_file()

    # A subsequent tree scan of Corpus targeting Root as --output must still reject the collision.
    assert main(["--scan", "--tree", str(corpus), "--output", str(root)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()


def test_subsequent_scan_with_different_output_skips_prior_generated_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Managers"
    alpha = root / "Alpha"
    beta = root / "Beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    (alpha / "alpha-2025-01-01.pdf").write_bytes(_text_pdf("Alpha memo 1"))
    (alpha / "alpha-2025-02-01.pdf").write_bytes(_text_pdf("Alpha memo 2"))
    (beta / "beta-2025-01-01.pdf").write_bytes(_text_pdf("Beta memo 1"))
    _install_fake_worker(
        monkeypatch,
        {
            "alpha-2025-01-01.pdf": [0.015],
            "alpha-2025-02-01.pdf": [0.0175],
            "beta-2025-01-01.pdf": [0.02],
        },
    )
    expected_line = (
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 3; "
        "skipped without a text layer: 0"
    )

    # Prior tree scan wrote output inside root, another wrote inside Beta, and an in-place single
    # scan wrote Alpha/documents/.
    assert main(["--scan", "--tree", str(root), "--output", str(root / "prior-tree-out")]) == 0
    assert capsys.readouterr().out.splitlines() == [expected_line]
    assert main(["--scan", "--tree", str(root), "--output", str(beta / "nested-out")]) == 0
    assert capsys.readouterr().out.splitlines() == [expected_line]
    assert main(["--scan", str(alpha), "--output", str(alpha)]) == 0
    capsys.readouterr()

    # A fresh tree scan writing to an unrelated output directory must not discover prior outputs
    # as managers or rediscover copied PDFs inside Alpha/documents/ or Beta/nested-out/.
    fresh_out = tmp_path / "fresh-out"
    assert main(["--scan", "--tree", str(root), "--output", str(fresh_out)]) == 0
    assert capsys.readouterr().out.splitlines() == [expected_line]
    detail = _read_csv(fresh_out / "scan-detail.csv")
    assert len(detail) == 3
    assert {row["entity_ref"] for row in detail} == {"fund:alpha", "fund:beta"}
    assert {row["paths"] for row in detail} == {
        str(Path("Alpha") / "alpha-2025-01-01.pdf"),
        str(Path("Alpha") / "alpha-2025-02-01.pdf"),
        str(Path("Beta") / "beta-2025-01-01.pdf"),
    }


def test_tree_scan_marks_newly_created_nested_output_ancestors_without_slug_collision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Managers"
    runs_mgr = root / "Scan-Runs"
    runs_mgr.mkdir(parents=True)
    (runs_mgr / "memo-1.pdf").write_bytes(_text_pdf("Runs memo 1"))
    (runs_mgr / "memo-2.pdf").write_bytes(_text_pdf("Runs memo 2"))
    _install_fake_worker(
        monkeypatch,
        {"memo-1.pdf": [0.015], "memo-2.pdf": [0.0175]},
    )

    nested_out = root / "scan_runs" / "run1"
    expected_line = (
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 2; "
        "skipped without a text layer: 0"
    )
    assert main(["--scan", "--tree", str(root), "--output", str(nested_out)]) == 0
    assert capsys.readouterr().out.splitlines() == [expected_line]
    assert (root / "scan_runs" / ".mosaic-scan-output").is_file()
    assert (nested_out / ".mosaic-scan-output").is_file()
    first_detail = _read_csv(nested_out / "scan-detail.csv")
    assert {row["entity_ref"] for row in first_detail} == {"fund:scan_runs"}

    # Re-running the tree scan (both into the same output and into a fresh output) must skip the
    # newly created ``scan_runs/`` ancestor so ``Scan-Runs`` keeps its ``fund:scan_runs`` identity.
    assert main(["--scan", "--tree", str(root), "--output", str(nested_out)]) == 0
    assert capsys.readouterr().out.splitlines() == [expected_line]
    second_detail = _read_csv(nested_out / "scan-detail.csv")
    assert {row["entity_ref"] for row in second_detail} == {"fund:scan_runs"}

    fresh_out = tmp_path / "fresh-out"
    assert main(["--scan", "--tree", str(root), "--output", str(fresh_out)]) == 0
    assert capsys.readouterr().out.splitlines() == [expected_line]
    fresh_detail = _read_csv(fresh_out / "scan-detail.csv")
    assert {row["entity_ref"] for row in fresh_detail} == {"fund:scan_runs"}

    # Nesting under an existing manager folder marks only the newly created child directory,
    # never the pre-existing manager folder itself.
    under_mgr_out = runs_mgr / "sub" / "run2"
    assert main(["--scan", "--tree", str(root), "--output", str(under_mgr_out)]) == 0
    assert capsys.readouterr().out.splitlines() == [expected_line]
    assert not (runs_mgr / ".mosaic-scan-output").exists()
    assert (runs_mgr / "sub" / ".mosaic-scan-output").is_file()
    assert (under_mgr_out / ".mosaic-scan-output").is_file()


def test_tree_scan_merge_prefers_ok_status_when_one_manager_fails_shared_pdf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Managers"
    alpha = root / "Alpha"
    beta = root / "Beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    shared_bytes = _text_pdf("Shared LPA fee schedule")
    (alpha / "shared-2025-01-01.pdf").write_bytes(shared_bytes)
    (beta / "shared-2025-01-01.pdf").write_bytes(shared_bytes)
    fund_map = _write_fund_map(tmp_path / "fund-map.json", [("Shared Fund", ["shared"])])

    def mixed_worker(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del timeout_seconds
        pdf_path = Path(command[command.index("--pdf") + 1])
        doc_dir = Path(command[command.index("--out") + 1])
        entity_ref = command[command.index("--entity-ref") + 1]
        as_of = command[command.index("--as-of") + 1]
        as_of_basis = command[command.index("--as-of-basis") + 1]
        if pdf_path.parent.name == "Alpha":
            return 1, "transient crash\n", "transient crash"
        sha256 = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        _write_valid_fact_set(
            doc_dir / "dl",
            pdf_path=pdf_path,
            producer="stranske/Doc-Lineage",
            entity_ref=entity_ref,
            as_of=as_of,
            values=[0.0175],
        )
        result = {
            "sha256": sha256,
            "entity_ref": entity_ref,
            "as_of": as_of,
            "as_of_basis": as_of_basis,
            "status": "ok",
            "worker_version": WORKER_VERSION,
            "producers": {"dl": {"status": "ok", "fact_count": 1, "message": None}},
        }
        extract_folder_module._write_result_json(doc_dir / "result.json", result)
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", mixed_worker)
    out_dir = tmp_path / "tree-mixed"

    exit_code = main(
        ["--scan", "--tree", str(root), "--output", str(out_dir), "--fund-map", str(fund_map)]
    )

    assert exit_code == 0
    capsys.readouterr()
    detail_rows = _read_csv(out_dir / "scan-detail.csv")
    assert len(detail_rows) == 1
    assert detail_rows[0]["status"] == "ok"
    assert detail_rows[0]["values"] == "[0.0175]"
    assert detail_rows[0]["paths"] == (
        f"{Path('Alpha') / 'shared-2025-01-01.pdf'}; {Path('Beta') / 'shared-2025-01-01.pdf'}"
    )
    error_rows = _read_csv(out_dir / "scan-errors.csv")
    assert len(error_rows) == 1
    assert error_rows[0]["status"] == "worker_crash"
    assert error_rows[0]["paths"] == str(Path("Alpha") / "shared-2025-01-01.pdf")


def test_scan_rejects_output_path_with_file_ancestor(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    (manager_dir / "memo.pdf").write_bytes(_text_pdf("Memo text"))
    blocker = tmp_path / "blocker.txt"
    blocker.write_text("not a directory\n", encoding="utf-8")

    for bad_output in (blocker, blocker / "nested" / "out"):
        assert main(["--scan", str(manager_dir), "--output", str(bad_output)]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "not a directory" in captured.err.lower()


def test_count_enforces_subset_invariant_and_rejects_invalid_types() -> None:
    assert scan.count([], 1, 3) == (0, 0, 3, 1)
    assert scan.count([], [{"sha256": "a" * 64}], [{"sha256": "a" * 64}, {"sha256": "b" * 64}]) == (
        0,
        0,
        2,
        1,
    )
    assert scan.count([], {"a" * 64}, 2) == (0, 0, 2, 1)

    with pytest.raises(TypeError, match="bool"):
        scan.count([], 0, True)
    with pytest.raises(TypeError, match="bool"):
        scan.count([], False, 1)
    with pytest.raises(TypeError, match="str or bytes"):
        scan.count([], 0, "abc")
    with pytest.raises(TypeError, match="str or bytes"):
        scan.count([], "abc", 3)
    with pytest.raises(ValueError, match="non-negative"):
        scan.count([], 0, -1)
    with pytest.raises(ValueError, match="between 0 and documents"):
        scan.count([], 3, 2)
    with pytest.raises(ValueError, match="between 0 and documents"):
        scan.count([], {"a" * 64, "b" * 64}, 1)


def test_statements_handles_nested_root_missing_dir_corrupt_result_and_filtered_facts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert scan.statements(tmp_path / "does-not-exist") == []

    run_root = tmp_path / "run-root"
    docs_root = run_root / "documents"
    pdf = tmp_path / "memo.pdf"
    pdf.write_bytes(_text_pdf("Memo fee text"))
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()

    # Corrupt result.json still allows reading valid producer facts.
    doc_dir = docs_root / sha
    doc_dir.mkdir(parents=True)
    (doc_dir / "result.json").write_text("{not valid json", encoding="utf-8")
    _write_valid_fact_set(
        doc_dir / "dl",
        pdf_path=pdf,
        producer="stranske/Doc-Lineage",
        entity_ref="fund:alpha",
        as_of="2025-01-01",
        values=[0.0175],
    )
    # Passing parent run_root resolves nested documents/ automatically.
    rows = scan.statements(run_root)
    assert len(rows) == 1
    assert rows[0]["values"] == [0.0175]

    # Producer marked with error status in result.json is skipped even if facts.json exists.
    (doc_dir / "result.json").write_text(
        json.dumps({"status": "ok", "producers": {"dl": {"status": "entity_ref_mismatch"}}}),
        encoding="utf-8",
    )
    assert scan.statements(docs_root) == []

    # Non-management-fee facts returned by load_fact_file are ignored.
    (doc_dir / "result.json").write_text(
        json.dumps({"status": "ok", "producers": {"dl": {"status": "ok"}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        scan,
        "load_fact_file",
        lambda _run_dir: [
            {
                "ontology_key": "fees.carried_interest_rate",
                "entity_ref": "fund:alpha",
                "document_id": f"document:{sha}",
                "producer": "stranske/Doc-Lineage",
                "value": 0.2,
                "as_of": "2025-01-01",
            },
            {
                "ontology_key": "fees.management_fee_rate",
                "entity_ref": "fund:alpha",
                "document_id": f"document:{sha}",
                "producer": "stranske/Doc-Lineage",
                "value": 0.015,
                "as_of": "2025-01-01",
            },
        ],
    )
    filtered = scan.statements(docs_root)
    assert len(filtered) == 1
    assert filtered[0]["values"] == [0.015]


def test_write_detail_directory_target_unmatched_rows_and_inline_error_metadata(
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "detail-out"
    known_sha = "a" * 64
    extra_sha = "b" * 64
    documents: list[dict[str, Any]] = [
        {
            "sha256": known_sha,
            "entity_ref": "fund:alpha",
            "paths": "alpha/memo.pdf",
            "status": "error",
            "producers": {
                "dl": {"status": "error"},
                "imi": "not-a-mapping",
            },
        },
        {
            "sha256": "c" * 64,
            "entity_ref": "fund:beta",
            "paths": 12345,
            "status": "worker_crash",
        },
    ]
    rows = [
        {
            "entity_ref": "fund:orphan",
            "document_id": f"document:{extra_sha}",
            "producer": "stranske/Doc-Lineage",
            "values": [0.02],
            "as_of": "2025-03-01",
        }
    ]

    detail_path, errors_path = scan.write_detail(out_dir, rows, documents)

    assert detail_path == out_dir / "scan-detail.csv"
    assert errors_path == out_dir / "scan-errors.csv"
    detail_rows = _read_csv(detail_path)
    assert any(r["document_sha256"] == extra_sha and r["values"] == "[0.02]" for r in detail_rows)
    error_rows = _read_csv(errors_path)
    by_sha = {r["document_sha256"]: r for r in error_rows}
    assert by_sha[known_sha]["producer"] == "dl"
    assert by_sha[known_sha]["message"] == "error"
    assert by_sha[known_sha]["paths"] == "alpha/memo.pdf"
    assert by_sha["c" * 64]["status"] == "worker_crash"
    assert by_sha["c" * 64]["message"] == "worker_crash"
    assert by_sha["c" * 64]["paths"] == ""


def test_scan_rejects_invalid_fund_map_and_documents_ancestor_collision(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "out" / "documents" / "Manager"
    manager_dir.mkdir(parents=True)
    (manager_dir / "memo.pdf").write_bytes(_text_pdf("Memo text"))

    bad_map = tmp_path / "bad-fund-map.json"
    bad_map.write_text("{invalid", encoding="utf-8")
    assert main(["--scan", str(manager_dir), "--fund-map", str(bad_map)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "invalid fund map" in captured.err.lower()

    assert main(["--scan", str(manager_dir), "--output", str(tmp_path / "out")]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()


def test_scan_and_extract_folder_reject_file_collisions_for_output_subdirs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "Manager"
    manager_dir.mkdir()
    (manager_dir / "memo.pdf").write_bytes(_text_pdf("Memo text"))

    # Non-tree scan: <output>/documents is a regular file.
    out_docs_file = tmp_path / "out-docs-file"
    out_docs_file.mkdir()
    (out_docs_file / "documents").write_text("not a directory", encoding="utf-8")
    assert main(["--scan", str(manager_dir), "--output", str(out_docs_file)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not a directory" in captured.err.lower()

    # Tree scan: <output>/managers is a regular file.
    tree_root = tmp_path / "tree"
    (tree_root / "Alpha").mkdir(parents=True)
    (tree_root / "Beta").mkdir(parents=True)
    (tree_root / "Alpha" / "a.pdf").write_bytes(_text_pdf("Alpha memo"))
    (tree_root / "Beta" / "b.pdf").write_bytes(_text_pdf("Beta memo"))

    out_mgrs_file = tmp_path / "out-mgrs-file"
    out_mgrs_file.mkdir()
    (out_mgrs_file / "managers").write_text("not a directory", encoding="utf-8")
    assert main(["--scan", "--tree", str(tree_root), "--output", str(out_mgrs_file)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not a directory" in captured.err.lower()

    # Tree scan: <output>/managers/Beta is a regular file -> fails fast before extracting Alpha.
    out_beta_file = tmp_path / "out-beta-file"
    (out_beta_file / "managers").mkdir(parents=True)
    (out_beta_file / "managers" / "Beta").write_text("not a directory", encoding="utf-8")
    assert main(["--scan", "--tree", str(tree_root), "--output", str(out_beta_file)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not a directory" in captured.err.lower()
    assert not (out_beta_file / "managers" / "Alpha").exists()

    # Tree scan: <output>/managers/Beta/documents is a regular file -> fails fast before Alpha.
    out_beta_docs_file = tmp_path / "out-beta-docs-file"
    (out_beta_docs_file / "managers" / "Beta").mkdir(parents=True)
    (out_beta_docs_file / "managers" / "Beta" / "documents").write_text(
        "not a directory", encoding="utf-8"
    )
    assert main(["--scan", "--tree", str(tree_root), "--output", str(out_beta_docs_file)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not a directory" in captured.err.lower()
    assert not (out_beta_docs_file / "managers" / "Alpha").exists()

    # Direct extract_folder calls reject non-directory output, file ancestor, and collisions.
    file_out = tmp_path / "plain-file"
    file_out.write_text("file", encoding="utf-8")
    with pytest.raises(ValueError, match="not a directory"):
        extract_folder_module.extract_folder(manager_dir, file_out)
    with pytest.raises(ValueError, match="ancestor is not a directory"):
        extract_folder_module.extract_folder(manager_dir, file_out / "child")
    with pytest.raises(ValueError, match="subdirectory is not a directory"):
        extract_folder_module.extract_folder(manager_dir, out_docs_file)

    nested_nonempty = manager_dir / "existing"
    nested_nonempty.mkdir()
    (nested_nonempty / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="collides with existing folder"):
        extract_folder_module.extract_folder(manager_dir, nested_nonempty)

    docs_nonempty = manager_dir / "documents"
    docs_nonempty.mkdir()
    (docs_nonempty / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="collides with existing folder"):
        extract_folder_module.extract_folder(manager_dir, manager_dir)

    inside_docs = tmp_path / "out-parent" / "documents" / "SubManager"
    inside_docs.mkdir(parents=True)
    (inside_docs / "memo.pdf").write_bytes(_text_pdf("Nested memo"))
    with pytest.raises(ValueError, match="collides with manager folder"):
        extract_folder_module.extract_folder(inside_docs, tmp_path / "out-parent")


def test_repeat_scan_into_same_output_ignores_removed_pdf_statements(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager_dir = tmp_path / "Repeat Manager"
    manager_dir.mkdir()
    pdf_a = manager_dir / "memo-2025-01-01-a.pdf"
    pdf_b = manager_dir / "memo-2025-02-01-b.pdf"
    pdf_a.write_bytes(_text_pdf("Memo A 1.50%"))
    pdf_b.write_bytes(_text_pdf("Memo B 2.00%"))
    _install_fake_worker(
        monkeypatch,
        {
            "memo-2025-01-01-a.pdf": [0.015],
            "memo-2025-02-01-b.pdf": [0.02],
        },
    )
    out_dir = tmp_path / "scan-out"

    assert main(["--scan", str(manager_dir), "--output", str(out_dir)]) == 0
    first = capsys.readouterr()
    assert first.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 2; "
        "skipped without a text layer: 0"
    ]

    # Remove pdf_b while leaving its extracted artifacts under out_dir/documents/<sha_b>.
    sha_b = hashlib.sha256(pdf_b.read_bytes()).hexdigest()
    assert (out_dir / "documents" / sha_b / "dl" / "facts.json").is_file()
    pdf_b.unlink()

    assert main(["--scan", str(manager_dir), "--output", str(out_dir)]) == 0
    second = capsys.readouterr()
    assert second.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 0; "
        "of those disagreeing: 0; "
        "PDFs scanned: 1; "
        "skipped without a text layer: 0"
    ]
    detail_rows = _read_csv(out_dir / "scan-detail.csv")
    assert all(row["document_sha256"] != sha_b for row in detail_rows)


def test_worker_version_3_invalidates_stale_v2_imi_mismatch_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert WORKER_VERSION == "3"
    manager_dir = tmp_path / "Alpha Fund"
    manager_dir.mkdir()
    pdf_path = manager_dir / "memo-2025-01-01.pdf"
    pdf_path.write_bytes(_text_pdf("Alpha Fund memo"))
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()

    out_dir = tmp_path / "out"
    doc_dir = out_dir / "documents" / sha
    doc_dir.mkdir(parents=True)
    stale_result = {
        "sha256": sha,
        "entity_ref": "fund:alpha_fund",
        "as_of": "2025-01-01",
        "as_of_basis": "filename",
        "status": "ok",
        "worker_version": "2",
        "producers": {
            "dl": {"status": "ok", "fact_count": 1, "message": None},
            "imi": {"status": "entity_ref_mismatch", "fact_count": 1, "message": None},
        },
    }
    extract_folder_module._write_result_json(doc_dir / "result.json", stale_result)

    recomputed: list[str] = []

    def fake_run_worker(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del timeout_seconds
        recomputed.append(command[command.index("--entity-ref") + 1])
        _write_valid_fact_set(
            doc_dir / "dl",
            pdf_path=pdf_path,
            producer="stranske/Doc-Lineage",
            entity_ref="fund:alpha_fund",
            as_of="2025-01-01",
            values=[0.015],
        )
        _write_valid_fact_set(
            doc_dir / "imi",
            pdf_path=pdf_path,
            producer="stranske/Inv-Man-Intake",
            entity_ref="fund:alpha_fund",
            as_of="2025-01-01",
            values=[0.015],
        )
        extract_folder_module._write_result_json(
            doc_dir / "result.json",
            {
                "sha256": sha,
                "entity_ref": "fund:alpha_fund",
                "as_of": "2025-01-01",
                "as_of_basis": "filename",
                "status": "ok",
                "worker_version": WORKER_VERSION,
                "producers": {
                    "dl": {"status": "ok", "fact_count": 1, "message": None},
                    "imi": {"status": "ok", "fact_count": 1, "message": None},
                },
            },
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", fake_run_worker)
    counts = extract_folder_module.extract_folder(manager_dir, out_dir)
    assert recomputed == ["fund:alpha_fund"]
    assert counts["documents"] == 1
    refreshed = json.loads((doc_dir / "result.json").read_text(encoding="utf-8"))
    assert refreshed["worker_version"] == "3"
    assert refreshed["producers"]["imi"]["status"] == "ok"


@pytest.mark.parametrize("filename", ["documents.json", "scan-detail.csv", "scan-errors.csv"])
def test_inplace_scan_protects_unowned_and_modified_root_report_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    filename: str,
) -> None:
    worker_calls: list[str] = []

    def tracking_worker(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del timeout_seconds
        worker_calls.append(command[command.index("--pdf") + 1])
        pdf_path = Path(command[command.index("--pdf") + 1])
        doc_dir = Path(command[command.index("--out") + 1])
        entity_ref = command[command.index("--entity-ref") + 1]
        as_of = command[command.index("--as-of") + 1]
        as_of_basis = command[command.index("--as-of-basis") + 1]
        sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        _write_valid_fact_set(
            doc_dir / "dl",
            pdf_path=pdf_path,
            producer="stranske/Doc-Lineage",
            entity_ref=entity_ref,
            as_of=as_of,
            values=[0.015],
        )
        extract_folder_module._write_result_json(
            doc_dir / "result.json",
            {
                "sha256": sha,
                "entity_ref": entity_ref,
                "as_of": as_of,
                "as_of_basis": as_of_basis,
                "status": "ok",
                "worker_version": WORKER_VERSION,
                "producers": {"dl": {"status": "ok", "fact_count": 1, "message": None}},
            },
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", tracking_worker)

    # Single-manager in-place scan rejects pre-existing unowned root file before extraction.
    blocked = tmp_path / "Blocked"
    blocked.mkdir()
    (blocked / "memo.pdf").write_bytes(_text_pdf("Memo"))
    (blocked / filename).write_text("user-owned data\n", encoding="utf-8")
    assert main(["--scan", str(blocked), "--output", str(blocked)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()
    assert (blocked / filename).read_text(encoding="utf-8") == "user-owned data\n"
    assert not (blocked / "documents").exists()
    assert worker_calls == []

    # Tree in-place scan also rejects pre-existing unowned root file before extraction.
    tree_blocked = tmp_path / "TreeBlocked"
    (tree_blocked / "Alpha").mkdir(parents=True)
    (tree_blocked / "Alpha" / "memo.pdf").write_bytes(_text_pdf("Tree memo"))
    (tree_blocked / filename).write_text("tree-user-data\n", encoding="utf-8")
    assert main(["--scan", "--tree", str(tree_blocked), "--output", str(tree_blocked)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()
    assert (tree_blocked / filename).read_text(encoding="utf-8") == "tree-user-data\n"
    assert not (tree_blocked / "managers").exists()
    assert worker_calls == []

    # Clean in-place scan succeeds, reruns cleanly, and rejects subsequent external edits.
    clean = tmp_path / "Clean"
    clean.mkdir()
    (clean / "memo.pdf").write_bytes(_text_pdf("Clean memo"))
    assert main(["--scan", str(clean), "--output", str(clean)]) == 0
    capsys.readouterr()
    assert main(["--scan", str(clean), "--output", str(clean)]) == 0
    capsys.readouterr()

    (clean / filename).write_text("edited by user\n", encoding="utf-8")
    assert main(["--scan", str(clean), "--output", str(clean)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()
    assert (clean / filename).read_text(encoding="utf-8") == "edited by user\n"

    # Non-file destination (directory) at root report path is also rejected before extraction.
    dir_blocked = tmp_path / "DirBlocked"
    dir_blocked.mkdir()
    (dir_blocked / "memo.pdf").write_bytes(_text_pdf("Dir memo"))
    (dir_blocked / filename).mkdir()
    assert main(["--scan", str(dir_blocked), "--output", str(dir_blocked)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not a regular file" in captured.err.lower()


def test_tree_scan_rejects_unowned_external_managers_workspace_and_per_manager_dirs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    corpus = tmp_path / "Corpus"
    (corpus / "Alpha").mkdir(parents=True)
    (corpus / "Beta").mkdir(parents=True)
    (corpus / "Alpha" / "alpha.pdf").write_bytes(_text_pdf("Alpha memo"))
    (corpus / "Beta" / "beta.pdf").write_bytes(_text_pdf("Beta memo"))
    _install_fake_worker(monkeypatch, {"alpha.pdf": [0.015], "beta.pdf": [0.02]})

    # External --output /export with unowned managers/Alpha/documents.json must be rejected.
    export_unowned = tmp_path / "export-unowned"
    (export_unowned / "managers" / "Alpha").mkdir(parents=True)
    alpha_manifest = export_unowned / "managers" / "Alpha" / "documents.json"
    alpha_manifest.write_text('{"other_workflow": true}\n', encoding="utf-8")

    assert main(["--scan", "--tree", str(corpus), "--output", str(export_unowned)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()
    assert alpha_manifest.read_text(encoding="utf-8") == '{"other_workflow": true}\n'
    assert not (export_unowned / "managers" / "Beta").exists()
    assert not (export_unowned / "documents.json").exists()

    # Verified prior tree workspace remains reusable.
    export_owned = tmp_path / "export-owned"
    assert main(["--scan", "--tree", str(corpus), "--output", str(export_owned)]) == 0
    capsys.readouterr()
    assert main(["--scan", "--tree", str(corpus), "--output", str(export_owned)]) == 0
    capsys.readouterr()

    # Even when managers/ itself is marked, an unowned per-manager subdir stops the whole scan
    # before dispatching extraction for earlier managers.
    export_partial = tmp_path / "export-partial"
    (export_partial / "managers" / "Beta").mkdir(parents=True)
    (export_partial / "managers" / ".mosaic-scan-output").write_text(
        "mosaic-scan-output/v1\n", encoding="utf-8"
    )
    beta_manifest = export_partial / "managers" / "Beta" / "documents.json"
    beta_manifest.write_text('{"other_workflow": "beta"}\n', encoding="utf-8")

    assert main(["--scan", "--tree", str(corpus), "--output", str(export_partial)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()
    assert beta_manifest.read_text(encoding="utf-8") == '{"other_workflow": "beta"}\n'
    assert not (export_partial / "managers" / "Alpha").exists()

    # Unowned manager/documents directory or non-file manager documents.json is also rejected.
    (export_partial / "managers" / "Beta" / ".mosaic-extract-output").write_text(
        "mosaic-extract-output/v1\n", encoding="utf-8"
    )
    (export_partial / "managers" / "Beta" / "documents").mkdir()
    (export_partial / "managers" / "Beta" / "documents" / "keep.txt").write_text(
        "keep", encoding="utf-8"
    )
    assert main(["--scan", "--tree", str(corpus), "--output", str(export_partial)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()
    assert not (export_partial / "managers" / "Alpha").exists()

    beta_manifest.unlink()
    beta_manifest.mkdir()
    assert main(["--scan", "--tree", str(corpus), "--output", str(export_partial)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not a regular file" in captured.err.lower()


def test_tree_scan_does_not_silently_skip_manager_on_missing_pdf_during_hashing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Managers"
    (root / "Alpha").mkdir(parents=True)
    (root / "Beta").mkdir(parents=True)
    (root / "Empty").mkdir(parents=True)
    vanishing_pdf = root / "Alpha" / "vanish.pdf"
    vanishing_pdf.write_bytes(_text_pdf("Alpha vanishing"))
    (root / "Alpha" / "stay.pdf").write_bytes(_text_pdf("Alpha staying"))
    (root / "Beta" / "beta.pdf").write_bytes(_text_pdf("Beta memo"))
    _install_fake_worker(
        monkeypatch,
        {"vanish.pdf": [0.015], "stay.pdf": [0.02], "beta.pdf": [0.01]},
    )

    # First verify an empty manager folder is still skipped cleanly when all PDFs are readable.
    ok_out = tmp_path / "ok-out"
    assert main(["--scan", "--tree", str(root), "--output", str(ok_out)]) == 0
    ok_captured = capsys.readouterr()
    assert ok_captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 1; "
        "of those disagreeing: 1; "
        "PDFs scanned: 3; "
        "skipped without a text layer: 0"
    ]

    # Now remove vanishing_pdf after discovery and before hashing: tree mode must fail with a
    # diagnostic instead of silently skipping Alpha and printing an undercounted result.
    def unlink_before_hashing(paths: list[Path]) -> dict[str, list[Path]]:
        if vanishing_pdf in paths:
            vanishing_pdf.unlink()
        return group_by_content(paths)

    monkeypatch.setattr(extract_folder_module, "group_by_content", unlink_before_hashing)
    fail_out = tmp_path / "fail-out"
    assert main(["--scan", "--tree", str(root), "--output", str(fail_out)]) == 2
    fail_captured = capsys.readouterr()
    assert fail_captured.out == ""
    assert "vanish.pdf" in fail_captured.err


def test_extract_folder_and_scan_reject_symlinked_output_subdirs_manifests_and_markers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    worker_calls: list[str] = []

    def fail_if_called(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del timeout_seconds
        worker_calls.append(command[command.index("--pdf") + 1])
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", fail_if_called)

    manager_dir = tmp_path / "Alpha"
    manager_dir.mkdir()
    (manager_dir / "memo.pdf").write_bytes(_text_pdf("Alpha memo"))

    # 1. Broken symlink at <output>/documents is rejected by extract_folder before worker dispatch.
    broken_out = tmp_path / "broken-docs-out"
    broken_out.mkdir()
    (broken_out / "documents").symlink_to(tmp_path / "does-not-exist")
    with pytest.raises(ValueError, match="not a directory"):
        extract_folder_module.extract_folder(manager_dir, broken_out)

    # 2. Directory symlink at <output>/documents is rejected without writing into its target.
    real_target_dir = tmp_path / "external-target-dir"
    real_target_dir.mkdir()
    dir_link_out = tmp_path / "dir-link-docs-out"
    dir_link_out.mkdir()
    (dir_link_out / "documents").symlink_to(real_target_dir)
    with pytest.raises(ValueError, match="not a directory"):
        extract_folder_module.extract_folder(manager_dir, dir_link_out)
    assert list(real_target_dir.iterdir()) == []

    # 3. Symlink or directory at <output>/documents.json is rejected by extract_folder up front.
    outside_file = tmp_path / "outside.json"
    outside_file.write_text('{"keep": true}\n', encoding="utf-8")
    file_link_out = tmp_path / "manifest-link-out"
    file_link_out.mkdir()
    (file_link_out / "documents.json").symlink_to(outside_file)
    with pytest.raises(ValueError, match="not a regular file"):
        extract_folder_module.extract_folder(manager_dir, file_link_out)
    assert outside_file.read_text(encoding="utf-8") == '{"keep": true}\n'

    manifest_dir_out = tmp_path / "manifest-dir-out"
    (manifest_dir_out / "documents.json").mkdir(parents=True)
    with pytest.raises(ValueError, match="not a regular file"):
        extract_folder_module.extract_folder(manager_dir, manifest_dir_out)

    # 4. Symlinked ownership marker or manifest inside <output>/documents is rejected by run_scan.
    marker_target = tmp_path / "marker-target.txt"
    marker_target.write_text("do-not-overwrite\n", encoding="utf-8")
    marker_link_out = tmp_path / "marker-link-out"
    (marker_link_out / "documents").mkdir(parents=True)
    (marker_link_out / "documents" / ".mosaic-extract-output").symlink_to(marker_target)
    assert main(["--scan", str(manager_dir), "--output", str(marker_link_out)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not a regular file" in captured.err.lower()
    assert marker_target.read_text(encoding="utf-8") == "do-not-overwrite\n"

    manifest_link_scan = tmp_path / "scan-manifest-link-out"
    (manifest_link_scan / "documents").mkdir(parents=True)
    (manifest_link_scan / "documents" / ".mosaic-extract-output").write_text(
        "mosaic-extract-output/v1\n", encoding="utf-8"
    )
    (manifest_link_scan / "documents" / ".mosaic-scan-outputs.json").symlink_to(marker_target)
    assert main(["--scan", str(manager_dir), "--output", str(manifest_link_scan)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not a regular file" in captured.err.lower()
    assert marker_target.read_text(encoding="utf-8") == "do-not-overwrite\n"

    # 5. Tree mode rejects symlinked managers/.mosaic-scan-output before extraction.
    tree_root = tmp_path / "TreeRoot"
    (tree_root / "Alpha").mkdir(parents=True)
    (tree_root / "Alpha" / "memo.pdf").write_bytes(_text_pdf("Tree alpha"))
    tree_marker_out = tmp_path / "tree-marker-out"
    (tree_marker_out / "managers").mkdir(parents=True)
    (tree_marker_out / "managers" / ".mosaic-scan-output").symlink_to(marker_target)
    assert main(["--scan", "--tree", str(tree_root), "--output", str(tree_marker_out)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not a regular file" in captured.err.lower()
    assert marker_target.read_text(encoding="utf-8") == "do-not-overwrite\n"

    # 6. Malformed or wrong-version .mosaic-scan-outputs.json refuses to overwrite root report files.
    corrupt_inplace = tmp_path / "CorruptInplace"
    (corrupt_inplace / "documents").mkdir(parents=True)
    (corrupt_inplace / "memo.pdf").write_bytes(_text_pdf("Corrupt memo"))
    (corrupt_inplace / "documents" / ".mosaic-extract-output").write_text(
        "mosaic-extract-output/v1\n", encoding="utf-8"
    )
    (corrupt_inplace / "scan-detail.csv").write_text("user-owned\n", encoding="utf-8")
    for raw_manifest in (
        "{not-json",
        json.dumps({"version": 99, "files": {}}),
        json.dumps({"version": 1, "files": []}),
    ):
        (corrupt_inplace / "documents" / ".mosaic-scan-outputs.json").write_text(
            raw_manifest, encoding="utf-8"
        )
        assert main(["--scan", str(corrupt_inplace), "--output", str(corrupt_inplace)]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "collides" in captured.err.lower()

    assert worker_calls == []


def test_non_object_facts_json_does_not_abort_extract_folder_or_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from manager_mosaic import document_worker

    manager_dir = tmp_path / "Alpha"
    manager_dir.mkdir()
    bad_pdf = manager_dir / "bad-2025-01-01.pdf"
    good_pdf = manager_dir / "good-2025-02-01.pdf"
    bad_pdf.write_bytes(_text_pdf("Bad cached facts"))
    good_pdf.write_bytes(_text_pdf("Good fee facts"))
    bad_sha = hashlib.sha256(bad_pdf.read_bytes()).hexdigest()
    good_sha = hashlib.sha256(good_pdf.read_bytes()).hexdigest()

    out_dir = tmp_path / "scan-out"
    bad_doc_dir = out_dir / "documents" / bad_sha
    (bad_doc_dir / "dl").mkdir(parents=True)
    bad_facts_path = bad_doc_dir / "dl" / "facts.json"
    bad_facts_path.write_text("[]\n", encoding="utf-8")
    extract_folder_module._write_result_json(
        bad_doc_dir / "result.json",
        {
            "sha256": bad_sha,
            "entity_ref": "fund:alpha",
            "as_of": "2025-01-01",
            "as_of_basis": "filename",
            "status": "ok",
            "worker_version": WORKER_VERSION,
            "producers": {"dl": {"status": "ok", "fact_count": 0, "message": None}},
        },
    )

    good_doc_dir = out_dir / "documents" / good_sha
    _write_valid_fact_set(
        good_doc_dir / "dl",
        pdf_path=good_pdf,
        producer="stranske/Doc-Lineage",
        entity_ref="fund:alpha",
        as_of="2025-02-01",
        values=[0.0175],
    )
    extract_folder_module._write_result_json(
        good_doc_dir / "result.json",
        {
            "sha256": good_sha,
            "entity_ref": "fund:alpha",
            "as_of": "2025-02-01",
            "as_of_basis": "filename",
            "status": "ok",
            "worker_version": WORKER_VERSION,
            "producers": {"dl": {"status": "ok", "fact_count": 1, "message": None}},
        },
    )

    # Guard direct helpers on list-root and invalid-JSON facts.json files.
    assert extract_folder_module._fee_facts_in_document(bad_doc_dir) == 0
    assert document_worker._fee_fact_count(bad_facts_path, "fund:alpha") == (0, "error")
    corrupt_path = tmp_path / "corrupt-facts.json"
    corrupt_path.write_text("{not-json", encoding="utf-8")
    assert document_worker._fee_fact_count(corrupt_path, "fund:alpha") == (0, "error")

    # Worker must not need to run when cached results match; scan must finish and report the error.
    def fail_if_called(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del command, timeout_seconds
        raise AssertionError("cached results should be reused without calling worker")

    monkeypatch.setattr(extract_folder_module, "_run_worker", fail_if_called)

    exit_code = main(["--scan", str(manager_dir), "--output", str(out_dir)])
    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 0; "
        "of those disagreeing: 0; "
        "PDFs scanned: 2; "
        "skipped without a text layer: 0"
    ]
    error_rows = _read_csv(out_dir / "scan-errors.csv")
    assert len(error_rows) == 1
    assert error_rows[0]["document_sha256"] == bad_sha
    assert error_rows[0]["producer"] == "dl"
    assert error_rows[0]["status"] == "error"
    assert "root must be a json object" in error_rows[0]["message"].lower()


def _seed_legacy_extract_dir(
    out_dir: Path,
    *,
    pdf_path: Path,
    rel_path: str,
    entity_ref: str,
    as_of: str,
    values: list[float],
    include_manifest: bool = True,
) -> str:
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    doc_dir = out_dir / "documents" / sha
    _write_valid_fact_set(
        doc_dir / "dl",
        pdf_path=pdf_path,
        producer="stranske/Doc-Lineage",
        entity_ref=entity_ref,
        as_of=as_of,
        values=values,
    )
    extract_folder_module._write_result_json(
        doc_dir / "result.json",
        {
            "sha256": sha,
            "entity_ref": entity_ref,
            "as_of": as_of,
            "as_of_basis": "filename",
            "status": "ok",
            "worker_version": WORKER_VERSION,
            "producers": {"dl": {"status": "ok", "fact_count": len(values), "message": None}},
        },
    )
    if include_manifest:
        (out_dir / "documents.json").write_text(
            json.dumps(
                [
                    {
                        "sha256": sha,
                        "paths": [rel_path],
                        "entity_ref": entity_ref,
                        "fund_basis": "manager_folder",
                        "as_of": as_of,
                        "as_of_basis": "filename",
                        "status": "ok",
                    }
                ],
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
    return sha


def test_legacy_pre_marker_extract_output_dirs_are_reused_and_non_mosaic_dirs_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    worker_calls: list[str] = []

    def fail_if_called(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del timeout_seconds
        worker_calls.append(command[command.index("--pdf") + 1])
        raise AssertionError("worker should not rerun on valid legacy cache hit")

    monkeypatch.setattr(extract_folder_module, "_run_worker", fail_if_called)

    # 1. Nested pre-marker extract_folder output inside manager_dir is reused without worker rerun
    #    and upgraded with markers without rediscovering copied source PDFs.
    nested_mgr = tmp_path / "NestedLegacy"
    nested_mgr.mkdir()
    pdf_nested = nested_mgr / "memo-2025-01-01.pdf"
    pdf_nested.write_bytes(_text_pdf("Nested legacy fee memo"))
    legacy_nested_out = nested_mgr / "legacy-out"
    _seed_legacy_extract_dir(
        legacy_nested_out,
        pdf_path=pdf_nested,
        rel_path="memo-2025-01-01.pdf",
        entity_ref="fund:nestedlegacy",
        as_of="2025-01-01",
        values=[0.015],
    )
    assert not (legacy_nested_out / ".mosaic-extract-output").exists()
    counts = extract_folder_module.extract_folder(nested_mgr, legacy_nested_out)
    assert counts == {"documents": 1, "no_text_layer": 0, "with_fee_facts": 1, "errors": 0}
    assert (legacy_nested_out / ".mosaic-extract-output").is_file()
    assert (legacy_nested_out / "documents" / ".mosaic-extract-output").is_file()

    # 2. Pre-marker run_manager output inside manager_dir (with funds/ and run-summary.json) is
    #    also recognized and reused.
    run_mgr = tmp_path / "RunLegacy"
    run_mgr.mkdir()
    pdf_run = run_mgr / "memo-2025-01-02.pdf"
    pdf_run.write_bytes(_text_pdf("Run legacy fee memo"))
    legacy_run_out = run_mgr / "run-out"
    _seed_legacy_extract_dir(
        legacy_run_out,
        pdf_path=pdf_run,
        rel_path="memo-2025-01-02.pdf",
        entity_ref="fund:runlegacy",
        as_of="2025-01-02",
        values=[0.02],
    )
    (legacy_run_out / "funds" / "runlegacy").mkdir(parents=True)
    (legacy_run_out / "funds" / "runlegacy" / "summary.json").write_text(
        json.dumps({"entity_ref": "fund:runlegacy", "fund": "RunLegacy"}),
        encoding="utf-8",
    )
    (legacy_run_out / "run-summary.json").write_text(
        json.dumps(
            {
                "manager_dir": str(run_mgr),
                "documents": 1,
                "pages_written": 1,
                "funds_with_fee_facts": 1,
            }
        ),
        encoding="utf-8",
    )
    counts = extract_folder_module.extract_folder(run_mgr, legacy_run_out)
    assert counts == {"documents": 1, "no_text_layer": 0, "with_fee_facts": 1, "errors": 0}
    assert (legacy_run_out / ".mosaic-extract-output").is_file()

    # 3. In-place pre-marker extract_folder output is reused by mosaic-run --scan (with cache hit),
    #    upgrades documents/ with markers + manifest, does not mark manager_dir, and still rejects
    #    pre-existing unowned scan-detail.csv.
    inplace_mgr = tmp_path / "InplaceLegacy"
    inplace_mgr.mkdir()
    pdf_inplace = inplace_mgr / "memo-2025-01-03.pdf"
    pdf_inplace.write_bytes(_text_pdf("Inplace legacy fee memo"))
    _seed_legacy_extract_dir(
        inplace_mgr,
        pdf_path=pdf_inplace,
        rel_path="memo-2025-01-03.pdf",
        entity_ref="fund:inplacelegacy",
        as_of="2025-01-03",
        values=[0.0175],
    )
    unowned_detail = inplace_mgr / "scan-detail.csv"
    unowned_detail.write_text("user-owned-csv\n", encoding="utf-8")
    assert main(["--scan", str(inplace_mgr), "--output", str(inplace_mgr)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()
    assert unowned_detail.read_text(encoding="utf-8") == "user-owned-csv\n"
    unowned_detail.unlink()

    # Also verify a fresh scan to a separate output skips copied source PDFs inside legacy documents/.
    separate_out = tmp_path / "separate-out"
    assert (
        extract_folder_module._is_inside_generated_subdir(
            next((inplace_mgr / "documents").rglob("*.pdf")),
            inplace_mgr,
            {},
        )
        is True
    )
    assert not separate_out.exists()

    assert main(["--scan", str(inplace_mgr), "--output", str(inplace_mgr)]) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "funds with a management fee stated in two or more documents: 0; "
        "of those disagreeing: 0; "
        "PDFs scanned: 1; "
        "skipped without a text layer: 0"
    ]
    assert not (inplace_mgr / ".mosaic-scan-output").exists()
    assert not (inplace_mgr / ".mosaic-extract-output").exists()
    assert (inplace_mgr / "documents" / ".mosaic-extract-output").is_file()
    assert (inplace_mgr / "documents" / ".mosaic-scan-outputs.json").is_file()

    # 4. Mixed or tampered directories that include foreign files are still rejected with an
    #    actionable next-step message, and --tree never reuses a legacy single-manager directory.
    mixed_mgr = tmp_path / "MixedLegacy"
    mixed_mgr.mkdir()
    pdf_mixed = mixed_mgr / "memo-2025-01-04.pdf"
    pdf_mixed.write_bytes(_text_pdf("Mixed legacy memo"))
    mixed_out = mixed_mgr / "mixed-out"
    _seed_legacy_extract_dir(
        mixed_out,
        pdf_path=pdf_mixed,
        rel_path="memo-2025-01-04.pdf",
        entity_ref="fund:mixedlegacy",
        as_of="2025-01-04",
        values=[0.015],
    )
    (mixed_out / "user-notes.txt").write_text("keep me\n", encoding="utf-8")
    with pytest.raises(ValueError, match="pass an empty or new --output directory"):
        extract_folder_module.extract_folder(mixed_mgr, mixed_out)
    assert main(["--scan", str(mixed_mgr), "--output", str(mixed_out)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "pass an empty or new --output directory" in captured.err.lower()

    (mixed_out / "user-notes.txt").unlink()
    (mixed_out / "documents.json").write_text('{"other_workflow": true}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="collides with existing folder"):
        extract_folder_module.extract_folder(mixed_mgr, mixed_out)

    # Restore valid legacy manifest and verify --tree still refuses a legacy single-manager dir.
    _seed_legacy_extract_dir(
        mixed_out,
        pdf_path=pdf_mixed,
        rel_path="memo-2025-01-04.pdf",
        entity_ref="fund:mixedlegacy",
        as_of="2025-01-04",
        values=[0.015],
    )
    tree_root = tmp_path / "TreeLegacyCheck"
    (tree_root / "Alpha").mkdir(parents=True)
    (tree_root / "Alpha" / "a.pdf").write_bytes(_text_pdf("Tree alpha"))
    tree_legacy_out = tree_root / "legacy-single"
    _seed_legacy_extract_dir(
        tree_legacy_out,
        pdf_path=tree_root / "Alpha" / "a.pdf",
        rel_path="a.pdf",
        entity_ref="fund:alpha",
        as_of="2025-01-05",
        values=[0.015],
    )
    assert main(["--scan", "--tree", str(tree_root), "--output", str(tree_legacy_out)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "collides" in captured.err.lower()

    assert worker_calls == []
