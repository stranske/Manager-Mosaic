"""PDF discovery, hashing, fund resolution, and as-of date inference."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

WORKER_VERSION = "3"
COVER_DATE_RESOLVER_VERSION = "2"

logger = logging.getLogger(__name__)

_FILENAME_DATE = re.compile(r"(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})|(?P<compact>\d{8})")
_YEAR_FOLDER = re.compile(r"^(?P<year>\d{4})$")
_ISO_DATE_RE = re.compile(r"^(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})$")
_COVER_PAGE_LIMIT = 2
_NO_TEXT_PREFIX = "no text segments recovered"
_REPORT_DATE_LABELS = frozenset({"report date", "date of report"})
_STANDALONE_AS_OF_PREFIX_CHARS = frozenset("\n\r.!?|([–—•\u2022\uf0b7")
_OPENING_BRACKET_CLOSERS: dict[str, str] = {"(": ")", "[": "]"}
_TRAILING_CLAUSE_COMMA_RE = re.compile(r"^\s*,\s*\S")
_TRAILING_PROSE_WORDS_RE = re.compile(r"^[ \t]+[a-z][a-z']*\s+\S")
_MONTH_LOOKUP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_MONTH_NAME = "|".join(sorted(_MONTH_LOOKUP, key=len, reverse=True))
_AS_OF_LABEL = r"(?i)\b(?P<label>as\s+of|report\s+date|date\s+of\s+report)\s*[:\-]?\s*"
_PRINTED_AS_OF_ISO = re.compile(_AS_OF_LABEL + r"(?P<iso>\d{4}-\d{2}-\d{2})\b")
_PRINTED_AS_OF_NAMED = re.compile(
    _AS_OF_LABEL
    + r"(?:"
    + r"(?P<month>"
    + _MONTH_NAME
    + r")\.?\s+(?P<day>\d{1,2}),?\s+(?P<year>\d{4})\b"
    + r"|(?P<day2>\d{1,2})\s+(?P<month2>"
    + _MONTH_NAME
    + r")\.?\s+(?P<year2>\d{4})\b"
    + r")"
)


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


def _fund_map_entries(fund_map: dict[str, Any]) -> Iterator[tuple[str, list[Any]]]:
    funds = fund_map.get("funds")
    if not isinstance(funds, list):
        return
    for entry in funds:
        if isinstance(entry, dict):
            name = entry.get("fund")
            matches = entry.get("match")
            if isinstance(name, str) and isinstance(matches, list):
                yield name, matches


def _validate_fund_map(fund_map: dict[str, Any]) -> None:
    """Reject maps that would assign the same fund reference to distinct names."""
    names_by_slug: dict[str, str] = {}
    for name, _ in _fund_map_entries(fund_map):
        slug = fund_slug(name)
        prior_name = names_by_slug.setdefault(slug, name)
        if prior_name != name:
            raise ValueError(
                f"fund map names {prior_name!r} and {name!r} both resolve to fund:{slug}; "
                "use fund names with distinct identifiers"
            )


def resolve_fund(
    relative_path: Path,
    manager_name: str,
    fund_map: dict[str, Any] | None,
    *,
    default_entity_ref: str | None = None,
) -> tuple[str, str | None, str]:
    """Return ``(fund_name, entity_ref, fund_basis)`` with no fund ref for an unmapped PDF."""
    rel_text = relative_path.as_posix().casefold()
    if fund_map is not None:
        for fund_name, matches in _fund_map_entries(fund_map):
            for fragment in matches:
                if isinstance(fragment, str) and fragment.casefold() in rel_text:
                    return fund_name, f"fund:{fund_slug(fund_name)}", "fund_map"
        return "Unmapped PDF", None, "unmapped"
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


def _parse_iso_date(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    match = _ISO_DATE_RE.fullmatch(value)
    if match is None:
        return None
    return _valid_calendar_date(
        int(match.group("y")),
        int(match.group("m")),
        int(match.group("d")),
    )


def _month_from_name(name: str) -> int | None:
    return _MONTH_LOOKUP.get(name.rstrip(".").casefold())


def _normalize_date_label(label: str) -> str:
    return re.sub(r"\s+", " ", label.strip()).casefold()


def _is_title_header_line(prev_line: str) -> bool:
    """Return True when the last line of ``prev_line`` looks like a standalone title/header."""
    header = prev_line.rsplit("\n", 1)[-1].rsplit("\r", 1)[-1].strip(" \t")
    if not header or header[-1] in ":,;-":
        return False
    if header[-1] in ".!?":
        return True
    words = header.split()
    if not words:
        return False
    if not (words[-1][0].isupper() or words[-1][0].isdigit()):
        return False
    return not any(len(word) > 3 and word.isalpha() and word.islower() for word in words)


def _is_standalone_as_of_match(text: str, match: re.Match[str]) -> bool:
    """Return True when an ``as of`` date appears in a standalone/header position, not mid-sentence prose."""
    label_starts_upper = match.group("label")[:1].isupper()
    prefix = text[: match.start()].rstrip(" \t")
    closer: str | None = None
    if prefix:
        last = prefix[-1]
        if last in "\n\r":
            prev_line = prefix.rstrip()
            if prev_line and not label_starts_upper and not _is_title_header_line(prev_line):
                return False
        elif last == ".":
            if not label_starts_upper:
                return False
        elif last == "-":
            if len(prefix) >= 2 and prefix[-2] not in " \t\n\r":
                return False
        elif last in _OPENING_BRACKET_CLOSERS:
            before_open = prefix[:-1].rsplit("\n", 1)[-1].rsplit("\r", 1)[-1].strip(" \t")
            if before_open and not label_starts_upper:
                return False
            closer = _OPENING_BRACKET_CLOSERS[last]
        elif last not in _STANDALONE_AS_OF_PREFIX_CHARS:
            return False

    suffix = text[match.end() :]
    if _TRAILING_CLAUSE_COMMA_RE.match(suffix) is not None:
        return False

    line_suffix = suffix.split("\n", 1)[0].split("\r", 1)[0]
    if closer is not None:
        stripped = line_suffix.lstrip(" \t")
        if stripped.startswith(closer):
            close_idx = len(line_suffix) - len(stripped) + 1
            after_close = suffix[close_idx:]
            if _TRAILING_CLAUSE_COMMA_RE.match(after_close) is not None:
                return False
            after_close_line = after_close.split("\n", 1)[0].split("\r", 1)[0].strip(" \t")
            return not (
                after_close_line and (not label_starts_upper or after_close_line[0].islower())
            )

    return _TRAILING_PROSE_WORDS_RE.match(line_suffix) is None


def extract_printed_as_of(text: str) -> str | None:
    """Return an ISO calendar date from labeled as-of/report text, if unambiguous."""
    if not text.strip():
        return None
    report_dates: set[str] = set()
    standalone_as_of_dates: set[str] = set()
    all_as_of_dates: set[str] = set()

    for match in _PRINTED_AS_OF_ISO.finditer(text):
        valid = _parse_iso_date(match.group("iso"))
        if valid is None:
            continue
        label = _normalize_date_label(match.group("label"))
        if label in _REPORT_DATE_LABELS:
            report_dates.add(valid)
        else:
            all_as_of_dates.add(valid)
            if _is_standalone_as_of_match(text, match):
                standalone_as_of_dates.add(valid)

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
        if valid is None:
            continue
        label = _normalize_date_label(match.group("label"))
        if label in _REPORT_DATE_LABELS:
            report_dates.add(valid)
        else:
            all_as_of_dates.add(valid)
            if _is_standalone_as_of_match(text, match):
                standalone_as_of_dates.add(valid)

    if report_dates:
        return next(iter(report_dates)) if len(report_dates) == 1 else None
    if len(standalone_as_of_dates) == 1 and all_as_of_dates == standalone_as_of_dates:
        return next(iter(standalone_as_of_dates))
    return None


def _read_cover_text_from_ingest_dir(
    ingest_dir: Path,
    *,
    missing_is_error: bool,
) -> tuple[str, bool]:
    segments_path = ingest_dir / "segments.json"
    if not segments_path.is_file():
        if missing_is_error:
            logger.warning("cover-text recovery produced no segments.json in %s", ingest_dir)
            return "", False
        return "", True
    try:
        payload = json.loads(segments_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("failed to read cover segments from %s: %s", segments_path, exc)
        return "", False
    if not isinstance(payload, dict):
        logger.warning("malformed cover segments payload in %s", segments_path)
        return "", False
    segments = payload.get("segments")
    if not isinstance(segments, list):
        logger.warning("malformed cover segments list in %s", segments_path)
        return "", False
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
        if isinstance(page, int) and not isinstance(page, bool) and page > _COVER_PAGE_LIMIT:
            continue
        text = segment.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text)
    return "\n".join(parts), True


def cover_text_from_ingest_dir(ingest_dir: Path) -> str:
    """Join recovered text from pages up to ``_COVER_PAGE_LIMIT`` (currently 2)."""
    text, _ = _read_cover_text_from_ingest_dir(ingest_dir, missing_is_error=False)
    return text


def _recover_cover_text_with_status(pdf_path: Path) -> tuple[str | None, bool]:
    """Recover cover-page text (up to two pages) and report whether recovery succeeded."""
    try:
        from doc_lineage.ingest import ingest_document
    except ImportError as exc:
        logger.warning("cover-text recovery unavailable for %s: %s", pdf_path, exc)
        return None, False
    with tempfile.TemporaryDirectory(prefix="mosaic-cover-text-") as tmp:
        ingest_dir = Path(tmp)
        try:
            ingest_document(
                pdf_path,
                output_dir=ingest_dir,
                allow_docling=False,
                ocr_enabled=False,
            )
        except ValueError as exc:
            if str(exc).startswith(_NO_TEXT_PREFIX):
                return None, True
            logger.warning("cover-text recovery failed for %s: %s", pdf_path, exc)
            return None, False
        except Exception as exc:
            logger.warning("cover-text recovery failed for %s: %s", pdf_path, exc)
            return None, False
        text, ok = _read_cover_text_from_ingest_dir(ingest_dir, missing_is_error=True)
        if not ok:
            return None, False
        return (text if text.strip() else None), True


def recover_cover_text(pdf_path: Path) -> str | None:
    """Recover cover-page text (up to two pages) from a PDF, or ``None`` when unavailable."""
    text, _ = _recover_cover_text_with_status(pdf_path)
    return text


def _cached_cover_date_entry(
    cover_date_cache: dict[str, dict[str, Any]],
    content_sha256: str,
) -> tuple[bool, str | None]:
    entry = cover_date_cache.get(content_sha256)
    if not isinstance(entry, dict):
        return False, None
    if entry.get("resolver_version") != COVER_DATE_RESOLVER_VERSION:
        return False, None
    if "printed_as_of" not in entry:
        return False, None
    printed = entry["printed_as_of"]
    if printed is None:
        return True, None
    valid = _parse_iso_date(printed)
    if valid is None:
        return False, None
    return True, valid


def resolve_as_of_for_document(
    path: Path,
    relative_path: Path,
    *,
    content_sha256: str | None = None,
    cover_date_cache: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """Prefer a printed document date, else filename, year folder, then mtime."""
    if cover_date_cache is not None and content_sha256 is not None:
        hit, cached_printed = _cached_cover_date_entry(cover_date_cache, content_sha256)
        if hit:
            if cached_printed is not None:
                return cached_printed, "document_text"
            return resolve_as_of(path, relative_path)
        cover_text, recovered = _recover_cover_text_with_status(path)
        printed = extract_printed_as_of(cover_text) if cover_text is not None else None
        if recovered:
            cover_date_cache[content_sha256] = {
                "resolver_version": COVER_DATE_RESOLVER_VERSION,
                "printed_as_of": printed,
            }
        if printed is not None:
            return printed, "document_text"
        return resolve_as_of(path, relative_path)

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
