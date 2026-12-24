"""Tests for deliberate-break gate helpers."""

from __future__ import annotations

import sys

from scripts.check_deliberate_break import _fallback_marker, _pytest_command


def test_pytest_command_clears_addopts() -> None:
    command = _pytest_command("tests/test_example.py::test_gate")
    assert "-o" in command
    assert "addopts=" in command
    assert command[0] == sys.executable
    assert command[1:4] == ("-m", "pytest", "tests/test_example.py::test_gate")


def test_fallback_marker_parses_pytest_node_id_and_src_break_file() -> None:
    section = (
        "- [ ] Named test: `tests/test_extract_folder.py::test_printed_document_date_beats_mtime_and_folder` "
        "asserts behavior.\n"
        "- [ ] Deliberate-break and revert: put the old behaviour back "
        "(skipping printed-date extraction), see the named test fail, revert.\n"
    )
    markdown = (
        section
        + "\n"
        + "In `src/manager_mosaic/documents.py:113-139`, inspect recovered document text.\n"
    )
    spec = _fallback_marker(section, markdown)
    assert spec is not None
    assert spec.test_id == (
        "tests/test_extract_folder.py::test_printed_document_date_beats_mtime_and_folder"
    )
    assert spec.test_file == "tests/test_extract_folder.py"
    assert spec.break_file == "src/manager_mosaic/documents.py"
