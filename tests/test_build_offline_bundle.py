"""Tests for the offline wheel bundle, the portable Windows folder and their INSTALL note."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from types import ModuleType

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


def test_report_pip_failure_prints_last_20_lines_and_package(capsys) -> None:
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
