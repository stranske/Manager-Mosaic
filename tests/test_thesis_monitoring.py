"""Thesis monitoring evaluator tests."""

from __future__ import annotations

import math

import pytest

from manager_mosaic.discrepancy import FactRecord
from manager_mosaic.thesis import ThesisClaim, evaluate_claim


def _irr_min_claim(*, threshold: float = 10.0) -> ThesisClaim:
    return ThesisClaim(
        claim_id="irr-floor",
        claim_text="Fund IRR should remain above 10%",
        entity_ref="fund-alpha",
        fact_key="performance.irr",
        expected_pattern="min",
        threshold=threshold,
    )


def _irr_max_claim(*, threshold: float = 15.0) -> ThesisClaim:
    return ThesisClaim(
        claim_id="irr-ceiling",
        claim_text="Fund IRR should stay below 15%",
        entity_ref="fund-alpha",
        fact_key="performance.irr",
        expected_pattern="max",
        threshold=threshold,
    )


def test_evaluate_claim_marks_contradicted_when_irr_below_min_threshold() -> None:
    claim = _irr_min_claim()
    facts = [
        FactRecord(
            fact_key="performance.irr",
            entity_ref="fund-alpha",
            period="2024Q4",
            value=8.5,
            evidence_id="ev-irr-low",
        )
    ]

    check = evaluate_claim(claim, facts)

    assert check.claim_id == "irr-floor"
    assert check.verdict == "contradicted"
    assert check.evidence_ids == ("ev-irr-low",)


def test_evaluate_claim_marks_supported_when_min_threshold_met() -> None:
    claim = _irr_min_claim()
    facts = [
        FactRecord(
            fact_key="performance.irr",
            entity_ref="fund-alpha",
            period="2024Q4",
            value=12.0,
            evidence_id="ev-irr-ok",
        )
    ]

    check = evaluate_claim(claim, facts)

    assert check.verdict == "supported"
    assert check.evidence_ids == ("ev-irr-ok",)


def test_evaluate_claim_marks_contradicted_when_max_threshold_exceeded() -> None:
    claim = _irr_max_claim()
    facts = [
        FactRecord(
            fact_key="performance.irr",
            entity_ref="fund-alpha",
            period="2024Q4",
            value=16.0,
            evidence_id="ev-irr-high",
        )
    ]

    check = evaluate_claim(claim, facts)

    assert check.verdict == "contradicted"
    assert check.evidence_ids == ("ev-irr-high",)


def test_evaluate_claim_marks_supported_when_max_threshold_not_exceeded() -> None:
    claim = _irr_max_claim()
    facts = [
        FactRecord(
            fact_key="performance.irr",
            entity_ref="fund-alpha",
            period="2024Q4",
            value=14.0,
            evidence_id="ev-irr-ok",
        )
    ]

    check = evaluate_claim(claim, facts)

    assert check.verdict == "supported"
    assert check.evidence_ids == ("ev-irr-ok",)


def test_evaluate_claim_returns_insufficient_evidence_when_no_matching_facts() -> None:
    claim = _irr_min_claim()
    facts = [
        FactRecord(
            fact_key="performance.irr",
            entity_ref="fund-beta",
            period="2024Q4",
            value=12.0,
            evidence_id="ev-other-fund",
        )
    ]

    check = evaluate_claim(claim, facts)

    assert check.verdict == "insufficient_evidence"
    assert check.evidence_ids == ()


def test_evaluate_claim_returns_insufficient_evidence_for_different_fact_key() -> None:
    claim = _irr_min_claim()
    facts = [
        FactRecord(
            fact_key="performance.moic",
            entity_ref="fund-alpha",
            period="2024Q4",
            value=12.0,
            evidence_id="ev-moic",
        )
    ]

    check = evaluate_claim(claim, facts)

    assert check.verdict == "insufficient_evidence"
    assert check.evidence_ids == ()


def test_evaluate_claim_selects_latest_matching_fact_by_period() -> None:
    claim = _irr_min_claim()
    facts = [
        FactRecord(
            fact_key="performance.irr",
            entity_ref="fund-alpha",
            period="Q4 2024",
            value=8.0,
            evidence_id="ev-old",
        ),
        FactRecord(
            fact_key="performance.irr",
            entity_ref="fund-alpha",
            period="Q1 2025",
            value=12.0,
            evidence_id="ev-new",
        ),
    ]

    check = evaluate_claim(claim, facts)

    assert check.verdict == "supported"
    assert check.evidence_ids == ("ev-new",)


def test_evaluate_claim_selects_chronologically_latest_across_period_formats() -> None:
    claim = _irr_min_claim()
    facts = [
        FactRecord(
            fact_key="performance.irr",
            entity_ref="fund-alpha",
            period="Q4 2024",
            value=8.0,
            evidence_id="ev-q4-2024",
        ),
        FactRecord(
            fact_key="performance.irr",
            entity_ref="fund-alpha",
            period="2025Q1",
            value=12.0,
            evidence_id="ev-2025q1",
        ),
    ]

    check = evaluate_claim(claim, facts)

    assert check.verdict == "supported"
    assert check.evidence_ids == ("ev-2025q1",)


def test_evaluate_claim_selects_hyphenated_later_quarter() -> None:
    claim = _irr_min_claim()
    facts = [
        FactRecord("performance.irr", "fund-alpha", "2024Q4", 12.0, "ev-old"),
        FactRecord("performance.irr", "fund-alpha", "2025-Q1", 8.0, "ev-new"),
    ]

    check = evaluate_claim(claim, facts)

    assert check.verdict == "contradicted"
    assert check.evidence_ids == ("ev-new",)


