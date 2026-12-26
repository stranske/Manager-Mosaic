"""Unit tests for per-document producer contracts."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

from manager_mosaic import document_worker
from manager_mosaic.document_worker import run_document
from manager_mosaic.extract_folder import _fee_facts_in_document

REPO_ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = REPO_ROOT / "tests" / "fixtures" / "upstream"
RI_PDF = UPSTREAM / "doc-lineage-real-documents" / "source" / "bpea-ix-staff-memo.pdf"
ENTITY_REF = "fund:bpea_private_equity_fund_ix"


def _noop_text_check(
    pdf_path: Path,
    *,
    output_dir: Path,
    allow_docling: bool,
    ocr_enabled: bool,
) -> None:
    del pdf_path, output_dir, allow_docling, ocr_enabled


def _no_text_check(
    pdf_path: Path,
    *,
    output_dir: Path,
    allow_docling: bool,
    ocr_enabled: bool,
) -> None:
    del pdf_path, output_dir, allow_docling, ocr_enabled
    raise ValueError("no text segments recovered from document")


def _install_producer_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    emit_reference_run,
    imi_main,
) -> None:
    ingest_mod = ModuleType("doc_lineage.ingest")
    ingest_mod.ingest_document = _noop_text_check
    emit_mod = ModuleType("doc_lineage.emit.reference_run")
    emit_mod.emit_reference_run = emit_reference_run
    imi_cli = ModuleType("inv_man_intake.cli.ingest")
    imi_cli.main = imi_main
    pkg_doc_lineage = ModuleType("doc_lineage")
    pkg_emit = ModuleType("doc_lineage.emit")
    pkg_inv = ModuleType("inv_man_intake")
    pkg_cli = ModuleType("inv_man_intake.cli")
    monkeypatch.setitem(sys.modules, "doc_lineage", pkg_doc_lineage)
    monkeypatch.setitem(sys.modules, "doc_lineage.ingest", ingest_mod)
    monkeypatch.setitem(sys.modules, "doc_lineage.emit", pkg_emit)
    monkeypatch.setitem(sys.modules, "doc_lineage.emit.reference_run", emit_mod)
    monkeypatch.setitem(sys.modules, "inv_man_intake", pkg_inv)
    monkeypatch.setitem(sys.modules, "inv_man_intake.cli", pkg_cli)
    monkeypatch.setitem(sys.modules, "inv_man_intake.cli.ingest", imi_cli)
    threshold = REPO_ROOT / "src" / "manager_mosaic" / "extraction_thresholds.yaml"
    monkeypatch.setattr(document_worker, "_imi_threshold_config", lambda: threshold)


def _write_dl_facts(stage: Path, entity_ref: str) -> None:
    stage.mkdir(parents=True, exist_ok=True)
    payload = {
        "facts": [
            {
                "ontology_key": "fees.management_fee_rate",
                "entity_ref": entity_ref,
                "value": 0.02,
                "step": 0,
            }
        ]
    }
    (stage / "facts.json").write_text(json.dumps(payload), encoding="utf-8")


def test_printed_document_date_overrides_cli_as_of(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_extract_folder import _text_pdf

    pdf_path = tmp_path / "report-2099-12-31.pdf"
    pdf_path.write_bytes(_text_pdf("Quarterly update. As of 2021-03-15."))
    out_dir = tmp_path / "doc"

    dl_as_of_seen: list[str] = []
    imi_version_dates_seen: list[str] = []

    def ok_dl(pdf: Path, stage: Path, *, entity_ref: str, as_of: str) -> None:
        del pdf, entity_ref
        dl_as_of_seen.append(as_of)
        assert as_of == "2021-03-15"
        _write_dl_facts(stage, ENTITY_REF)

    def empty_imi(argv: list[str]) -> int:
        bundle = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
        version_date = bundle["metadata"]["version_date"]
        imi_version_dates_seen.append(version_date)
        assert version_date == "2021-03-15"
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "facts.json").write_text(json.dumps({"facts": []}), encoding="utf-8")
        return 0

    _install_producer_stubs(monkeypatch, emit_reference_run=ok_dl, imi_main=empty_imi)
    ingest_mod = sys.modules["doc_lineage.ingest"]

    def ingest_with_cover_text(
        pdf_path: Path,
        *,
        output_dir: Path,
        allow_docling: bool,
        ocr_enabled: bool,
    ) -> None:
        del pdf_path, allow_docling, ocr_enabled
        output_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "segments": [
                {
                    "page": 1,
                    "order": 1,
                    "text": "Quarterly update. As of 2021-03-15.",
                }
            ]
        }
        (output_dir / "segments.json").write_text(json.dumps(payload), encoding="utf-8")

    ingest_mod.ingest_document = ingest_with_cover_text
    result = run_document(
        pdf_path,
        out_dir,
        entity_ref=ENTITY_REF,
        fund_name="Fund",
        manager_name="Mgr",
        as_of="2099-12-31",
        as_of_basis="filename",
    )
    assert dl_as_of_seen == ["2021-03-15"]
    assert imi_version_dates_seen == ["2021-03-15"]
    assert result["as_of"] == "2021-03-15"
    assert result["as_of_basis"] == "document_text"
    persisted = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
    assert persisted["as_of"] == "2021-03-15"
    assert persisted["as_of_basis"] == "document_text"


def test_no_text_layer_skips_producers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "doc"
    producers_called: list[str] = []

    def fail_if_called(pdf_path: Path, stage: Path, *, entity_ref: str, as_of: str) -> None:
        del pdf_path, stage, entity_ref, as_of
        producers_called.append("dl")
        raise AssertionError("emit_reference_run should not run for no-text PDF")

    def fail_imi(argv: list[str]) -> int:
        del argv
        producers_called.append("imi")
        raise AssertionError("imi ingest should not run for no-text PDF")

    _install_producer_stubs(monkeypatch, emit_reference_run=fail_if_called, imi_main=fail_imi)
    ingest_mod = sys.modules["doc_lineage.ingest"]
    ingest_mod.ingest_document = _no_text_check

    result = run_document(
        RI_PDF,
        out_dir,
        entity_ref=ENTITY_REF,
        fund_name="Fund",
        manager_name="Mgr",
        as_of="2025-02-26",
        as_of_basis="filename",
    )

    assert result["status"] == "no_text_layer"
    assert result["as_of_basis"] == "filename"
    assert result["producers"] == {}
    assert not producers_called
    assert not (out_dir / "dl").exists()
    assert not (out_dir / "imi").exists()


def test_dl_failure_does_not_leave_stale_fee_facts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "doc"
    out_dir.mkdir()
    stale_dl = out_dir / "dl"
    stale_dl.mkdir()
    (stale_dl / "facts.json").write_text(
        json.dumps(
            {
                "facts": [
                    {
                        "ontology_key": "fees.management_fee_rate",
                        "entity_ref": ENTITY_REF,
                        "value": 0.99,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fail_dl(pdf_path: Path, stage: Path, *, entity_ref: str, as_of: str) -> None:
        del pdf_path, stage, entity_ref, as_of
        raise RuntimeError("dl producer failed")

    def ok_imi(argv: list[str]) -> int:
        out = Path(argv[argv.index("--out") + 1])
        _write_dl_facts(out, ENTITY_REF)
        return 0

    _install_producer_stubs(monkeypatch, emit_reference_run=fail_dl, imi_main=ok_imi)

    result = run_document(
        RI_PDF,
        out_dir,
        entity_ref=ENTITY_REF,
        fund_name="Fund",
        manager_name="Mgr",
        as_of="2025-02-26",
    )

    assert result["producers"]["dl"]["status"] == "error"
    assert result["producers"]["dl"]["fact_count"] == 0
    assert result["producers"]["imi"]["status"] == "ok"
    assert result["producers"]["imi"]["fact_count"] == 1
    assert _fee_facts_in_document(out_dir) == 1
    assert not (out_dir / "dl" / "facts.json").is_file()


def test_imi_failure_while_dl_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "doc"

    def ok_dl(pdf_path: Path, stage: Path, *, entity_ref: str, as_of: str) -> None:
        del pdf_path, entity_ref, as_of
        _write_dl_facts(stage, ENTITY_REF)

    def fail_imi(argv: list[str]) -> int:
        del argv
        raise RuntimeError("imi producer failed")

    _install_producer_stubs(monkeypatch, emit_reference_run=ok_dl, imi_main=fail_imi)

    result = run_document(
        RI_PDF,
        out_dir,
        entity_ref=ENTITY_REF,
        fund_name="Fund",
        manager_name="Mgr",
        as_of="2025-02-26",
    )

    assert result["producers"]["dl"]["status"] == "ok"
    assert result["producers"]["dl"]["fact_count"] == 1
    assert result["producers"]["imi"]["status"] == "error"
    assert result["producers"]["imi"]["fact_count"] == 0
    assert result["status"] == "ok"
    assert not (out_dir / "imi" / "facts.json").is_file()


def test_management_fee_entity_ref_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "doc"

    def wrong_ref_dl(pdf_path: Path, stage: Path, *, entity_ref: str, as_of: str) -> None:
        del pdf_path, entity_ref, as_of
        _write_dl_facts(stage, "fund:other")

    def empty_imi(argv: list[str]) -> int:
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "facts.json").write_text(json.dumps({"facts": []}), encoding="utf-8")
        return 0

    _install_producer_stubs(monkeypatch, emit_reference_run=wrong_ref_dl, imi_main=empty_imi)

    result = run_document(
        RI_PDF,
        out_dir,
        entity_ref=ENTITY_REF,
        fund_name="Fund",
        manager_name="Mgr",
        as_of="2025-02-26",
    )

    dl = result["producers"]["dl"]
    assert dl["status"] == "entity_ref_mismatch"
    assert dl["fact_count"] == 1
    imi = result["producers"]["imi"]
    assert imi["status"] == "ok"
    assert imi["fact_count"] == 0


def test_non_fee_fact_entity_ref_mismatch_is_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "doc"

    def mixed_ref_dl(pdf_path: Path, stage: Path, *, entity_ref: str, as_of: str) -> None:
        del pdf_path, entity_ref, as_of
        stage.mkdir(parents=True, exist_ok=True)
        payload = {
            "facts": [
                {
                    "ontology_key": "fees.management_fee_rate",
                    "entity_ref": ENTITY_REF,
                    "value": 0.02,
                    "step": 0,
                },
                {
                    "ontology_key": "fund.vintage_year",
                    "entity_ref": "fund:other",
                    "value": 2024,
                    "step": 1,
                },
            ]
        }
        (stage / "facts.json").write_text(json.dumps(payload), encoding="utf-8")

    def empty_imi(argv: list[str]) -> int:
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "facts.json").write_text(json.dumps({"facts": []}), encoding="utf-8")
        return 0

    _install_producer_stubs(monkeypatch, emit_reference_run=mixed_ref_dl, imi_main=empty_imi)

    result = run_document(
        RI_PDF,
        out_dir,
        entity_ref=ENTITY_REF,
        fund_name="Fund",
        manager_name="Mgr",
        as_of="2025-02-26",
    )

    dl = result["producers"]["dl"]
    assert dl["status"] == "entity_ref_mismatch"
    assert dl["fact_count"] == 1


def test_mid_sentence_as_of_does_not_override_cli_as_of(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_extract_folder import _text_pdf

    pdf_path = tmp_path / "memo-2025-02-26-bpea-ix.pdf"
    pdf_path.write_bytes(
        _text_pdf("ERSRI: The Private Equity allocation as of December 31, 2024, is 17.1%.")
    )
    out_dir = tmp_path / "doc"

    dl_as_of_seen: list[str] = []
    imi_version_dates_seen: list[str] = []

    def ok_dl(pdf: Path, stage: Path, *, entity_ref: str, as_of: str) -> None:
        del pdf, entity_ref
        dl_as_of_seen.append(as_of)
        _write_dl_facts(stage, ENTITY_REF)

    def empty_imi(argv: list[str]) -> int:
        bundle = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
        imi_version_dates_seen.append(bundle["metadata"]["version_date"])
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "facts.json").write_text(json.dumps({"facts": []}), encoding="utf-8")
        return 0

    _install_producer_stubs(monkeypatch, emit_reference_run=ok_dl, imi_main=empty_imi)
    ingest_mod = sys.modules["doc_lineage.ingest"]

    def ingest_with_mid_sentence_as_of(
        pdf_path: Path,
        *,
        output_dir: Path,
        allow_docling: bool,
        ocr_enabled: bool,
    ) -> None:
        del pdf_path, allow_docling, ocr_enabled
        output_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "segments": [
                {
                    "page": 1,
                    "order": 1,
                    "text": (
                        "Staff Recommendation: BPEA Private Equity Fund IX | February 2025\n"
                        "ERSRI: The Private Equity allocation as of December 31, 2024, is 17.1%."
                    ),
                }
            ]
        }
        (output_dir / "segments.json").write_text(json.dumps(payload), encoding="utf-8")

    monkeypatch.setattr(
        ingest_mod, "ingest_document", ingest_with_mid_sentence_as_of, raising=False
    )
    result = run_document(
        pdf_path,
        out_dir,
        entity_ref=ENTITY_REF,
        fund_name="Fund",
        manager_name="Mgr",
        as_of="2025-02-26",
        as_of_basis="filename",
    )

    assert dl_as_of_seen == ["2025-02-26"]
    assert imi_version_dates_seen == ["2025-02-26"]
    assert result["as_of"] == "2025-02-26"
    assert result["as_of_basis"] == "filename"
    persisted = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
    assert persisted["as_of"] == "2025-02-26"
    assert persisted["as_of_basis"] == "filename"
