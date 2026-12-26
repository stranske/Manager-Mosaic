"""Tests for deliberate-break gate helpers."""

from __future__ import annotations

import sys

from scripts.check_deliberate_break import _pytest_command, parse_deliberate_break_spec


def test_parse_deliberate_break_spec_reads_pytest_node_id() -> None:
    body = """\
<!-- deliberate-break: test=tests/test_refresh_upstream_fixtures.py::test_failed_pins_write_rolls_back_fixture_dir test-file=tests/test_refresh_upstream_fixtures.py break-file=scripts/refresh_upstream_fixtures.py -->

### Acceptance Criteria

- [ ] Named test: `tests/test_refresh_upstream_fixtures.py::test_failed_pins_write_rolls_back_fixture_dir` asserts exit code `1`.
- [ ] Deliberate-break and revert: put the old behaviour back (replacing target_dir without rollback when _write_pins fails), see the named test fail, revert.

In `scripts/refresh_upstream_fixtures.py:220-230`, coordinate rollback.
"""
    spec = parse_deliberate_break_spec(body)
    assert spec is not None
    assert (
        spec.test_id
        == "tests/test_refresh_upstream_fixtures.py::test_failed_pins_write_rolls_back_fixture_dir"
    )
    assert spec.test_file == "tests/test_refresh_upstream_fixtures.py"
    assert spec.break_file == "scripts/refresh_upstream_fixtures.py"


def test_pytest_command_clears_addopts() -> None:
    command = _pytest_command("tests/test_example.py::test_gate")
    assert "-o" in command
    assert "addopts=" in command
    assert command[0] == sys.executable
    assert command[1:4] == ("-m", "pytest", "tests/test_example.py::test_gate")


def test_parse_deliberate_break_spec_reads_explicit_marker_for_issue_265() -> None:
    body = """\
<!-- deliberate-break: test=tests/test_extract_folder.py::test_printed_document_date_beats_mtime_and_folder test-file=tests/test_extract_folder.py break-file=src/manager_mosaic/documents.py -->

#### Acceptance criteria
- [x] Named test: `tests/test_extract_folder.py::test_printed_document_date_beats_mtime_and_folder` asserts behavior.
- [x] Deliberate-break and revert: put the old behaviour back, see the named test fail, revert.
"""
    spec = parse_deliberate_break_spec(body)
    assert spec is not None
    assert spec.test_id == (
        "tests/test_extract_folder.py::test_printed_document_date_beats_mtime_and_folder"
    )
    assert spec.test_file == "tests/test_extract_folder.py"
    assert spec.break_file == "src/manager_mosaic/documents.py"


def test_parse_deliberate_break_spec_fallback_never_misreads_node_id_issue_281() -> None:
    # The prose fallback belongs to the synced parser and changes between Workflows syncs: one
    # generation returns None here, a later one returns a spec. Pinning either result made sync
    # PRs fail `summary` (#281, #282). This repo relies only on the cited node id never being
    # misread; it relies on the explicit marker (tested above) for an exact spec.
    body = """\
### Acceptance Criteria

- [ ] Named test: `tests/test_refresh_upstream_fixtures.py::test_failed_pins_write_rolls_back_fixture_dir` asserts exit code `1`.
- [ ] Deliberate-break and revert: put the old behaviour back (replacing target_dir without rollback when _write_pins fails), see the named test fail, revert.

In `scripts/refresh_upstream_fixtures.py:220-230`, coordinate rollback.
"""
    spec = parse_deliberate_break_spec(body)
    assert spec is None or (spec.test_id, spec.test_file) == (
        "tests/test_refresh_upstream_fixtures.py::test_failed_pins_write_rolls_back_fixture_dir",
        "tests/test_refresh_upstream_fixtures.py",
    )


def test_parse_deliberate_break_spec_skips_apostrophe_prose_before_explicit_marker() -> None:
    body = """\
### Acceptance Criteria

- [ ] Deliberate-break: revert won't change the result

<!-- deliberate-break: test=tests/test_extract_folder.py::test_printed_document_date_beats_mtime_and_folder test-file=tests/test_extract_folder.py break-file=src/manager_mosaic/documents.py -->
"""
    spec = parse_deliberate_break_spec(body)
    assert spec is not None
    assert spec.test_id == (
        "tests/test_extract_folder.py::test_printed_document_date_beats_mtime_and_folder"
    )
    assert spec.test_file == "tests/test_extract_folder.py"
    assert spec.break_file == "src/manager_mosaic/documents.py"


def test_parse_deliberate_break_spec_fallback_reads_named_test_with_function() -> None:
    body = """\
### Acceptance Criteria

- [ ] Named test: `tests/test_example.py` with `test_example`
- [ ] Deliberate-break: revert `scripts/example.py`
"""
    spec = parse_deliberate_break_spec(body)
    assert spec is not None
    assert spec.test_id == "tests/test_example.py::test_example"
    assert spec.test_file == "tests/test_example.py"
    assert spec.break_file == "scripts/example.py"