def test_evaluate_claim_rejects_unorderable_period() -> None:
    claim = _irr_min_claim()
    facts = [
        FactRecord("performance.irr", "fund-alpha", "2024Q4", 12.0, "ev-old"),
        FactRecord("performance.irr", "fund-alpha", "FY2025", 8.0, "ev-new"),
    ]

    with pytest.raises(
        ValueError,
        match=r"unsupported period label 'FY2025' for evidence_id 'ev-new'",
    ):
        evaluate_claim(claim, facts)


def test_evaluate_claim_rejects_unorderable_period_when_only_matching_fact() -> None:
    claim = _irr_min_claim()
    facts = [
        FactRecord("performance.irr", "fund-alpha", "FY2025", 8.0, "ev-only"),
    ]

    with pytest.raises(
        ValueError,
        match=r"unsupported period label 'FY2025' for evidence_id 'ev-only'",
    ):
        evaluate_claim(claim, facts)


@pytest.mark.parametrize("claim", [_irr_min_claim(), _irr_max_claim()])
def test_evaluate_claim_rejects_unorderable_latest_period_with_supported_older_fact(
    claim: ThesisClaim,
) -> None:
    older_supported = FactRecord("performance.irr", "fund-alpha", "2024Q4", 12.0, "ev-supported")
    offending_period = "as_of:2025-03-31"
    offending_evidence_id = "ev-raw"
    latest_unorderable = FactRecord(
        "performance.irr",
        "fund-alpha",
        offending_period,
        8.0,
        offending_evidence_id,
    )
    facts = [older_supported, latest_unorderable]

    supported_check = evaluate_claim(claim, [older_supported])
    assert supported_check.verdict == "supported"
    assert supported_check.evidence_ids == ("ev-supported",)

    with pytest.raises(ValueError) as exc_info:
        evaluate_claim(claim, facts)

    message = str(exc_info.value)
    assert offending_period in message
    assert offending_evidence_id in message
    assert message == (
        f"unsupported period label {offending_period!r} "
        f"for evidence_id {offending_evidence_id!r}"
    )


def test_evaluate_claim_reports_blank_period_with_evidence_id() -> None:
    """If construction allowed blank periods, chronology must still name the offending fact."""
    claim = _irr_min_claim()
    older_supported = FactRecord("performance.irr", "fund-alpha", "2024Q4", 12.0, "ev-supported")
    blank_latest = FactRecord("performance.irr", "fund-alpha", "2025Q1", 8.0, "ev-blank")
    object.__setattr__(blank_latest, "period", "")

    assert evaluate_claim(claim, [older_supported]).verdict == "supported"

    with pytest.raises(
        ValueError,
        match=r"unsupported period label '' for evidence_id 'ev-blank'",
    ):
        evaluate_claim(claim, [older_supported, blank_latest])


@pytest.mark.parametrize("claim", [_irr_min_claim(), _irr_max_claim()])
def test_evaluate_claim_same_period_conflict_is_independent_of_evidence_id_order(
    claim: ThesisClaim,
) -> None:
    """Relabeling equivalent conflicting facts must not change the thesis check."""
    values = (8.0, 18.0, 12.0)
    equivalent_latest_periods = ("2025Q1", "2025-Q1", "Q1 2025")
    checks = []
    for assigned_ids in (("ev-a", "ev-z", "ev-m"), ("ev-z", "ev-m", "ev-a")):
        facts = [
            FactRecord("performance.irr", "fund-alpha", "2024Q4", 12.0, "ev-old"),
            *(
                FactRecord("performance.irr", "fund-alpha", period, value, evidence_id)
                for period, value, evidence_id in zip(
                    equivalent_latest_periods, values, assigned_ids, strict=True
                )
            ),
        ]

        check = evaluate_claim(claim, facts)
        checks.append(check)

        assert check.verdict == "at_risk"
        assert check.evidence_ids == ("ev-a", "ev-m", "ev-z")

    assert checks[0] == checks[1]


@pytest.mark.parametrize(
    ("claim", "values", "expected_verdict"),
    [
        pytest.param(_irr_min_claim(), (10.0, 12.0), "supported", id="min-supported"),
        pytest.param(_irr_min_claim(), (8.0, 9.0), "contradicted", id="min-contradicted"),
        pytest.param(_irr_max_claim(), (13.0, 15.0), "supported", id="max-supported"),
        pytest.param(_irr_max_claim(), (16.0, 18.0), "contradicted", id="max-contradicted"),
    ],
)
def test_evaluate_claim_same_period_consistent_facts_retain_all_evidence(
    claim: ThesisClaim,
    values: tuple[float, float],
    expected_verdict: str,
) -> None:
    facts = [
        FactRecord("performance.irr", "fund-alpha", "2025Q1", values[0], "ev-b"),
        FactRecord("performance.irr", "fund-alpha", "2025Q1", values[1], "ev-a"),
    ]

    check = evaluate_claim(claim, facts)

    assert check.verdict == expected_verdict
    assert check.evidence_ids == ("ev-a", "ev-b")


@pytest.mark.parametrize(
    "threshold",
    [math.nan, math.inf, -math.inf],
    ids=["nan", "inf", "neg_inf"],
)
def test_thesis_claim_rejects_non_finite_threshold(threshold: float) -> None:
    with pytest.raises(ValueError, match="threshold must be finite"):
        _irr_min_claim(threshold=threshold)


@pytest.mark.parametrize("threshold", [True, False], ids=["true", "false"])
def test_thesis_claim_rejects_boolean_threshold(threshold: bool) -> None:
    with pytest.raises(ValueError, match=f"threshold must be a finite number, got {threshold}"):
        _irr_min_claim(threshold=threshold)
    for control in (0, 1, 0.5, -1, -0.5):
        claim = _irr_min_claim(threshold=control)
        assert claim.threshold == control
        assert type(claim.threshold) is type(control)
