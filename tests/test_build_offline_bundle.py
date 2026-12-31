"""Tests for the offline wheel bundle, the portable Windows folder and their INSTALL note."""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from manager_mosaic import documents as documents_module
from manager_mosaic import extract_folder as extract_folder_module
from manager_mosaic import run as run_module
from manager_mosaic.documents import WORKER_VERSION

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_NOTE = REPO_ROOT / "docs" / "offline" / "INSTALL.txt"
RUNNER_REQUIREMENTS = REPO_ROOT / "runner-requirements.txt"

SHIPPED_PTH_313 = "python313.zip\n.\n\n# Uncomment to run site.main() automatically\n#import site\n"


def _load_script(name: str) -> ModuleType:
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_offline_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


build_offline_bundle = _load_script("build_offline_bundle")
offline_smoke = _load_script("offline_smoke")


def test_runner_requirements_pin_every_vcs_line_to_a_commit() -> None:
    vcs_lines = [
        line.strip()
        for line in RUNNER_REQUIREMENTS.read_text(encoding="utf-8").splitlines()
        if "@ git+" in line
    ]
    assert len(vcs_lines) >= 1
    for line in vcs_lines:
        assert re.search(r"@[0-9a-f]{40}$", line), line


def test_install_note_has_full_path_commands_and_no_shell_scripts() -> None:
    text = INSTALL_NOTE.read_text(encoding="utf-8")
    assert text.count("-m pip install --no-index --find-links") == 2
    for suffix in (".bat", ".cmd", ".ps1", ".sh"):
        assert suffix not in text.lower(), suffix

    commands = [
        line.strip()[1:].strip() for line in text.splitlines() if line.strip().startswith(">")
    ]
    assert len(commands) >= 8
    for command in commands:
        assert re.match(r'^"(PY|<[^"]+>[^"]*|[A-Za-z]:\\[^"]*)" ', command), command


def test_bundle_name_carries_python_tag_and_platform() -> None:
    assert build_offline_bundle.python_tag((3, 13, 1)) == "py313"
    assert build_offline_bundle.python_tag((3, 14, 0)) == "py314"
    assert build_offline_bundle.bundle_name("py313") == "mosaic-offline-py313-win_amd64.zip"
    assert build_offline_bundle.portable_name("py314") == "mosaic-portable-py314-win_amd64.zip"
    note = build_offline_bundle.render_install_note(
        INSTALL_NOTE.read_text(encoding="utf-8"), "py314"
    )
    assert "{python_tag}" not in note
    assert "mosaic-portable-py314-win_amd64.zip" in note
    assert "mosaic-offline-py314-win_amd64.zip" in note


def test_portable_pth_lists_site_packages_and_import_site() -> None:
    lines = build_offline_bundle.rewrite_pth(SHIPPED_PTH_313)
    assert "python313.zip" in lines
    assert "Lib\\site-packages" in lines
    assert "import site" in lines
    assert "#import site" not in lines


def test_smoke_install_commands_are_offline(tmp_path: Path) -> None:
    wheelhouse = tmp_path / "wheelhouse"
    commands = offline_smoke.route_a_commands(
        "python", tmp_path / "env", wheelhouse
    ) + offline_smoke.route_b_commands("python", tmp_path / "lib", wheelhouse)
    installs = [command for command in commands if "install" in command]
    assert len(installs) == 2
    for command in installs:
        assert "--no-index" in command
        assert "--find-links" in command
    env = offline_smoke.smoke_env(tmp_path / "cache")
    assert env["PIP_NO_INDEX"] == "1"
    assert env["PIP_CACHE_DIR"] == str(tmp_path / "cache")
    assert env["HTTPS_PROXY"] == offline_smoke.DEAD_PROXY
    assert env["GIT_ALLOW_PROTOCOL"] == "file"


def test_first_failing_package_names_the_package_or_unknown() -> None:
    find = build_offline_bundle.first_failing_package
    assert find("ERROR: Failed building wheel for pymupdf\n") == "pymupdf"
    assert find("ERROR: No matching distribution found for doc-lineage.") == "doc-lineage"
    assert find("ERROR: Failed to build 'stranske-pdf-extract' when git clone") == "unknown"
    assert find("error: Filename too long\n") == "unknown"


