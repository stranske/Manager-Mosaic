"""Build the offline wheel bundle and the portable Windows folder for one Python version.

Run with the interpreter the bundle is for::

    python scripts/build_offline_bundle.py --out dist

Writes ``mosaic-offline-<python_tag>-win_amd64.zip`` (wheelhouse plus INSTALL.txt) and
``mosaic-portable-<python_tag>-win_amd64.zip`` (python.org embeddable Python with every
package installed beside it, plus INSTALL.txt), and prints one line per zip.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import os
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


_DIRECT_URL_REQUIRES = re.compile(
    r"^Requires-Dist:\s*(?P<name>[A-Za-z0-9][A-Za-z0-9_.\-]*)(?P<extras>\[[^\]]*\])?"
    r"\s*@\s*\S+(?P<rest>.*)$"
)


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def offline_metadata(text: str, versions: dict[str, str]) -> tuple[str, list[str]]:
    """Pin each ``name @ <url>`` Requires-Dist to the wheelhouse's version of ``name``.

    pip follows a direct URL in a wheel's metadata instead of using ``--find-links``, so a
    wheel that keeps one needs Git and the network to install. Returns the new metadata
    text and one ``old -> new`` line per rewritten requirement. A name with no wheel in
    ``versions`` is left unchanged and reported as ``kept (no wheel built): <line>``; it can
    only belong to an extra that the bundle does not install, which the smoke test proves by
    installing with the network blocked.
    """
    changes: list[str] = []
    lines = text.split("\n")
    for index, line in enumerate(lines):
        match = _DIRECT_URL_REQUIRES.match(line.rstrip("\r"))
        if not match:
            continue
        version = versions.get(normalize_name(match["name"]))
        if version is None:
            changes.append(f"kept (no wheel built): {line.rstrip()}")
            continue
        new = f"Requires-Dist: {match['name']}{match['extras'] or ''}=={version}{match['rest']}"
        changes.append(f"{line.rstrip()} -> {new}")
        lines[index] = new + ("\r" if line.endswith("\r") else "")
    return "\n".join(lines), changes


def _record_hash(data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return f"sha256={digest.decode('ascii')}"


def make_wheels_offline(wheelhouse: Path) -> list[str]:
    """Rewrite direct-URL dependencies in every wheel of ``wheelhouse``; return the changes."""
    wheels = sorted(wheelhouse.glob("*.whl"))
    versions = {normalize_name(w.name.split("-")[0]): w.name.split("-")[1] for w in wheels}
    provenance: list[str] = []
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            items = [(info, archive.read(info)) for info in archive.infolist()]
        metadata_name = next(
            (
                i.filename
                for i, _ in items
                if re.fullmatch(r"[^/]+\.dist-info/METADATA", i.filename)
            ),
            None,
        )
        if metadata_name is None:
            continue
        old = {i.filename: d for i, d in items}[metadata_name]
        new_text, changes = offline_metadata(old.decode("utf-8"), versions)
        if new_text == old.decode("utf-8"):
            provenance.extend(f"{wheel.name}: {change}" for change in changes)
            continue
        new = new_text.encode("utf-8")
        record_name = metadata_name.rsplit("/", 1)[0] + "/RECORD"
        rewritten: list[tuple[zipfile.ZipInfo, bytes]] = []
        for info, data in items:
            if info.filename == metadata_name:
                data = new
            elif info.filename == record_name:
                record = [
                    (
                        f"{metadata_name},{_record_hash(new)},{len(new)}"
                        if row.split(",", 1)[0] == metadata_name
                        else row
                    )
                    for row in data.decode("utf-8").splitlines()
                ]
                data = ("\n".join(record) + "\n").encode("utf-8")
            rewritten.append((info, data))
        tmp = wheel.with_suffix(".tmp")
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for info, data in rewritten:
                archive.writestr(info, data)
        tmp.replace(wheel)
        provenance.extend(f"{wheel.name}: {change}" for change in changes)
    return provenance


def _zip_dir(zip_path: Path, entries: list[tuple[Path, str]]) -> None:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for source, arcname in entries:
            if source.is_dir():
                for path in sorted(source.rglob("*")):
                    if path.is_file():
                        archive.write(path, f"{arcname}/{path.relative_to(source).as_posix()}")
            else:
                archive.write(source, arcname)


def pip_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Return ``base`` with ``core.longpaths=true`` added for the Git clones pip runs.

    The Workflows repository holds paths past Windows' 260-character limit, so pip's clone
    of ``stranske-pdf-extract`` under the temp folder fails without it.
    """
    env = dict(os.environ if base is None else base)
    count = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    env[f"GIT_CONFIG_KEY_{count}"] = "core.longpaths"
    env[f"GIT_CONFIG_VALUE_{count}"] = "true"
    env["GIT_CONFIG_COUNT"] = str(count + 1)
    return env


def _run_pip(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pip", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=pip_env(),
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
    if wheelhouse.exists():
        shutil.rmtree(wheelhouse)

    completed = _run_pip(
        ["wheel", ".", "-r", str(RUNNER_REQUIREMENTS), "--wheel-dir", str(wheelhouse)]
    )
    if completed.returncode != 0:
        _report_pip_failure("pip wheel", completed)
        return 1
    provenance = make_wheels_offline(wheelhouse)
    if provenance:
        (wheelhouse / "PROVENANCE.txt").write_text(
            "Direct-URL requirements pinned to the wheel built from that URL"
            " (or kept when no wheel was built for them):\n"
            + "".join(f"{line}\n" for line in provenance),
            encoding="utf-8",
        )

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
