"""Shared period-label normalization helpers."""

from __future__ import annotations

import re
from datetime import date

_YEAR_FIRST_QUARTER = re.compile(
    r"^(?P<year>\d{4})(?:Q|-Q)(?P<quarter>[1-4])$",
    re.IGNORECASE,
)
_QUARTER_FIRST_YEAR = re.compile(
    r"^Q(?P<quarter>[1-4])\s+(?P<year>\d{4})$",
    re.IGNORECASE,
)
_AS_OF_DATE = re.compile(r"^as_of:(?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2})$")
_QUARTER_END_MONTH_DAY: dict[int, tuple[int, int]] = {
    1: (3, 31),
    2: (6, 30),
    3: (9, 30),
    4: (12, 31),
}


def _parse_quarter_period(period: str) -> tuple[int, int] | None:
    """Parse ``YYYYQn``, ``YYYY-Qn``, and ``Qn YYYY`` into ``(year, quarter)``."""
    normalized = period.strip()
    for pattern in (_YEAR_FIRST_QUARTER, _QUARTER_FIRST_YEAR):
        match = pattern.match(normalized)
        if match:
            return (int(match.group("year")), int(match.group("quarter")))
    return None


def period_chronology_key(period: str) -> date:
    """Normalize quarterly labels and ``as_of:YYYY-MM-DD`` to a comparable calendar date."""
    normalized = period.strip()
    parsed_quarter = _parse_quarter_period(normalized)
    if parsed_quarter is not None:
        year, quarter = parsed_quarter
        month, day = _QUARTER_END_MONTH_DAY[quarter]
        try:
            return date(year, month, day)
        except ValueError as exc:
            raise ValueError(f"unsupported period label: {period!r}") from exc

    as_of_match = _AS_OF_DATE.match(normalized)
    if as_of_match:
        try:
            return date.fromisoformat(as_of_match.group("date"))
        except ValueError as exc:
            raise ValueError(f"unsupported period label: {period!r}") from exc

    raise ValueError(f"unsupported period label: {period!r}")
