"""Prove the offline bundle prints the scan line by routes A, B and P with no package download.

Run on Windows after ``scripts/build_offline_bundle.py``::

    python scripts/offline_smoke.py --bundle dist/mosaic-offline-py314-win_amd64.zip

Route A installs the wheelhouse into a fresh venv, route B installs it with ``--target`` into
a fresh folder, and route P runs the portable zip's ``python.exe``. Each route runs one scan
of a manager folder built from the two committed memos and must print ``EXPECTED_LINE``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = REPO_ROOT / "tests" / "fixtures" / "upstream"
RI_PDF = UPSTREAM / "doc-lineage-real-documents" / "source" / "bpea-ix-staff-memo.pdf"
NJ_PDF = UPSTREAM / "inv-man-intake-real-documents" / "source" / "nj-doi-2025-01-23-bpea-ix.pdf"
PACKAGES = ("manager-mosaic", "inv-man-intake", "doc-lineage", "deliverable-render")
EXPECTED_LINE = (
    "funds with a management fee stated in two or more documents: 1; "
    "of those disagreeing: 1; "
    "PDFs scanned: 3; "
    "skipped without a text layer: 1"
)

# One page, no text layer.
EMPTY_PDF = b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/MediaBox[0 0 612 792]/Parent 2 0 R/Contents 4 0 R>>endobj
4 0 obj<</Length 0>>stream
endstream
endobj
xref
0 5
0000000000 65535 f
0000000009 00000 n
0000000058 00000 n
0000000115 00000 n
0000000206 00000 n
trailer<</Size 5/Root 1 0 R>>
startxref
265
%%EOF
"""


# A proxy on the discard port refuses every connection pip and Git try to make.
DEAD_PROXY = "http://127.0.0.1:9"


