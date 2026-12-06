"""Tests for the offline wheel bundle, the portable Windows folder and their INSTALL note."""

from __future__ import annotations

import importlib.util
import re
import sys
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
    assert offline_smoke.smoke_env()["PIP_NO_INDEX"] == "1"
