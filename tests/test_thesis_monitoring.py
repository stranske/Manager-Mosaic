"""Thesis monitoring evaluator tests."""

from __future__ import annotations

import json
import math
from datetime import date
from pathlib import Path

import pytest

from manager_mosaic.discrepancy import FactRecord
from manager_mosaic.importer import import_runs
from manager_mosaic.periods import period_chronology_key
from manager_mosaic.thesis import (
    ExpectedPattern,
    ThesisClaim,
    ThesisClaimUnitMismatchError,
    evaluate_claim,
)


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


def _fee_rate_claim(
    *,
    expected_pattern: ExpectedPattern,
    threshold: float,
    unit: str | None = None,
) -> ThesisClaim:
    return ThesisClaim(
        claim_id="fee-cap",
        claim_text="Management fee bound",
        entity_ref="fund-alpha",
        fact_key="fees.management_fee_rate",
        expected_pattern=expected_pattern,
        threshold=threshold,
        unit=unit,
    )


def _assert_declared_unit_mismatch(
    claim: ThesisClaim,
    fact: FactRecord,
    *,
    fact_unit_label: str,
) -> None:
    with pytest.raises(ThesisClaimUnitMismatchError) as exc_info:
        evaluate_claim(claim, [fact])

    err = exc_info.value
    assert err.claim_id == claim.claim_id
    assert err.claim_unit == claim.unit
    assert fact.evidence_id in err.evidence_ids
    assert claim.unit in str(err)
    assert fact.evidence_id in str(err)
    assert fact_unit_label in str(err)


@pytest.mark.parametrize("expected_pattern", ["min", "max"])
def test_evaluate_claim_rejects_latest_fact_whose_unit_differs_from_claim(
    expected_pattern: ExpectedPattern,
) -> None:
    threshold = 0.02 if expected_pattern == "max" else 0.01
    claim = _fee_rate_claim(
        expected_pattern=expected_pattern,
        threshold=threshold,
        unit="ratio_per_year",
    )
    fact = FactRecord(
        "fees.management_fee_rate",
        "fund-alpha",
        "2025Q1",
        0.015,
        "ev-percent",
        unit="percent_per_year",
    )
    _assert_declared_unit_mismatch(
        claim,
        fact,
        fact_unit_label="percent_per_year",
    )


@pytest.mark.parametrize("expected_pattern", ["min", "max"])
def test_evaluate_claim_rejects_unitless_latest_fact_when_claim_declares_unit(
    expected_pattern: ExpectedPattern,
) -> None:
    threshold = 0.02 if expected_pattern == "max" else 0.01
    claim = _fee_rate_claim(
        expected_pattern=expected_pattern,
        threshold=threshold,
        unit="ratio_per_year",
    )
    fact = FactRecord(
        "fees.management_fee_rate",
        "fund-alpha",
        "2025Q1",
        0.015,
        "ev-unitless",
    )
    _assert_declared_unit_mismatch(claim, fact, fact_unit_label="unitless")


@pytest.mark.parametrize(
    ("period_a", "period_b"),
    [
        ("2025Q1", "2025Q1"),
        ("as_of:2025-03-31", "as_of:2025-03-31"),
    ],
)
def test_evaluate_claim_rejects_equivalent_fees_in_differing_units_without_rescaling(
    period_a: str,
    period_b: str,
) -> None:
    claim = _fee_rate_claim(expected_pattern="max", threshold=0.02)
    ratio_fact = FactRecord(
        "fees.management_fee_rate",
        "fund-alpha",
        period_a,
        0.015,
        "ev-ratio",
        unit="ratio_per_year",
    )
    bps_fact = FactRecord(
        "fees.management_fee_rate",
        "fund-alpha",
        period_b,
        150.0,
        "ev-bps",
        unit="bps",
    )

    for facts in ((ratio_fact, bps_fact), (bps_fact, ratio_fact)):
        with pytest.raises(ThesisClaimUnitMismatchError) as exc_info:
            evaluate_claim(claim, list(facts))

        err = exc_info.value
        assert err.claim_id == claim.claim_id
        assert err.claim_unit is None
        assert err.evidence_ids == ("ev-bps", "ev-ratio")
        assert "ratio_per_year" in str(err)
        assert "bps" in str(err)


