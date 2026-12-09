"""Tests for deliberate-break gate helpers."""

from __future__ import annotations

import sys

import pytest

from scripts.check_deliberate_break import (
    _parse_key_values,
    _pytest_command,
    parse_deliberate_break_spec,
)


def test_pytest_command_clears_addopts() -> None:
    command = _pytest_command("tests/test_example.py::test_gate")
    assert "-o" in command
    assert "addopts=" in command
    assert command[0] == sys.executable
    assert command[1:4] == ("-m", "pytest", "tests/test_example.py::test_gate")


def test_parse_key_values_normalizes_keys() -> None:
    values = _parse_key_values("TEST_FILE=path.py test=node::case")
    assert values == {"test-file": "path.py", "test": "node::case"}


def test_parse_key_values_malformed_prose_returns_empty() -> None:
    assert _parse_key_values("Deliberate-break: revert the example branch") == {}


def test_parse_key_values_malformed_quoted_assignments_raise() -> None:
    body = '"test=tests/t.py::test_x" "test-file=tests/t.py" "break-file=src/x.py" "command=pytest'
    with pytest.raises(ValueError, match="unbalanced quote"):
        _parse_key_values(body)


def test_parse_key_values_malformed_unquoted_assignments_raise() -> None:
    with pytest.raises(ValueError, match="unbalanced quote"):
        _parse_key_values('test-file=tests/t.py "break-file=src/x.py')


def test_explicit_marker_skips_prose_then_parses_marker() -> None:
    markdown = """\
## Acceptance Criteria

- Deliberate-break: revert the deliberate N816 regression in automation paths.

deliberate-break: test=tests/test_sync_exception_tuple_naming.py::test_synced_exception_groups_pass_ruff_pep8_naming test-file=tests/test_sync_exception_tuple_naming.py break-file=tools/llm_provider.py
"""
    spec = parse_deliberate_break_spec(markdown)
    assert spec is not None
    assert spec.test_id.endswith("test_synced_exception_groups_pass_ruff_pep8_naming")
    assert spec.test_file == "tests/test_sync_exception_tuple_naming.py"
    assert spec.break_file == "tools/llm_provider.py"
