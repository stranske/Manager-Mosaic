"""Deterministic numeric discrepancy detection for normalized facts."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

from manager_mosaic.fact_keys import UnregisteredFactKeyError, validate_fact_keys
from manager_mosaic.model import FactBasis as FactBasis
from manager_mosaic.model import FactRecord as FactRecord
from manager_mosaic.periods import _parse_quarter_period

PeriodGroupKey = tuple[Literal["quarter"], int, int] | tuple[Literal["raw"], str]


@dataclass(frozen=True)
class DiscrepancyRecord:
    discrepancy_id: str
    fact_key: str
    entity_ref: str
    period: str
    values: tuple[float, ...]
    evidence_ids: tuple[str, ...]
    kind: Literal["numeric_delta"]
    unit: str | None = None
    contributing_facts: tuple[FactRecord, ...] = ()

    @property
    def bases(self) -> tuple[FactBasis, ...]:
        """Basis of each contributing fact, aligned with ``contributing_facts``."""
        return tuple(fact.basis for fact in self.contributing_facts)

    @property
    def evidence_bases(self) -> tuple[tuple[str, FactBasis], ...]:
        """``(evidence_id, basis)`` per contributing fact, preserving repeats."""
        return tuple((fact.evidence_id, fact.basis) for fact in self.contributing_facts)

    @property
    def value_bases(self) -> tuple[tuple[float, str, FactBasis], ...]:
        """``(value, evidence_id, basis)`` per contributing fact, preserving repeats."""
        return tuple((fact.value, fact.evidence_id, fact.basis) for fact in self.contributing_facts)


def _discrepancy_id(
    fact_key: str,
    entity_ref: str,
    period: PeriodGroupKey,
    unit: str | None = None,
) -> str:
    """Return an injective ID for the canonical join coordinates."""
    if unit is None:
        return json.dumps([fact_key, entity_ref, period], separators=(",", ":"))
    return json.dumps([fact_key, entity_ref, period, unit], separators=(",", ":"))


def _relative_spread_percent_exact(values: Sequence[float]) -> Fraction | None:
    """Return exact maximum pairwise spread in percent, or ``None`` if unbounded."""
    if len(values) < 2:
        return Fraction(0)
    spread = Fraction(0)
    for left in values:
        for right in values:
            if left == right:
                continue
            baseline = min(abs(left), abs(right))
            if baseline == 0.0:
                return None
            normalized_difference = abs(Fraction(left) - Fraction(right)) / Fraction(baseline)
            spread = max(spread, normalized_difference * 100)
    return spread


def _relative_spread_percent(values: Sequence[float]) -> float:
    """Return maximum pairwise spread as a float, using infinity if unrepresentable."""
    spread = _relative_spread_percent_exact(values)
    if spread is None:
        return math.inf
    try:
        return float(spread)
    except OverflowError:
        return math.inf


def _period_group_key(period: str) -> PeriodGroupKey:
    """Return a normalized quarter key, preserving exact grouping otherwise."""
    parsed_quarter = _parse_quarter_period(period)
    if parsed_quarter is None:
        return ("raw", period)
    year, quarter = parsed_quarter
    return ("quarter", year, quarter)


def detect_numeric_discrepancies(
    facts: Sequence[FactRecord],
    *,
    threshold_percent: float = 5.0,
    strict_fact_keys: bool = False,
    validate_fact_keys_opt_in: bool = False,
    fact_key_registry: frozenset[str] | None = None,
) -> list[DiscrepancyRecord]:
    """Flag fact groups that disagree beyond ``threshold_percent`` relative spread.

    Fact-key validation is opt-in. With ``strict_fact_keys=True`` (alias:
    ``validate_fact_keys_opt_in=True``, as on ``evaluate_claim``) every
    fact_key is checked against ``load_fact_key_registry()`` and any
    unregistered key raises :class:`UnregisteredFactKeyError` carrying
    every violation, instead of silently grouping a typo'd key apart from
    its registered counterpart. Callers omitting the flag retain the
    previous behaviour exactly.
    """
    if not math.isfinite(threshold_percent) or threshold_percent < 0:
        raise ValueError(
            f"threshold_percent must be a non-negative finite number, got {threshold_percent!r}"
        )
    if strict_fact_keys or validate_fact_keys_opt_in:
        violations = validate_fact_keys(facts, registry=fact_key_registry)
        if violations:
            raise UnregisteredFactKeyError(violations)

    grouped: dict[tuple[str, str, PeriodGroupKey, str | None], list[FactRecord]] = defaultdict(list)
    representative_periods: dict[tuple[str, str, PeriodGroupKey, str | None], str] = {}
    for fact in facts:
        group_key = (
            fact.fact_key,
            fact.entity_ref,
            _period_group_key(fact.period),
            fact.unit,
        )
        grouped[group_key].append(fact)
        # The label is presentation only; choose it independently of input order.
        representative_periods[group_key] = min(
            representative_periods.get(group_key, fact.period), fact.period
        )

    discrepancies: list[DiscrepancyRecord] = []
    for group_key, group in sorted(
        grouped.items(),
        key=lambda item: (
            item[0][0],
            item[0][1],
            item[0][2],
            (1, item[0][3]) if item[0][3] is not None else (0, ""),
        ),
    ):
        fact_key, entity_ref, period_key, unit = group_key
        period = representative_periods[group_key]
        if len(group) < 2:
            continue
        values = tuple(fact.value for fact in group)
        exact_spread = _relative_spread_percent_exact(values)
        if exact_spread is not None and exact_spread <= Fraction(threshold_percent):
            continue
        evidence_ids = tuple(fact.evidence_id for fact in group)
        discrepancies.append(
            DiscrepancyRecord(
                discrepancy_id=_discrepancy_id(fact_key, entity_ref, period_key, unit),
                fact_key=fact_key,
                entity_ref=entity_ref,
                period=period,
                values=values,
                evidence_ids=evidence_ids,
                kind="numeric_delta",
                unit=unit,
                contributing_facts=tuple(group),
            )
        )
    return discrepancies