def test_evaluate_claim_rejects_unitless_latest_cohort_mixed_with_declared_unit() -> None:
    claim = _fee_rate_claim(expected_pattern="max", threshold=0.02)
    facts = [
        FactRecord(
            "fees.management_fee_rate",
            "fund-alpha",
            "2025Q1",
            0.015,
            "ev-ratio",
            unit="ratio_per_year",
        ),
        FactRecord(
            "fees.management_fee_rate",
            "fund-alpha",
            "2025Q1",
            0.015,
            "ev-unitless",
        ),
    ]

    with pytest.raises(ThesisClaimUnitMismatchError) as exc_info:
        evaluate_claim(claim, facts)

    err = exc_info.value
    assert err.evidence_ids == ("ev-ratio", "ev-unitless")
    assert "unitless" in str(err)
    assert "ratio_per_year" in str(err)


def test_evaluate_claim_ignores_older_period_with_different_unit() -> None:
    claim = _fee_rate_claim(
        expected_pattern="max",
        threshold=0.02,
        unit="ratio_per_year",
    )
    facts = [
        FactRecord(
            "fees.management_fee_rate",
            "fund-alpha",
            "2024Q4",
            150.0,
            "ev-old-bps",
            unit="bps",
        ),
        FactRecord(
            "fees.management_fee_rate",
            "fund-alpha",
            "2025Q1",
            0.015,
            "ev-low",
            unit="ratio_per_year",
        ),
        FactRecord(
            "fees.management_fee_rate",
            "fund-alpha",
            "2025Q1",
            0.025,
            "ev-high",
            unit="ratio_per_year",
        ),
    ]

    check = evaluate_claim(claim, facts)

    assert check.verdict == "at_risk"
    assert check.evidence_ids == ("ev-high", "ev-low")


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
@pytest.mark.parametrize(
    "offending_period",
    ["FY2025", "as_of:2025-02-30"],
    ids=["unorderable-fy", "invalid-as-of-date"],
)
def test_evaluate_claim_rejects_unorderable_latest_period_with_supported_older_fact(
    claim: ThesisClaim,
    offending_period: str,
) -> None:
    older_supported = FactRecord("performance.irr", "fund-alpha", "2024Q4", 12.0, "ev-supported")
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


