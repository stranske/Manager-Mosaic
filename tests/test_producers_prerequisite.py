"""Tests for producer prerequisite setup and validation."""

from __future__ import annotations

import importlib
import sys
from types import ModuleType

import pytest

# Import the helper functions from conftest
from tests.conftest import (
    _PRODUCER_MODULES,
    _ensure_producers_installed,
    _producers_ready,
)


def test_producers_installed_fixture(producers_installed: None) -> None:
    """Session fixture installs or skips producers before acceptance tests run."""
    del producers_installed
    assert _producers_ready()


def test_producers_ready_false_when_one_submodule_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that _producers_ready returns False when one submodule import fails."""
    stub = ModuleType("producer_stub")

    def import_module(name: str, package: str | None = None) -> ModuleType:
        del package
        if name == "doc_lineage.emit.reference_run":
            raise ImportError("simulated missing submodule")
        if name in _PRODUCER_MODULES:
            return stub
        return importlib.__import__(name)

    monkeypatch.setattr(importlib, "import_module", import_module)
    assert not _producers_ready()


def test_producers_ready_true_when_all_submodules_importable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that _producers_ready returns True when all submodules import successfully."""
    stub = ModuleType("producer_stub")
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name, package=None: (
            stub if name in _PRODUCER_MODULES else importlib.__import__(name)
        ),
    )
    assert _producers_ready()


def test_ensure_producers_importorskip_when_missing_outside_ci(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that _ensure_producers_installed raises pytest.skip.Exception via importorskip when missing outside CI."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("ORCH_LOCAL_RUNTIME", raising=False)
    monkeypatch.delenv("ORCH_STATE_DIR", raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setattr(sys.modules["tests.conftest"], "_producers_ready", lambda: False)

    def fail_importorskip(module: str, **kwargs: object) -> None:
        del kwargs
        raise pytest.skip.Exception(f"missing {module}")

    monkeypatch.setattr(pytest, "importorskip", fail_importorskip)
    with pytest.raises(pytest.skip.Exception):
        _ensure_producers_installed()


def test_ensure_producers_skips_when_one_submodule_import_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that _ensure_producers_installed skips when package roots import but one required submodule does not.

    This tests the end-to-end case where:
    - The producer packages are installed (package root imports succeed)
    - But one required submodule raises ImportError
    - Outside CI, this should cause pytest.importorskip to be called and raise pytest.skip.Exception
    """
    # Create stubs for the modules that succeed
    stub_success = ModuleType("producer_stub_success")

    # Create a stub that will be used by importlib.import_module
    original_import = importlib.import_module

    def patched_import_module(name: str, package: str | None = None) -> ModuleType:
        del package
        # Two modules succeed - return stub and add to sys.modules
        if name in ("deliverable_render.cli.render_html", "inv_man_intake.cli.ingest"):
            if name not in sys.modules:
                sys.modules[name] = stub_success
            return stub_success
        # One module fails
        if name == "doc_lineage.emit.reference_run":
            raise ImportError("simulated missing submodule")
        # For any other import, use the real import
        return original_import(name)

    monkeypatch.setattr(importlib, "import_module", patched_import_module)

    # We're outside CI and outside runtime acceptance.
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("ORCH_LOCAL_RUNTIME", raising=False)
    monkeypatch.delenv("ORCH_STATE_DIR", raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)

    # Clear any cached imports for the producer modules
    for module_name in _PRODUCER_MODULES:
        parts = module_name.split(".")
        for i in range(1, len(parts) + 1):
            partial = ".".join(parts[:i])
            if partial in sys.modules:
                del sys.modules[partial]

    # Call _ensure_producers_installed and expect it to raise pytest.skip.Exception
    # because it will iterate through _PRODUCER_MODULES and one will fail
    with pytest.raises(pytest.skip.Exception):
        _ensure_producers_installed()
