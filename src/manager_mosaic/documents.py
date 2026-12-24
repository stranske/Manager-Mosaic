"""PDF discovery, hashing, fund resolution, and as-of date inference."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

WORKER_VERSION = "3"

_FILENAME_DATE = re.compile(r"(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})|(?P<compact>\d{8})")
_YEAR_FOLDER = re.compile(r"^(?P<year>\d{4})$")
_COVER_PAGE_LIMIT = 2
_AS_OF_LABEL = r"(?i)\b(?:as\s+of|report\s+date|date\s+of\s+report)\s*[:\-]?\s*"
_MONTH_NAME = (
    r"January|February|March|April|May|June|July|August|September|October|November|December"
    r"|Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
)
_PRINTED_AS_OF_ISO = re.compile(_AS_OF_LABEL + r"(?P<iso>\d{4}-\d{2}-\d{2})\b")
_PRINTED_AS_OF_NAMED = re.compile(
    _AS_OF_LABEL
    + r"(?:"
    + r"(?P<month>"
    + _MONTH_NAME
    + r")\s+(?P<day>\d{1,2}),?\s+(?P<year>\d{4})"
    + r"|(?P<day2>\d{1,2})\s+(?P<month2>"
    + _MONTH_NAME
    + r")\s+(?P<year2>\d{4})"
    + r")"
)
_MONTH_LOOKUP: dict[str, int] = {}
for _month_index in range(1, 13):
    for _fmt in ("%B", "%b"):
        _MONTH_LOOKUP[datetime(2000, _month_index, 1).strftime(_fmt).casefold()] = _month_index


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


def _month_from_name(name: str) -> int | None:
    return _MONTH_LOOKUP.get(name.casefold())


def extract_printed_as_of(text: str) -> str | None:
    """Return an ISO calendar date from labeled as-of/report text, if unambiguous."""
    if not text.strip():
        return None
    for match in _PRINTED_AS_OF_ISO.finditer(text):
        iso = match.group("iso")
        year, month, day = (int(part) for part in iso.split("-"))
        valid = _valid_calendar_date(year, month, day)
        if valid is not None:
            return valid
    for match in _PRINTED_AS_OF_NAMED.finditer(text):
        month_name = match.group("month") or match.group("month2")
        day_raw = match.group("day") or match.group("day2")
        year_raw = match.group("year") or match.group("year2")
        if month_name is None or day_raw is None or year_raw is None:
            continue
        month_num = _month_from_name(month_name)
        if month_num is None:
            continue
        valid = _valid_calendar_date(int(year_raw), month_num, int(day_raw))
        if valid is not None:
            return valid
    return None


def cover_text_from_ingest_dir(ingest_dir: Path) -> str:
    """Join recovered text from the first pages produced by doc_lineage ingest."""
    segments_path = ingest_dir / "segments.json"
    if not segments_path.is_file():
        return ""
    try:
        payload = json.loads(segments_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return ""
    segments = payload.get("segments")
    if not isinstance(segments, list):
        return ""
    parts: list[str] = []
    for segment in sorted(
        segments,
        key=lambda item: (
            item.get("page", 0) if isinstance(item, dict) else 0,
            item.get("order", 0) if isinstance(item, dict) else 0,
        ),
    ):
        if not isinstance(segment, dict):
            continue
        page = segment.get("page")
        if isinstance(page, int) and page > _COVER_PAGE_LIMIT:
            continue
        text = segment.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text)
    return "\n".join(parts)


def recover_cover_text(pdf_path: Path) -> str | None:
    """Recover first-page text from a PDF, or ``None`` when ingest fails."""
    try:
        from doc_lineage.ingest import ingest_document
    except ImportError:
        return None
    with tempfile.TemporaryDirectory(prefix="mosaic-cover-text-") as tmp:
        ingest_dir = Path(tmp)
        try:
            ingest_document(
                pdf_path,
                output_dir=ingest_dir,
                allow_docling=False,
                ocr_enabled=False,
            )
        except ValueError:
            return None
        text = cover_text_from_ingest_dir(ingest_dir)
        return text if text.strip() else None


def resolve_as_of_for_document(path: Path, relative_path: Path) -> tuple[str, str]:
    """Prefer a printed document date, else filename, year folder, then mtime."""
    cover_text = recover_cover_text(path)
    if cover_text is not None:
        printed = extract_printed_as_of(cover_text)
        if printed is not None:
            return printed, "document_text"
    return resolve_as_of(path, relative_path)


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
