"""PDF discovery, hashing, fund resolution, and as-of date inference."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

WORKER_VERSION = "2"

_FILENAME_DATE = re.compile(r"(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})|(?P<compact>\d{8})")
_YEAR_FOLDER = re.compile(r"^(?P<year>\d{4})$")


def find_pdfs(root: Path) -> list[Path]:
    """Return PDF files under ``root``, sorted, without following symlinks."""
    pdf_root = root.expanduser().resolve()
    paths: list[Path] = []
    for path in sorted(pdf_root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        name = path.name
        if name.startswith("~$") or name.startswith("."):
            continue
        if path.suffix.casefold() != ".pdf":
            continue
        try:
            relative = path.relative_to(pdf_root)
        except ValueError:
            continue
        if any(part.startswith(".") or part.startswith("~$") for part in relative.parts[:-1]):
            continue
        paths.append(path)
    return paths


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def group_by_content(paths: list[Path]) -> dict[str, list[Path]]:
    grouped: dict[str, list[Path]] = {}
    for path in paths:
        digest = sha256_file(path)
        grouped.setdefault(digest, []).append(path)
    return grouped


def fund_slug(name: str) -> str:
    lowered = name.casefold()
    return re.sub(r"[^a-z0-9]+", "_", lowered).strip("_")


def load_fund_map(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("fund map must be a JSON object")
    unknown = set(payload) - {"funds"}
    if unknown:
        raise ValueError(f"unknown keys in fund map: {sorted(unknown)}")
    return payload


def resolve_fund(
    relative_path: Path,
    manager_name: str,
    fund_map: dict[str, Any] | None,
    *,
    default_entity_ref: str | None = None,
) -> tuple[str, str, str]:
    """Return ``(fund_name, entity_ref, fund_basis)``."""
    rel_text = relative_path.as_posix().casefold()
    if fund_map is not None:
        funds = fund_map.get("funds")
        if isinstance(funds, list):
            for entry in funds:
                if not isinstance(entry, dict):
                    continue
                fund_name = entry.get("fund")
                matches = entry.get("match")
                if not isinstance(fund_name, str) or not isinstance(matches, list):
                    continue
                for fragment in matches:
                    if isinstance(fragment, str) and fragment.casefold() in rel_text:
                        slug = fund_slug(fund_name)
                        return fund_name, f"fund:{slug}", "fund_map"
    if default_entity_ref is not None:
        return manager_name, default_entity_ref, "manager_folder"
    slug = fund_slug(manager_name)
    if not slug:
        suffix = hashlib.sha256(manager_name.encode("utf-8")).hexdigest()[:8]
        slug = f"manager_{suffix}"
    return manager_name, f"fund:{slug}", "manager_folder"


def _valid_calendar_date(year: int, month: int, day: int) -> str | None:
    try:
        parsed = datetime(year, month, day, tzinfo=UTC)
    except ValueError:
        return None
    return parsed.date().isoformat()


def resolve_as_of(path: Path, relative_path: Path) -> tuple[str, str]:
    """Return ``(YYYY-MM-DD, basis)`` using filename, year folder, then mtime."""
    name = path.name
    for match in _FILENAME_DATE.finditer(name):
        compact = match.group("compact")
        if compact is not None:
            year = int(compact[:4])
            month = int(compact[4:6])
            day = int(compact[6:8])
        else:
            year = int(match.group("y"))
            month = int(match.group("m"))
            day = int(match.group("d"))
        iso = _valid_calendar_date(year, month, day)
        if iso is not None:
            return iso, "filename"

    for part in relative_path.parts:
        year_match = _YEAR_FOLDER.match(part)
        if year_match is None:
            continue
        year = int(year_match.group("year"))
        if 1990 <= year <= 2100:
            return f"{year}-12-31", "year_folder"

    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).date()
    return mtime.isoformat(), "file_mtime"
