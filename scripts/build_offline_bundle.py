"""Build the offline wheel bundle and the portable Windows folder for one Python version.

Run with the interpreter the bundle is for::

    python scripts/build_offline_bundle.py --out dist

Writes ``mosaic-offline-<python_tag>-win_amd64.zip`` (wheelhouse plus INSTALL.txt) and
``mosaic-portable-<python_tag>-win_amd64.zip`` (python.org embeddable Python with every
package installed beside it, plus INSTALL.txt), and prints one line per zip.
"""

from __future__ import annotations

import argparse
import io
import platform
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_NOTE = REPO_ROOT / "docs" / "offline" / "INSTALL.txt"
RUNNER_REQUIREMENTS = REPO_ROOT / "runner-requirements.txt"
PLATFORM_TAG = "win_amd64"
PACKAGES = ("manager-mosaic", "inv-man-intake", "doc-lineage", "deliverable-render")
EMBED_URL = "https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip"

_PACKAGE_ERROR_PATTERNS = (
    re.compile(r"Failed building wheel for ([A-Za-z0-9_.\-]+)"),
    re.compile(r"Failed to build ([A-Za-z0-9_.\-]+)"),
    re.compile(r"No matching distribution found for ([A-Za-z0-9_.\-]+)"),
    re.compile(r"Could not find a version that satisfies the requirement ([A-Za-z0-9_.\-]+)"),
    re.compile(r"Could not build wheels for ([A-Za-z0-9_.\-]+)"),
)


def python_tag(version_info: Sequence[int] | None = None) -> str:
    """Return ``py313``-style tag for ``version_info`` (defaults to this interpreter)."""
    major, minor = tuple(version_info if version_info is not None else sys.version_info)[:2]
    return f"py{major}{minor}"


def bundle_name(tag: str) -> str:
    return f"mosaic-offline-{tag}-{PLATFORM_TAG}.zip"


def portable_name(tag: str) -> str:
    return f"mosaic-portable-{tag}-{PLATFORM_TAG}.zip"


def render_install_note(text: str, tag: str) -> str:
    return text.replace("{python_tag}", tag)


def rewrite_pth(text: str) -> list[str]:
    """Return the lines of an embeddable ``python3XY._pth`` that also imports site-packages.

    Keeps the ``python3XY.zip`` entry of the shipped file and lists ``.``,
    ``Lib\\site-packages`` and ``import site``.
    """
    zip_lines = [
        line.strip() for line in text.splitlines() if re.fullmatch(r"python3\d+\.zip", line.strip())
    ]
    if not zip_lines:
        raise ValueError("shipped _pth file names no python3XY.zip")
    return [zip_lines[0], ".", "Lib\\site-packages", "import site"]


def first_failing_package(output: str) -> str:
    for pattern in _PACKAGE_ERROR_PATTERNS:
        match = pattern.search(output)
        if match:
            return match.group(1).rstrip(".,;:")
    return "unknown"


def _zip_dir(zip_path: Path, entries: list[tuple[Path, str]]) -> None:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for source, arcname in entries:
            if source.is_dir():
                for path in sorted(source.rglob("*")):
                    if path.is_file():
                        archive.write(path, f"{arcname}/{path.relative_to(source).as_posix()}")
            else:
                archive.write(source, arcname)


def _run_pip(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pip", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _report_pip_failure(step: str, completed: subprocess.CompletedProcess[str]) -> None:
    output = (completed.stdout or "") + (completed.stderr or "")
    print(f"error: {step} failed (exit {completed.returncode}); last 20 lines:")
    for line in output.splitlines()[-20:]:
        print(line)
    print(f"first package named in the error: {first_failing_package(output)}")


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed python.org URL
        return response.read()


def build(out_dir: Path) -> int:
    tag = python_tag()
    out_dir.mkdir(parents=True, exist_ok=True)
    wheelhouse = out_dir / "wheelhouse"

    completed = _run_pip(
        ["wheel", ".", "-r", str(RUNNER_REQUIREMENTS), "--wheel-dir", str(wheelhouse)]
    )
    if completed.returncode != 0:
        _report_pip_failure("pip wheel", completed)
        return 1

    install_txt = out_dir / "INSTALL.txt"
    install_txt.write_text(
        render_install_note(INSTALL_NOTE.read_text(encoding="utf-8"), tag), encoding="utf-8"
    )

    bundle_zip = out_dir / bundle_name(tag)
    _zip_dir(bundle_zip, [(wheelhouse, "wheelhouse"), (install_txt, "INSTALL.txt")])
    wheel_count = len(list(wheelhouse.glob("*.whl")))

    version = platform.python_version()
    url = EMBED_URL.format(version=version)
    try:
        payload = _download(url)
    except urllib.error.HTTPError as exc:
        print(f"error: download failed: {url} HTTP {exc.code}")
        return 1
    except urllib.error.URLError as exc:
        print(f"error: download failed: {url} HTTP none ({exc.reason})")
        return 1

    portable = out_dir / "portable"
    python_dir = portable / "python"
    if portable.exists():
        shutil.rmtree(portable)
    python_dir.mkdir(parents=True)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        archive.extractall(python_dir)

    site_packages = python_dir / "Lib" / "site-packages"
    completed = _run_pip(
        [
            "install",
            "--no-index",
            "--find-links",
            str(wheelhouse),
            "--target",
            str(site_packages),
            *PACKAGES,
        ]
    )
    if completed.returncode != 0:
        _report_pip_failure("pip install --target", completed)
        return 1

    pth_files = sorted(python_dir.glob("python3*._pth"))
    if not pth_files:
        print(f"error: no python3XY._pth in {url}")
        return 1
    pth = pth_files[0]
    pth.write_text("\r\n".join(rewrite_pth(pth.read_text(encoding="utf-8"))) + "\r\n")

    portable_zip = out_dir / portable_name(tag)
    _zip_dir(portable_zip, [(portable, "portable"), (install_txt, "INSTALL.txt")])

    print(f"bundle {bundle_zip.name}: wheels {wheel_count}, bytes {bundle_zip.stat().st_size}")
    print(f"portable {portable_zip.name}: bytes {portable_zip.stat().st_size}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(list(argv) if argv is not None else None)
    return build(args.out.resolve())


if __name__ == "__main__":
    raise SystemExit(main())