def test_evaluate_claim_supports_as_of_period_labels() -> None:
    claim = _irr_min_claim(threshold=10.0)

    # Latest among multiple as_of:YYYY-MM-DD facts wins.
    multiple_as_of = [
        FactRecord("performance.irr", "fund-alpha", "as_of:2024-02-29", 7.0, "ev-leap"),
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-02-28", 8.0, "ev-feb"),
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-03-31", 12.5, "ev-mar"),
    ]
    check_latest = evaluate_claim(claim, multiple_as_of)
    assert check_latest.verdict == "supported"
    assert check_latest.evidence_ids == ("ev-mar",)

    # Whitespace-padded as_of:YYYY-MM-DD ties with unpadded equivalent date.
    tied_as_of = [
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-01-31", 15.0, "ev-old"),
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-03-31", 12.0, "ev-a"),
        FactRecord("performance.irr", "fund-alpha", "  as_of:2025-03-31  ", 8.5, "ev-b"),
    ]
    check_tied = evaluate_claim(claim, tied_as_of)
    assert check_tied.verdict == "at_risk"
    assert check_tied.evidence_ids == ("ev-a", "ev-b")

    # Comparing as_of:YYYY-MM-DD alongside quarterly labels (quarter-end dates).
    quarter_beats_mid_quarter_as_of = [
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-11-15", 8.0, "ev-nov"),
        FactRecord("performance.irr", "fund-alpha", "2025-Q4", 11.0, "ev-q4"),
    ]
    check_quarter_latest = evaluate_claim(claim, quarter_beats_mid_quarter_as_of)
    assert check_quarter_latest.verdict == "supported"
    assert check_quarter_latest.evidence_ids == ("ev-q4",)

    later_as_of_beats_quarter = [
        FactRecord("performance.irr", "fund-alpha", "2025Q4", 12.0, "ev-q4"),
        FactRecord("performance.irr", "fund-alpha", "as_of:2026-01-15", 9.0, "ev-jan"),
    ]
    check_as_of_latest = evaluate_claim(claim, later_as_of_beats_quarter)
    assert check_as_of_latest.verdict == "contradicted"
    assert check_as_of_latest.evidence_ids == ("ev-jan",)

    # Same quarter-end calendar date ties across quarterly and as_of:YYYY-MM-DD labels.
    same_quarter_end = [
        FactRecord("performance.irr", "fund-alpha", "2025-Q4", 12.0, "ev-q4"),
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-12-31", 8.0, "ev-as-of"),
    ]
    check_quarter_end_tie = evaluate_claim(claim, same_quarter_end)
    assert check_quarter_end_tie.verdict == "at_risk"
    assert check_quarter_end_tie.evidence_ids == ("ev-as-of", "ev-q4")

    # Unsorted input order still selects the chronologically latest as_of date,
    # including for max-threshold claims and consistent multi-fact ties.
    max_claim = _irr_max_claim(threshold=15.0)
    unsorted_as_of = [
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-06-30", 18.0, "ev-jun-b"),
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-01-15", 10.0, "ev-jan"),
        FactRecord("performance.irr", "fund-alpha", "Q2 2025", 16.5, "ev-q2"),
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-06-30", 17.0, "ev-jun-a"),
    ]
    check_unsorted = evaluate_claim(max_claim, unsorted_as_of)
    assert check_unsorted.verdict == "contradicted"
    assert check_unsorted.evidence_ids == ("ev-jun-a", "ev-jun-b", "ev-q2")
    assert check_unsorted == evaluate_claim(max_claim, list(reversed(unsorted_as_of)))

    # Q3 quarter-end (September 30) orders after mid-Q3 as_of and before Q4 as_of.
    q3_comparison = [
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-09-29", 8.0, "ev-sep29"),
        FactRecord("performance.irr", "fund-alpha", "Q3 2025", 12.0, "ev-q3"),
    ]
    check_q3 = evaluate_claim(claim, q3_comparison)
    assert check_q3.verdict == "supported"
    assert check_q3.evidence_ids == ("ev-q3",)


def test_evaluate_claim_evaluates_mosaic_import_as_of_facts(tmp_path: Path) -> None:
    """Facts emitted by ``import_runs`` with ``as_of:YYYY-MM-DD`` evaluate cleanly."""
    upstream_dir = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "upstream"
    output_dir = tmp_path / "mosaic-out"
    import_runs(
        [upstream_dir / "doc-lineage", upstream_dir / "inv-man-intake"],
        output_dir,
    )

    imported_facts: list[FactRecord] = []
    for line in (output_dir / "mosaic-records.jsonl").read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record.get("record_type") != "fact":
            continue
        assert record["period"].startswith("as_of:")
        imported_facts.append(
            FactRecord(
                fact_key=record["fact_key"],
                entity_ref=record["entity_ref"],
                period=record["period"],
                value=record["value"],
                evidence_id=record["primary_evidence_id"],
                unit=record.get("unit"),
            )
        )

    assert imported_facts
    claim = ThesisClaim(
        claim_id="fee-cap",
        claim_text="Management fee <= 1.6%",
        entity_ref="fund:summit_arc_special_situations",
        fact_key="fees.management_fee_rate",
        expected_pattern="max",
        threshold=0.016,
    )

    # Across both producers, the newer as_of:2026-03-04 fact (0.0125) wins.
    latest_check = evaluate_claim(claim, imported_facts, strict_fact_keys=True)
    assert latest_check.verdict == "supported"
    assert latest_check.evidence_ids == (
        "evidence:sha256:3f8cdf0ebf07c717aeaea1a780d4a27611bd324d8770cde95fb119d50b5bfac7",
    )

    # At the earlier as_of:2024-06-30 date alone, conflicting fee steps yield at_risk.
    earlier_facts = [fact for fact in imported_facts if fact.period == "as_of:2024-06-30"]
    earlier_check = evaluate_claim(claim, earlier_facts, strict_fact_keys=True)
    assert earlier_check.verdict == "at_risk"
    assert earlier_check.evidence_ids == (
        "a6d0a63cc011285a5dd25a649487ea9f",
        "ffcdeb7f5411589daf345f0f735161f5",
    )