def smoke_env(cache_dir: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return the environment for every smoke command: no index, no network, fresh cache.

    ``PIP_NO_INDEX`` alone still lets pip clone a direct Git URL, so HTTP(S) goes to a dead
    proxy, Git may use only ``file://``, and pip starts from an empty cache.
    """
    env = dict(os.environ)
    env["PIP_NO_INDEX"] = "1"
    env["PIP_CACHE_DIR"] = str(cache_dir)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        env[name] = DEAD_PROXY
    env.pop("NO_PROXY", None)
    env.pop("no_proxy", None)
    env["GIT_ALLOW_PROTOCOL"] = "file"
    if extra:
        env.update(extra)
    return env


# A raw-socket connection that ignores proxy variables; must fail once the firewall blocks.
PROBE_HOST = ("pypi.org", 443)
PROBE_CODE = "import socket; socket.create_connection(" + repr(PROBE_HOST) + ", timeout=10).close()"
RULE_PREFIX = "mosaic-offline-smoke"


def block_rule_commands(program: Path, index: int) -> list[str]:
    """Return the ``netsh`` command that blocks every outbound connection of ``program``."""
    return [
        "netsh",
        "advfirewall",
        "firewall",
        "add",
        "rule",
        f"name={RULE_PREFIX}-{index}",
        "dir=out",
        "action=block",
        f"program={program}",
        "enable=yes",
    ]


def block_network(programs: Sequence[Path]) -> None:
    """Turn the Windows firewall on and block outbound traffic for each program."""
    _run(["netsh", "advfirewall", "set", "allprofiles", "state", "on"], dict(os.environ))
    for index, program in enumerate(dict.fromkeys(p.resolve() for p in programs)):
        _run(block_rule_commands(program, index), dict(os.environ))


def git_programs() -> list[Path]:
    git = shutil.which("git")
    if git is None:
        return []
    exec_path = subprocess.run(
        [git, "--exec-path"], capture_output=True, text=True, check=False
    ).stdout.strip()
    programs = [Path(git)]
    for name in ("git-remote-https.exe", "git-remote-http.exe", "git.exe"):
        if exec_path and (Path(exec_path) / name).exists():
            programs.append(Path(exec_path) / name)
    return programs


def can_connect(python: str, env: dict[str, str]) -> bool:
    completed = subprocess.run(
        [python, "-c", PROBE_CODE], capture_output=True, text=True, env=env, check=False
    )
    return completed.returncode == 0


def route_a_commands(python: str, venv_dir: Path, wheelhouse: Path) -> list[list[str]]:
    venv_python = venv_dir / "Scripts" / "python.exe"
    if os.name != "nt":
        venv_python = venv_dir / "bin" / "python"
    return [
        [python, "-m", "venv", str(venv_dir)],
        [
            str(venv_python),
            "-m",
            "pip",
            "install",
            "--no-index",
            "--find-links",
            str(wheelhouse),
            *PACKAGES,
        ],
    ]


def route_b_commands(python: str, lib_dir: Path, wheelhouse: Path) -> list[list[str]]:
    return [
        [
            python,
            "-m",
            "pip",
            "install",
            "--no-index",
            "--find-links",
            str(wheelhouse),
            "--target",
            str(lib_dir),
            *PACKAGES,
        ],
    ]


def scan_command(python: str, manager_dir: Path, output_dir: Path, fund_map: Path) -> list[str]:
    return [
        python,
        "-m",
        "manager_mosaic.run",
        "--scan",
        str(manager_dir),
        "--output",
        str(output_dir),
        "--fund-map",
        str(fund_map),
    ]


def build_manager_folder(root: Path) -> tuple[Path, Path]:
    manager_dir = root / "EQT"
    manager_dir.mkdir(parents=True)
    shutil.copy(RI_PDF, manager_dir / "memo-2025-02-26-bpea-ix.pdf")
    shutil.copy(NJ_PDF, manager_dir / "nj-doi-2025-01-23-bpea-ix.pdf")
    (manager_dir / "blank.pdf").write_bytes(EMPTY_PDF)
    fund_map = root / "fund-map.json"
    payload = {"funds": [{"fund": "BPEA Private Equity Fund IX", "match": ["bpea-ix", "bpea"]}]}
    fund_map.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return manager_dir, fund_map


def _run(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(command, capture_output=True, text=True, env=env, check=False)
    if completed.returncode != 0:
        raise RuntimeError(
            f"command failed (exit {completed.returncode}): {' '.join(command)}\n"
            f"{completed.stdout}\n{completed.stderr}"
        )
    return completed


def _scan(python: str, work: Path, inputs: tuple[Path, Path], env: dict[str, str]) -> str:
    manager_dir, fund_map = inputs
    completed = _run(scan_command(python, manager_dir, work / "scan-out", fund_map), env)
    return completed.stdout.strip()


def _unzip(zip_path: Path, dest: Path) -> Path:
    dest.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(dest)
    return dest


def run_smoke(bundle: Path, portable: Path, firewall: bool = False) -> dict[str, str]:
    """Run routes A, B and P; with ``firewall``, first block every interpreter's network.

    The blocked interpreters are the build interpreter (routes A and B; a venv's
    ``python.exe`` on Windows starts it), the portable ``python.exe`` and Git. Each is then
    shown to be unable to open a raw socket, after the build interpreter has shown it could.
    """
    results: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="mosaic-offline-smoke-") as tmp:
        root = Path(tmp)
        inputs = build_manager_folder(root / "input")
        unzipped_p = _unzip(portable, root / "route-p" / "unzipped")
        portable_python = unzipped_p / "portable" / "python" / "python.exe"
        if firewall:
            if not can_connect(sys.executable, dict(os.environ)):
                raise RuntimeError(
                    f"control: {sys.executable} cannot reach {PROBE_HOST} before the block"
                )
            base = Path(getattr(sys, "_base_executable", sys.executable))
            block_network([Path(sys.executable), base, portable_python, *git_programs()])
            for python in (sys.executable, str(portable_python)):
                if can_connect(python, dict(os.environ)):
                    raise RuntimeError(f"{python} still reaches {PROBE_HOST} after the block")
            results["network"] = f"blocked: {PROBE_HOST[0]}:{PROBE_HOST[1]} unreachable"

        work = root / "route-a"
        wheelhouse = _unzip(bundle, work / "unzipped") / "wheelhouse"
        env = smoke_env(root / "pip-cache-a")
        commands = route_a_commands(sys.executable, work / "mosaic-env", wheelhouse)
        for command in commands:
            _run(command, env)
        if firewall and can_connect(commands[1][0], dict(os.environ)):
            raise RuntimeError(f"{commands[1][0]} still reaches {PROBE_HOST} after the block")
        results["A"] = _scan(commands[1][0], work, inputs, env)

        work = root / "route-b"
        wheelhouse = _unzip(bundle, work / "unzipped") / "wheelhouse"
        lib_dir = work / "mosaic-lib"
        for command in route_b_commands(sys.executable, lib_dir, wheelhouse):
            _run(command, smoke_env(root / "pip-cache-b"))
        env = smoke_env(root / "pip-cache-b", {"PYTHONPATH": str(lib_dir)})
        results["B"] = _scan(sys.executable, work, inputs, env)

        work = root / "route-p"
        results["P"] = _scan(str(portable_python), work, inputs, smoke_env(root / "pip-cache-p"))
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument(
        "--portable",
        type=Path,
        default=None,
        help="Portable zip (defaults to the mosaic-portable-* zip beside --bundle).",
    )
    parser.add_argument(
        "--block-network",
        action="store_true",
        help="Windows only: block the interpreters' and Git's outbound traffic with the "
        "firewall and prove it before installing (needs administrator rights).",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    bundle = args.bundle.resolve()
    portable = (
        args.portable.resolve()
        if args.portable is not None
        else bundle.with_name(bundle.name.replace("mosaic-offline-", "mosaic-portable-", 1))
    )

    try:
        results = run_smoke(bundle, portable, firewall=args.block_network)
    except (RuntimeError, OSError) as exc:
        print(f"smoke failed: {exc}")
        return 1

    if "network" in results:
        print(f"network {results['network']}")
    failed = False
    for route in ("P", "A", "B"):
        line = results[route]
        status = "pass" if line == EXPECTED_LINE else "FAIL"
        failed = failed or status == "FAIL"
        print(f"route {route} {status}: {line}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
