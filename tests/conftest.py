"""Shared pytest fixtures for Manager-Mosaic."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _producers_ready() -> bool:
    try:
        import deliverable_render.cli.render_html  # noqa: F401
        import doc_lineage.emit.reference_run  # noqa: F401
        import inv_man_intake.cli.ingest  # noqa: F401
    except ImportError:
        return False
    return True


def _ensure_producers_installed() -> None:
    if _producers_ready():
        return
    if os.environ.get("CI") == "true":
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "-r", "runner-requirements.txt"],
            cwd=REPO_ROOT,
        )
        import deliverable_render.cli.render_html  # noqa: F401
        import doc_lineage.emit.reference_run  # noqa: F401
        import inv_man_intake.cli.ingest  # noqa: F401

        return
    pytest.importorskip("doc_lineage.emit.reference_run")
    pytest.importorskip("inv_man_intake.cli.ingest")
    pytest.importorskip("deliverable_render.cli.render_html")


@pytest.fixture(scope="session")
def producers_installed() -> None:
    """Install Doc-Lineage (via Inv-Man-Intake extra) and Deliverable-Render when needed."""
    _ensure_producers_installed()


def test_producers_installed_fixture(producers_installed: None) -> None:
    del producers_installed