def test_imported_opaque_primary_evidence_id_reconstructs_fact_record_unchanged(
    tmp_path: Path,
) -> None:
    """Opaque hash evidence IDs from fee fixtures round-trip through FactRecord unchanged."""
    upstream_dir = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "upstream"
    run_dir = upstream_dir / "doc-lineage"
    input_facts = json.loads((run_dir / "facts.json").read_text(encoding="utf-8"))["facts"]
    expected_records = [
        FactRecord(
            fact_key=fact["ontology_key"],
            entity_ref=fact["entity_ref"],
            period=f"as_of:{fact['as_of']}",
            value=fact["value"],
            evidence_id=fact["evidence"]["evidence_id"],
            unit=fact.get("unit"),
        )
        for fact in input_facts
    ]

    output_dir = tmp_path / "mosaic-out"
    import_runs([run_dir], output_dir)

    imported_records: list[FactRecord] = []
    for line in (output_dir / "mosaic-records.jsonl").read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record.get("record_type") != "fact":
            continue
        imported_records.append(
            FactRecord(
                fact_key=record["fact_key"],
                entity_ref=record["entity_ref"],
                period=record["period"],
                value=record["value"],
                evidence_id=record["primary_evidence_id"],
                unit=record.get("unit"),
            )
        )

    assert imported_records
    assert sorted(imported_records, key=lambda fact: fact.evidence_id) == sorted(
        expected_records, key=lambda fact: fact.evidence_id
    )


def test_period_chronology_key_maps_quarters_and_as_of_dates() -> None:
    assert period_chronology_key("2025Q1") == date(2025, 3, 31)
    assert period_chronology_key("2025-Q2") == date(2025, 6, 30)
    assert period_chronology_key("Q3 2025") == date(2025, 9, 30)
    assert period_chronology_key(" 2025q4 ") == date(2025, 12, 31)
    assert period_chronology_key("as_of:2024-02-29") == date(2024, 2, 29)
    assert period_chronology_key("  as_of:2025-03-31  ") == date(2025, 3, 31)

    for invalid in ("FY2025", "as_of:2025-02-30", "as_of:0000-01-01", "AS_OF:2025-03-31"):
        with pytest.raises(ValueError, match=r"unsupported period label:"):
            period_chronology_key(invalid)


@pytest.mark.parametrize(
    "bad_period",
    [
        "as_of:2025-02-30",
        "as_of:2025-02-29",
        "as_of:2025-13-01",
        "as_of:20250331",
        "as_of:2025-W01-1",
        "as_of: 2025-03-31",
        "2025-03-31",
    ],
)
def test_evaluate_claim_rejects_invalid_as_of_period_labels(bad_period: str) -> None:
    claim = _irr_min_claim()
    facts = [
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-01-31", 12.0, "ev-ok"),
        FactRecord("performance.irr", "fund-alpha", bad_period, 12.0, "ev-bad-date"),
    ]

    with pytest.raises(ValueError) as exc_info:
        evaluate_claim(claim, facts)

    assert str(exc_info.value) == (
        f"unsupported period label {bad_period!r} for evidence_id 'ev-bad-date'"
    )


def test_evaluate_claim_rejects_year_zero_quarter_label() -> None:
    claim = _irr_min_claim()
    facts = [
        FactRecord("performance.irr", "fund-alpha", "0000Q1", 12.0, "ev-year-zero"),
    ]

    with pytest.raises(
        ValueError,
        match=r"unsupported period label '0000Q1' for evidence_id 'ev-year-zero'",
    ):
        evaluate_claim(claim, facts)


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


def test_thesis_claim_rejects_blank_unit() -> None:
    with pytest.raises(ValueError, match=r"unit must be a non-empty string when provided"):
        ThesisClaim(
            claim_id="fee-cap",
            claim_text="Management fee bound",
            entity_ref="fund-alpha",
            fact_key="fees.management_fee_rate",
            expected_pattern="max",
            threshold=0.02,
            unit="  ",
        )
