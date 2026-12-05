"""Per-document Doc-Lineage and Inv-Man-Intake worker (subprocess entry point)."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from manager_mosaic.documents import WORKER_VERSION, sha256_file

_MANAGEMENT_FEE_KEY = "fees.management_fee_rate"
_DL_DIR = "dl"
_IMI_DIR = "imi"
_RUNNER_SUPPORT = Path(__file__).resolve().parents[2] / "runner_support" / "extraction_thresholds.yaml"


def _imi_threshold_config() -> Path:
    from inv_man_intake.run import DEFAULT_THRESHOLD_CONFIG_PATH

    if DEFAULT_THRESHOLD_CONFIG_PATH.is_file():
        return DEFAULT_THRESHOLD_CONFIG_PATH
    if _RUNNER_SUPPORT.is_file():
        return _RUNNER_SUPPORT
    raise FileNotFoundError(
        "inv-man-intake threshold config not found; expected "
        f"{DEFAULT_THRESHOLD_CONFIG_PATH} or {_RUNNER_SUPPORT}"
    )


def _fee_fact_count(facts_path: Path, entity_ref: str) -> tuple[int, str | None]:
    if not facts_path.is_file():
        return 0, "error"
    payload = json.loads(facts_path.read_text(encoding="utf-8"))
    facts = payload.get("facts")
    if not isinstance(facts, list):
        return 0, "error"
    count = 0
    mismatch = False
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        if fact.get("ontology_key") != _MANAGEMENT_FEE_KEY:
            continue
        count += 1
        if fact.get("entity_ref") != entity_ref:
            mismatch = True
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


def _write_bundle(
    bundle_path: Path,
    *,
    manager_name: str,
    fund_name: str,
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
        try:
            ingest_document(
                pdf_path,
                output_dir=Path(tmp),
                allow_docling=False,
                ocr_enabled=False,
            )
        except ValueError as exc:
            if str(exc).startswith("no text segments recovered"):
                result = {
                    "sha256": sha256,
                    "entity_ref": entity_ref,
                    "as_of": as_of,
                    "as_of_basis": None,
                    "status": "no_text_layer",
                    "worker_version": WORKER_VERSION,
                    "producers": {},
                }
                (out_dir / "result.json").write_text(
                    json.dumps(result, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                return result
            raise

    dl_dir = out_dir / _DL_DIR
    imi_dir = out_dir / _IMI_DIR
    dl_dir.mkdir(parents=True, exist_ok=True)
    imi_dir.mkdir(parents=True, exist_ok=True)

    dl_error: BaseException | None = None
    imi_error: BaseException | None = None

    try:
        from doc_lineage.emit.reference_run import emit_reference_run

        emit_reference_run(pdf_path, dl_dir, entity_ref=entity_ref, as_of=as_of)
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
                as_of=as_of,
                sha256=sha256,
                pdf_name=pdf_copy.name,
            )
            threshold_config = _imi_threshold_config()
            exit_code = imi_ingest.main(
                [str(bundle), "--out", str(imi_dir), "--threshold-config", str(threshold_config)]
            )
            if exit_code != 0:
                imi_error = RuntimeError(f"inv-man-intake exited {exit_code}")
    except BaseException as exc:  # pragma: no cover
        imi_error = exc

    dl_record = _producer_record(out_dir / _DL_DIR / "facts.json", entity_ref, caught=dl_error)
    imi_record = _producer_record(out_dir / _IMI_DIR / "facts.json", entity_ref, caught=imi_error)
    result = {
        "sha256": sha256,
        "entity_ref": entity_ref,
        "as_of": as_of,
        "as_of_basis": None,
        "status": _overall_status(dl_record, imi_record),
        "worker_version": WORKER_VERSION,
        "producers": {"dl": dl_record, "imi": imi_record},
    }
    (out_dir / "result.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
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

    result = run_document(
        args.pdf,
        args.out,
        entity_ref=args.entity_ref,
        fund_name=args.fund_name,
        manager_name=args.manager_name,
        as_of=args.as_of,
    )
    if args.as_of_basis is not None:
        result["as_of_basis"] = args.as_of_basis
        (args.out / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())