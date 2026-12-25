"""Per-document Doc-Lineage and Inv-Man-Intake worker (subprocess entry point)."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from manager_mosaic.documents import (
    WORKER_VERSION,
    cover_text_from_ingest_dir,
    extract_printed_as_of,
    sha256_file,
)

_MANAGEMENT_FEE_KEY = "fees.management_fee_rate"
_DL_DIR = "dl"
_IMI_DIR = "imi"
_IMI_SIMPLE_FUND_SUFFIX_RE = re.compile(r"^[a-z0-9](?:[a-z0-9_]*[a-z0-9])?$")
_RUNNER_SUPPORT = Path(__file__).resolve().parent / "extraction_thresholds.yaml"


def _imi_threshold_config() -> Path:
    from inv_man_intake.run import DEFAULT_THRESHOLD_CONFIG_PATH

    default_path = Path(DEFAULT_THRESHOLD_CONFIG_PATH)
    if default_path.is_file():
        return default_path
    if _RUNNER_SUPPORT.is_file():
        return _RUNNER_SUPPORT
    raise FileNotFoundError(
        f"inv-man-intake threshold config not found; expected {default_path} or {_RUNNER_SUPPORT}"
    )


def _write_result_json(out_dir: Path, result: dict[str, Any]) -> None:
    target = out_dir / "result.json"
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=out_dir,
        delete=False,
        suffix=".tmp",
    ) as handle:
        handle.write(text)
        tmp_path = Path(handle.name)
    tmp_path.replace(target)


def _fee_fact_count(facts_path: Path, entity_ref: str) -> tuple[int, str | None]:
    if not facts_path.is_file():
        return 0, "error"
    try:
        payload = json.loads(facts_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return 0, "error"
    if not isinstance(payload, dict):
        return 0, "error"
    facts = payload.get("facts")
    if not isinstance(facts, list):
        return 0, "error"
    count = 0
    mismatch = False
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        if fact.get("entity_ref") != entity_ref:
            mismatch = True
        if fact.get("ontology_key") != _MANAGEMENT_FEE_KEY:
            continue
        count += 1
    if mismatch:
        return count, "entity_ref_mismatch"
    return count, "ok"


def _producer_record(
    facts_path: Path,
    entity_ref: str,
    *,
    caught: BaseException | None,
) -> dict[str, Any]:
    if caught is not None:
        message = str(caught).splitlines()[0] if str(caught) else caught.__class__.__name__
        return {"status": "error", "fact_count": 0, "message": message}
    fact_count, status = _fee_fact_count(facts_path, entity_ref)
    return {"status": status, "fact_count": fact_count, "message": None}


def _overall_status(dl: dict[str, Any], imi: dict[str, Any]) -> str:
    statuses = {dl["status"], imi["status"]}
    if statuses == {"error"}:
        return "error"
    return "ok"


def _imi_fund_id(entity_ref: str) -> str:
    """Map canonical ``entity_ref`` to an ``inv_man_intake`` ``fund_id`` that round-trips identically."""
    if entity_ref.startswith("fund:"):
        suffix = entity_ref.removeprefix("fund:")
        if _IMI_SIMPLE_FUND_SUFFIX_RE.fullmatch(suffix):
            return f"fund_{suffix}"
    return entity_ref


def _write_bundle(
    bundle_path: Path,
    *,
    manager_name: str,
    fund_name: str,
    entity_ref: str,
    as_of: str,
    sha256: str,
    pdf_name: str,
) -> None:
    received_at = datetime.now(tz=UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    payload = {
        "package_id": f"pkg_scan_{sha256[:12]}",
        "metadata": {
            "firm_name": manager_name,
            "fund_name": fund_name,
            "fund_id": _imi_fund_id(entity_ref),
            "received_at": received_at,
            "version_date": as_of,
            "source_channel": "other",
        },
        "files": [
            {
                "file_name": pdf_name,
                "role": "investment_deck",
                "source_ref": f"scan:{sha256}",
            }
        ],
    }
    bundle_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def run_document(
    pdf_path: Path,
    out_dir: Path,
    *,
    entity_ref: str,
    fund_name: str,
    manager_name: str,
    as_of: str,
    as_of_basis: str | None = None,
) -> dict[str, Any]:
    pdf_path = pdf_path.expanduser().resolve()
    out_dir = out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    sha256 = sha256_file(pdf_path)

    try:
        from doc_lineage.ingest import ingest_document
    except ImportError as exc:
        raise SystemExit(f"doc_lineage is required for document worker: {exc}") from exc

    with tempfile.TemporaryDirectory(prefix="mosaic-text-check-") as tmp:
        ingest_dir = Path(tmp)
        try:
            ingest_document(
                pdf_path,
                output_dir=ingest_dir,
                allow_docling=False,
                ocr_enabled=False,
            )
        except ValueError as exc:
            if str(exc).startswith("no text segments recovered"):
                result: dict[str, Any] = {
                    "sha256": sha256,
                    "entity_ref": entity_ref,
                    "as_of": as_of,
                    "as_of_basis": as_of_basis,
                    "status": "no_text_layer",
                    "worker_version": WORKER_VERSION,
                    "producers": {},
                }
                _write_result_json(out_dir, result)
                return result
            raise
        printed = extract_printed_as_of(cover_text_from_ingest_dir(ingest_dir))
        if printed is not None:
            as_of = printed
            as_of_basis = "document_text"

    dl_dir = out_dir / _DL_DIR
    imi_dir = out_dir / _IMI_DIR
    if dl_dir.exists():
        shutil.rmtree(dl_dir)
    if imi_dir.exists():
        shutil.rmtree(imi_dir)

    dl_error: BaseException | None = None
    imi_error: BaseException | None = None

    try:
        from doc_lineage.emit.reference_run import emit_reference_run

        with tempfile.TemporaryDirectory(prefix="mosaic-dl-stage-") as dl_parent:
            dl_stage = Path(dl_parent)
            emit_reference_run(pdf_path, dl_stage, entity_ref=entity_ref, as_of=as_of)
            shutil.copytree(dl_stage, dl_dir)
    except BaseException as exc:  # pragma: no cover - exercised via producer records
        dl_error = exc

    try:
        from inv_man_intake.cli import ingest as imi_ingest

        with tempfile.TemporaryDirectory(prefix="mosaic-imi-bundle-") as bundle_parent:
            staging = Path(bundle_parent)
            pdf_copy = staging / f"{sha256}.pdf"
            shutil.copy2(pdf_path, pdf_copy)
            bundle = staging / "bundle.json"
            _write_bundle(
                bundle,
                manager_name=manager_name,
                fund_name=fund_name,
                entity_ref=entity_ref,
                as_of=as_of,
                sha256=sha256,
                pdf_name=pdf_copy.name,
            )
            threshold_config = _imi_threshold_config()
            with tempfile.TemporaryDirectory(prefix="mosaic-imi-stage-") as imi_parent:
                imi_stage = Path(imi_parent)
                exit_code = imi_ingest.main(
                    [
                        str(bundle),
                        "--out",
                        str(imi_stage),
                        "--threshold-config",
                        str(threshold_config),
                    ]
                )
                if exit_code != 0:
                    imi_error = RuntimeError(f"inv-man-intake exited {exit_code}")
                elif imi_error is None:
                    shutil.copytree(imi_stage, imi_dir)
    except BaseException as exc:  # pragma: no cover
        imi_error = exc

    dl_record = _producer_record(out_dir / _DL_DIR / "facts.json", entity_ref, caught=dl_error)
    imi_record = _producer_record(out_dir / _IMI_DIR / "facts.json", entity_ref, caught=imi_error)
    result = {
        "sha256": sha256,
        "entity_ref": entity_ref,
        "as_of": as_of,
        "as_of_basis": as_of_basis,
        "status": _overall_status(dl_record, imi_record),
        "worker_version": WORKER_VERSION,
        "producers": {"dl": dl_record, "imi": imi_record},
    }
    _write_result_json(out_dir, result)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="manager_mosaic.document_worker")
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--entity-ref", required=True)
    parser.add_argument("--fund-name", required=True)
    parser.add_argument("--manager-name", required=True)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--as-of-basis", default=None)
    args = parser.parse_args(argv)

    run_document(
        args.pdf,
        args.out,
        entity_ref=args.entity_ref,
        fund_name=args.fund_name,
        manager_name=args.manager_name,
        as_of=args.as_of,
        as_of_basis=args.as_of_basis,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