def test_report_pip_failure_prints_last_20_lines_and_package(
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = "".join(f"line {n}\n" for n in range(30)) + "Failed building wheel for numpy\n"
    completed = subprocess.CompletedProcess(["pip"], 1, stdout=output, stderr="")
    build_offline_bundle._report_pip_failure("pip wheel", completed)
    printed = capsys.readouterr().out.splitlines()
    assert printed[0] == "error: pip wheel failed (exit 1); last 20 lines:"
    assert printed[1] == "line 11"
    assert printed[-1] == "first package named in the error: numpy"


def test_pip_env_enables_git_long_paths() -> None:
    env = build_offline_bundle.pip_env({"GIT_CONFIG_COUNT": "1"})
    assert env["GIT_CONFIG_COUNT"] == "2"
    assert env["GIT_CONFIG_KEY_1"] == "core.longpaths"
    assert env["GIT_CONFIG_VALUE_1"] == "true"


def test_wheels_lose_direct_url_requirements(tmp_path: Path) -> None:
    url = "git+https://github.com/stranske/Workflows.git@pdf-extract-v0.1.0#subdirectory=x"
    metadata = (
        "Metadata-Version: 2.4\nName: inv-man-intake\nVersion: 0.1.0\n"
        "Requires-Dist: openpyxl>=3.1.5\n"
        f"Requires-Dist: stranske-pdf-extract @ {url}\n"
        f'Requires-Dist: stranske-pdf-extract[docling] @ {url} ; extra == "extraction-docling"\n'
        "Requires-Dist: other @ git+https://example.invalid/other.git\n"
    )
    wheel = tmp_path / "inv_man_intake-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("inv_man_intake-0.1.0.dist-info/METADATA", metadata)
        archive.writestr(
            "inv_man_intake-0.1.0.dist-info/RECORD",
            "inv_man_intake-0.1.0.dist-info/METADATA,sha256=old,1\n"
            "inv_man_intake-0.1.0.dist-info/RECORD,,\n",
        )
    with zipfile.ZipFile(tmp_path / "stranske_pdf_extract-0.1.0-py3-none-any.whl", "w") as archive:
        archive.writestr("stranske_pdf_extract/__init__.py", "")

    changes = build_offline_bundle.make_wheels_offline(tmp_path)

    assert len(changes) == 3
    assert [c for c in changes if "kept (no wheel built)" in c] == [
        f"{wheel.name}: kept (no wheel built): "
        "Requires-Dist: other @ git+https://example.invalid/other.git"
    ]
    with zipfile.ZipFile(wheel) as archive:
        new = archive.read("inv_man_intake-0.1.0.dist-info/METADATA")
        record = archive.read("inv_man_intake-0.1.0.dist-info/RECORD").decode()
    text = new.decode()
    assert "Requires-Dist: stranske-pdf-extract==0.1.0\n" in text
    assert 'stranske-pdf-extract[docling]==0.1.0 ; extra == "extraction-docling"' in text
    assert "Requires-Dist: other @ git+https://example.invalid/other.git" in text
    assert "github.com/stranske/Workflows" not in text
    expected = build_offline_bundle._record_hash(new)
    assert f"inv_man_intake-0.1.0.dist-info/METADATA,{expected},{len(new)}" in record


def test_threshold_config_ships_inside_the_package() -> None:
    from manager_mosaic import document_worker

    assert document_worker._RUNNER_SUPPORT.is_file()
    assert document_worker._RUNNER_SUPPORT.parent.name == "manager_mosaic"
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    package_data = pyproject["tool"]["setuptools"]["package-data"]["manager_mosaic"]
    assert "extraction_thresholds.yaml" in package_data


_COMMAND_TOKEN_RE = re.compile(r'"([^"]*)"|(\S+)')


def _tokenize_install_command(command: str) -> list[str]:
    tokens: list[str] = []
    for match in _COMMAND_TOKEN_RE.finditer(command):
        quoted, bare = match.groups()
        tokens.append(quoted if quoted is not None else bare)
    return tokens


def _write_fake_fact_set(
    run_dir: Path,
    *,
    pdf_path: Path,
    producer: str,
    entity_ref: str,
    as_of: str,
    values: list[float],
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    source_dir = run_dir / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    copied_pdf = source_dir / pdf_path.name
    shutil.copy2(pdf_path, copied_pdf)
    sha256 = hashlib.sha256(copied_pdf.read_bytes()).hexdigest()

    facts: list[dict[str, Any]] = []
    for idx, value in enumerate(values):
        var_id = f"var:{sha256[:12]}_{idx}"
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

    payload = {
        "schema_version": "fact-set/v1",
        "producer": producer,
        "dictionary_version": "1",
        "facts": facts,
    }
    (run_dir / "facts.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _install_fake_scan_worker(
    monkeypatch: pytest.MonkeyPatch,
    values_by_pdf_name: dict[str, list[float]],
    *,
    no_text_names: set[str] | None = None,
) -> None:
    no_text = no_text_names or set()
    monkeypatch.setattr(run_module, "_runner_preflight_message", lambda: None)

    def fake_run_worker(command: list[str], *, timeout_seconds: int) -> tuple[int, str, str]:
        del timeout_seconds
        pdf_path = Path(command[command.index("--pdf") + 1])
        doc_dir = Path(command[command.index("--out") + 1])
        entity_ref = command[command.index("--entity-ref") + 1]
        as_of = command[command.index("--as-of") + 1]
        as_of_basis = command[command.index("--as-of-basis") + 1]
        sha256 = hashlib.sha256(pdf_path.read_bytes()).hexdigest()

        if pdf_path.name in no_text:
            extract_folder_module._write_result_json(
                doc_dir / "result.json",
                {
                    "sha256": sha256,
                    "entity_ref": entity_ref,
                    "as_of": as_of,
                    "as_of_basis": as_of_basis,
                    "status": "no_text_layer",
                    "worker_version": WORKER_VERSION,
                    "producers": {},
                },
            )
            return 0, "", ""

        fee_values = values_by_pdf_name.get(pdf_path.name, [])
        _write_fake_fact_set(
            doc_dir / "dl",
            pdf_path=pdf_path,
            producer="stranske/Doc-Lineage",
            entity_ref=entity_ref,
            as_of=as_of,
            values=fee_values,
        )
        _write_fake_fact_set(
            doc_dir / "imi",
            pdf_path=pdf_path,
            producer="stranske/Inv-Man-Intake",
            entity_ref=entity_ref,
            as_of=as_of,
            values=[],
        )
        extract_folder_module._write_result_json(
            doc_dir / "result.json",
            {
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
            },
        )
        return 0, "", ""

    monkeypatch.setattr(extract_folder_module, "_run_worker", fake_run_worker)


def test_documented_scan_commands_separate_distinct_funds_in_one_manager_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Running the INSTALL.txt scan commands on a multi-fund folder must not report false disagreements."""
    manager_dir = tmp_path / "MultiFund"
    manager_dir.mkdir()
    shutil.copy(offline_smoke.RI_PDF, manager_dir / "memo-2025-02-26-alpha.pdf")
    shutil.copy(offline_smoke.NJ_PDF, manager_dir / "nj-doi-2025-01-23-beta.pdf")
    (manager_dir / "blank.pdf").write_bytes(offline_smoke.EMPTY_PDF)
    fund_map = tmp_path / "fund-map.json"
    fund_map.write_text(
        json.dumps(
            {
                "funds": [
                    {"fund": "Alpha Fund", "match": ["alpha"]},
                    {"fund": "Beta Fund", "match": ["beta"]},
                ]
            }
        )
        + "\n",
        encoding="utf-8",
    )

    _install_fake_scan_worker(
        monkeypatch,
        {
            "memo-2025-02-26-alpha.pdf": [0.0155, 0.0135],
            "nj-doi-2025-01-23-beta.pdf": [0.017],
        },
        no_text_names={"blank.pdf"},
    )

    scan_lines = [
        line.strip()[1:].strip()
        for line in INSTALL_NOTE.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith(">") and "manager_mosaic.run" in line and "--scan" in line
    ]
    assert len(scan_lines) == 2

    for idx, command_line in enumerate(scan_lines):
        tokens = _tokenize_install_command(command_line)
        module_idx = tokens.index("manager_mosaic.run")
        out_dir = tmp_path / f"scan-out-{idx}"
        replacements = {
            "<manager folder>": str(manager_dir),
            "<folder>\\scan-out": str(out_dir),
            "<fund map>": str(fund_map),
        }
        argv = [replacements.get(tok, tok) for tok in tokens[module_idx + 1 :]]

        exit_code = run_module.main(argv)

        assert exit_code == 0
        captured = capsys.readouterr()
        assert captured.out.strip() == (
            "funds with a management fee stated in two or more documents: 0; "
            "of those disagreeing: 0; "
            "PDFs scanned: 3; "
            "skipped without a text layer: 1"
        )
        with (out_dir / "scan-detail.csv").open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        readable_rows = [row for row in rows if row["status"] == "ok"]
        assert {row["entity_ref"] for row in readable_rows} == {
            "fund:alpha_fund",
            "fund:beta_fund",
        }
        assert {row["fund_basis"] for row in readable_rows} == {"fund_map"}


def test_offline_smoke_runs_install_note_commands_and_catches_missing_fund_map(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """offline_smoke must derive commands from INSTALL.txt and catch false multi-fund disagreements."""
    same_fund_dir, same_fund_map = offline_smoke.build_manager_folder(tmp_path / "same")
    distinct_dir, distinct_map = offline_smoke.build_distinct_funds_folder(tmp_path / "distinct")

    _install_fake_scan_worker(
        monkeypatch,
        {
            "memo-2025-02-26-bpea-ix.pdf": [0.0155, 0.0135],
            "nj-doi-2025-01-23-bpea-ix.pdf": [0.017],
            "memo-2025-02-26-alpha.pdf": [0.0155, 0.0135],
            "nj-doi-2025-01-23-beta.pdf": [0.017],
        },
        no_text_names={"blank.pdf"},
    )

    for route in ("P", "A", "B"):
        same_cmd = offline_smoke.scan_command(
            "python",
            same_fund_dir,
            tmp_path / f"same-out-{route}",
            same_fund_map,
            route=route,
        )
        assert run_module.main(same_cmd[3:]) == 0
        assert capsys.readouterr().out.strip() == offline_smoke.EXPECTED_LINE

        distinct_cmd = offline_smoke.scan_command(
            "python",
            distinct_dir,
            tmp_path / f"distinct-out-{route}",
            distinct_map,
            route=route,
        )
        assert run_module.main(distinct_cmd[3:]) == 0
        assert capsys.readouterr().out.strip() == offline_smoke.EXPECTED_DISTINCT_FUNDS_LINE

    # Removing --fund-map from INSTALL.txt must flow through scan_command and fail the distinct-funds check.
    unmapped_install_note = INSTALL_NOTE.read_text(encoding="utf-8").replace(
        ' --fund-map "<fund map>"', ""
    )
    for route in ("P", "A", "B"):
        unmapped_cmd = offline_smoke.scan_command(
            "python",
            distinct_dir,
            tmp_path / f"unmapped-out-{route}",
            distinct_map,
            route=route,
            install_note=unmapped_install_note,
        )
        assert "--fund-map" not in unmapped_cmd
        assert run_module.main(unmapped_cmd[3:]) == 0
        output = capsys.readouterr().out.strip()
        assert output == offline_smoke.EXPECTED_LINE
        assert output != offline_smoke.EXPECTED_DISTINCT_FUNDS_LINE


def test_offline_smoke_main_fails_when_distinct_funds_report_disagreement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bundle = tmp_path / "mosaic-offline-py314-win_amd64.zip"
    portable = tmp_path / "mosaic-portable-py314-win_amd64.zip"
    bundle.write_bytes(b"")
    portable.write_bytes(b"")

    monkeypatch.setattr(
        offline_smoke,
        "run_smoke",
        lambda _bundle, _portable, firewall=False: {
            "P": offline_smoke.EXPECTED_LINE,
            "P_distinct": offline_smoke.EXPECTED_LINE,
            "A": offline_smoke.EXPECTED_LINE,
            "A_distinct": offline_smoke.EXPECTED_DISTINCT_FUNDS_LINE,
            "B": offline_smoke.EXPECTED_LINE,
            "B_distinct": offline_smoke.EXPECTED_DISTINCT_FUNDS_LINE,
        },
    )

    exit_code = offline_smoke.main(["--bundle", str(bundle)])

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "route P distinct-funds FAIL:" in out
    assert "route A distinct-funds pass:" in out
    assert "route B distinct-funds pass:" in out


def test_install_note_fund_map_example_separates_its_own_funds(tmp_path: Path) -> None:
    """The JSON fund-map example in INSTALL.txt must be valid and keep its own funds distinct."""
    note_text = INSTALL_NOTE.read_text(encoding="utf-8")
    json_lines = [
        line.strip() for line in note_text.splitlines() if line.strip().startswith('{"funds":')
    ]
    assert len(json_lines) == 1
    fund_map_path = tmp_path / "example-fund-map.json"
    fund_map_path.write_text(json_lines[0] + "\n", encoding="utf-8")

    fund_map = documents_module.load_fund_map(fund_map_path)
    assert fund_map is not None
    entries = fund_map["funds"]
    assert len(entries) >= 2

    resolved_refs: set[str] = set()
    for entry in entries:
        expected_name = entry["fund"]
        expected_ref = f"fund:{documents_module.fund_slug(expected_name)}"
        for fragment in entry["match"]:
            fund_name, entity_ref, basis = documents_module.resolve_fund(
                Path(f"memo-2025-02-26-{fragment}.pdf"),
                "ExampleManager",
                fund_map,
            )
            assert basis == "fund_map"
            assert fund_name == expected_name
            assert entity_ref == expected_ref
            resolved_refs.add(entity_ref)

    assert len(resolved_refs) == len(entries)


def test_offline_smoke_scan_command_rejects_unrecognized_placeholder() -> None:
    broken_note = INSTALL_NOTE.read_text(encoding="utf-8").replace("<fund map>", "<fund-map>")
    with pytest.raises(ValueError, match="unrecognized placeholder"):
        offline_smoke.scan_command(
            "python",
            Path("/tmp/mgr"),
            Path("/tmp/out"),
            Path("/tmp/map.json"),
            route="P",
            install_note=broken_note,
        )


def _write_synthetic_offline_zips(
    root: Path, install_note_text: str, *, tag: str = "py314"
) -> tuple[Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    rendered_note = build_offline_bundle.render_install_note(install_note_text, tag)
    bundle = root / f"mosaic-offline-{tag}-win_amd64.zip"
    portable = root / f"mosaic-portable-{tag}-win_amd64.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("INSTALL.txt", rendered_note)
        archive.writestr("wheelhouse/placeholder.whl", b"")
    with zipfile.ZipFile(portable, "w") as archive:
        archive.writestr("INSTALL.txt", rendered_note)
        archive.writestr("portable/python/python.exe", b"")
    return bundle, portable


def test_offline_smoke_run_smoke_uses_bundle_install_note_for_all_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """run_smoke must execute INSTALL.txt from each zip and fail when --fund-map is omitted."""
    _install_fake_scan_worker(
        monkeypatch,
        {
            "memo-2025-02-26-bpea-ix.pdf": [0.0155, 0.0135],
            "nj-doi-2025-01-23-bpea-ix.pdf": [0.017],
            "memo-2025-02-26-alpha.pdf": [0.0155, 0.0135],
            "nj-doi-2025-01-23-beta.pdf": [0.017],
        },
        no_text_names={"blank.pdf"},
    )

    def fake_run(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        del env
        if "manager_mosaic.run" in command:
            module_idx = command.index("manager_mosaic.run")
            exit_code = run_module.main(command[module_idx + 1 :])
            captured = capsys.readouterr()
            if exit_code != 0:
                raise RuntimeError(f"scan failed ({exit_code}): {captured.err}")
            return subprocess.CompletedProcess(command, 0, captured.out, captured.err)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(offline_smoke, "_run", fake_run)

    current_note = INSTALL_NOTE.read_text(encoding="utf-8")
    unmapped_note = current_note.replace(' --fund-map "<fund map>"', "")
    bad_bundle, _ = _write_synthetic_offline_zips(tmp_path / "bad", unmapped_note)
    assert offline_smoke.main(["--bundle", str(bad_bundle)]) == 1
    bad_out = capsys.readouterr().out
    for route in ("P", "A", "B"):
        assert f"route {route} pass: {offline_smoke.EXPECTED_LINE}" in bad_out
        assert f"route {route} distinct-funds FAIL: {offline_smoke.EXPECTED_LINE}" in bad_out

    good_bundle, _ = _write_synthetic_offline_zips(tmp_path / "good", current_note)
    assert offline_smoke.main(["--bundle", str(good_bundle)]) == 0
    good_out = capsys.readouterr().out
    expected_distinct_line = (
        "funds with a management fee stated in two or more documents: 0; "
        "of those disagreeing: 0; "
        "PDFs scanned: 3; "
        "skipped without a text layer: 1"
    )
    assert expected_distinct_line == offline_smoke.EXPECTED_DISTINCT_FUNDS_LINE
    for route in ("P", "A", "B"):
        assert f"route {route} pass: {offline_smoke.EXPECTED_LINE}" in good_out
        assert f"route {route} distinct-funds pass: {expected_distinct_line}" in good_out
