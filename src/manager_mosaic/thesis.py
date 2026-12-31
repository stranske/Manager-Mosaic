"""Deterministic thesis claim evaluation against normalized facts."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from manager_mosaic.fact_keys import (
    FactKeyViolation,
    UnregisteredFactKeyError,
    validate_fact_keys,
)
from manager_mosaic.model import FactBasis, FactRecord, _require_non_blank_id
from manager_mosaic.periods import period_chronology_key

ThesisVerdict = Literal[
    "supported",
    "at_risk",
    "contradicted",
    "insufficient_evidence",
]
ExpectedPattern = Literal["min", "max"]


class ThesisClaimUnitMismatchError(ValueError):
    """Latest-period facts cannot be graded because their units disagree with the claim."""

    def __init__(
        self,
        *,
        claim_id: str,
        claim_unit: str | None,
        fact_units: tuple[str | None, ...],
        evidence_ids: tuple[str, ...],
    ) -> None:
        self.claim_id = claim_id
        self.claim_unit = claim_unit
        self.fact_units = fact_units
        self.evidence_ids = evidence_ids
        if claim_unit is not None:
            message = (
                f"claim {claim_id!r} requires unit {claim_unit!r}; "
                f"latest-period evidence {', '.join(evidence_ids)} "
                f"has incompatible unit(s): {', '.join(_format_fact_unit(u) for u in fact_units)}"
            )
        else:
            units_label = ", ".join(_format_fact_unit(unit) for unit in fact_units)
            message = (
                f"claim {claim_id!r} has no unit; latest-period facts mix units "
                f"({units_label}) across evidence {', '.join(evidence_ids)}"
            )
        super().__init__(message)


def _format_fact_unit(unit: str | None) -> str:
    if unit is None:
        return "unitless"
    return repr(unit)


def _ensure_latest_fact_units_compatible(
    claim: ThesisClaim, latest_facts: Sequence[FactRecord]
) -> None:
    if not latest_facts:
        return
    if claim.unit is not None:
        offenders = [fact for fact in latest_facts if fact.unit != claim.unit]
        if not offenders:
            return
        offender_units = tuple(dict.fromkeys(fact.unit for fact in offenders))
        raise ThesisClaimUnitMismatchError(
            claim_id=claim.claim_id,
            claim_unit=claim.unit,
            fact_units=offender_units,
            evidence_ids=tuple(sorted(fact.evidence_id for fact in offenders)),
        )

    units_seen = {fact.unit for fact in latest_facts}
    if len(units_seen) <= 1:
        return
    unit_order = tuple(sorted(units_seen, key=lambda unit: (unit is None, unit or "")))
    raise ThesisClaimUnitMismatchError(
        claim_id=claim.claim_id,
        claim_unit=None,
        fact_units=unit_order,
        evidence_ids=tuple(sorted(fact.evidence_id for fact in latest_facts)),
    )


@dataclass(frozen=True)
class ThesisClaim:
    claim_id: str
    claim_text: str
    entity_ref: str
    fact_key: str
    expected_pattern: ExpectedPattern
    threshold: float
    unit: str | None = None

    def __post_init__(self) -> None:
        _require_non_blank_id("claim_id", self.claim_id)
        _require_non_blank_id("entity_ref", self.entity_ref)
        _require_non_blank_id("fact_key", self.fact_key)
        if isinstance(self.threshold, bool):
            raise ValueError(f"threshold must be a finite number, got {self.threshold!r}")
        if not math.isfinite(self.threshold):
            raise ValueError(f"threshold must be finite, got {self.threshold!r}")
        if self.unit is not None and (not isinstance(self.unit, str) or not self.unit.strip()):
            raise ValueError(f"unit must be a non-empty string when provided, got {self.unit!r}")


@dataclass(frozen=True)
class ThesisCheck:
    claim_id: str
    verdict: ThesisVerdict
    evidence_ids: tuple[str, ...]
    contributing_facts: tuple[FactRecord, ...] = field(default=(), compare=False)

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


def evaluate_claim(
    claim: ThesisClaim,
    facts: Sequence[FactRecord],
    *,
    strict_fact_keys: bool = False,
    validate_fact_keys_opt_in: bool = False,
    fact_key_registry: frozenset[str] | None = None,
) -> ThesisCheck:
    """Evaluate one thesis claim against matching facts for the same entity and key.

    Fact-key validation is opt-in. With ``strict_fact_keys=True`` (alias:
    ``validate_fact_keys_opt_in=True``) every fact_key on the claim and on
    all supplied facts is checked against ``load_fact_key_registry()`` and
    any unregistered key raises :class:`UnregisteredFactKeyError` carrying
    every violation, instead of silently returning
    ``insufficient_evidence`` for a typo'd key. Callers omitting the flag
    retain the previous behaviour exactly.
    """
    if strict_fact_keys or validate_fact_keys_opt_in:
        violations: list[FactKeyViolation] = validate_fact_keys(
            facts, claims=[claim], registry=fact_key_registry
        )
        if violations:
            raise UnregisteredFactKeyError(violations)
    matching = [
        fact
        for fact in facts
        if fact.entity_ref == claim.entity_ref and fact.fact_key == claim.fact_key
    ]
    if not matching:
        return ThesisCheck(
            claim_id=claim.claim_id,
            verdict="insufficient_evidence",
            evidence_ids=(),
        )

    period_keys: list[tuple[date, FactRecord]] = []
    for fact in matching:
        try:
            period_keys.append((period_chronology_key(fact.period), fact))
        except ValueError as exc:
            raise ValueError(
                f"unsupported period label {fact.period!r} for evidence_id {fact.evidence_id!r}"
            ) from exc
    latest_period = max(key for key, _ in period_keys)
    latest_facts = [fact for key, fact in period_keys if key == latest_period]
    _ensure_latest_fact_units_compatible(claim, latest_facts)
    if claim.expected_pattern == "min":
        contradicted = [fact.value < claim.threshold for fact in latest_facts]
    elif claim.expected_pattern == "max":
        contradicted = [fact.value > claim.threshold for fact in latest_facts]
    else:
        raise ValueError(f"unsupported expected_pattern: {claim.expected_pattern!r}")

    verdict: ThesisVerdict
    if any(contradicted) and not all(contradicted):
        verdict = "at_risk"
    elif any(contradicted):
        verdict = "contradicted"
    else:
        verdict = "supported"

    return ThesisCheck(
        claim_id=claim.claim_id,
        verdict=verdict,
        evidence_ids=tuple(sorted({fact.evidence_id for fact in latest_facts})),
        contributing_facts=tuple(
            sorted(
                latest_facts,
                key=lambda fact: (
                    fact.fact_key,
                    fact.entity_ref,
                    fact.period,
                    fact.value,
                    fact.evidence_id,
                    fact.basis,
                ),
            )
        ),
    )
