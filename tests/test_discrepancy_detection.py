"""Numeric discrepancy detection tests."""

from __future__ import annotations

import json
import math
import sys
from itertools import permutations

import pytest

from manager_mosaic.discrepancy import (
    FactRecord,
    _period_group_key,
    _relative_spread_percent,
    detect_numeric_discrepancies,
)


def _irr_pair() -> list[FactRecord]:
    return [
        FactRecord(
            fact_key="performance.irr",
            entity_ref="fund-alpha",
            period="2024Q4",
            value=12.0,
            evidence_id="ev-irr-a",
        ),
        FactRecord(
            fact_key="performance.irr",
            entity_ref="fund-alpha",
            period="2024Q4",
            value=18.0,
            evidence_id="ev-irr-b",
        ),
    ]


def test_detect_numeric_discrepancies_flags_conflicting_irr_values() -> None:
    discrepancies = detect_numeric_discrepancies(_irr_pair(), threshold_percent=5.0)

    assert len(discrepancies) == 1
    record = discrepancies[0]
    assert record.fact_key == "performance.irr"
    assert record.entity_ref == "fund-alpha"
    assert record.period == "2024Q4"
    assert record.kind == "numeric_delta"
    assert set(record.values) == {12.0, 18.0}
    assert set(record.evidence_ids) == {"ev-irr-a", "ev-irr-b"}


def test_detect_numeric_discrepancies_groups_equivalent_period_labels() -> None:
    facts = [
        FactRecord("performance.irr", "fund-alpha", "2024Q4", 12.0, "ev-a"),
        FactRecord("performance.irr", "fund-alpha", "Q4 2024", 18.0, "ev-b"),
    ]

    discrepancies = detect_numeric_discrepancies(facts, threshold_percent=5.0)

    assert len(discrepancies) == 1
    assert discrepancies[0].period == "2024Q4"
    assert discrepancies[0].kind == "numeric_delta"
    assert set(discrepancies[0].values) == {12.0, 18.0}


@pytest.mark.parametrize("period", ["", "  "], ids=["empty", "whitespace"])
def test_fact_record_rejects_blank_period_at_construction(period: str) -> None:
    with pytest.raises(
        ValueError,
        match=r"period must be a non-blank string for evidence_id 'ev-raw'",
    ):
        FactRecord("performance.irr", "fund-alpha", period, 12.0, "ev-raw")


def test_unparseable_periods_still_group_by_exact_label() -> None:
    facts = [
        FactRecord("performance.irr", "fund-alpha", "FY2025", 12.0, "ev-a"),
        FactRecord("performance.irr", "fund-alpha", "FY2025", 18.0, "ev-b"),
    ]

    discrepancies = detect_numeric_discrepancies(facts, threshold_percent=5.0)

    assert len(discrepancies) == 1
    assert discrepancies[0].period == "FY2025"

    distinct_labels = [
        FactRecord("performance.irr", "fund-alpha", "FY2025", 12.0, "ev-c"),
        FactRecord("performance.irr", "fund-alpha", "FY 2025", 18.0, "ev-d"),
    ]

    assert detect_numeric_discrepancies(distinct_labels, threshold_percent=5.0) == []


def test_threshold_boundary_equality_and_just_over() -> None:
    facts = _irr_pair()

    assert detect_numeric_discrepancies(facts, threshold_percent=50.0) == []
    assert len(detect_numeric_discrepancies(facts, threshold_percent=49.0)) == 1


def test_relative_spread_percent_is_exact_at_five_and_ten_percent_boundaries() -> None:
    assert _relative_spread_percent((10.0, 10.5)) == 5.0
    assert _relative_spread_percent((100.0, 105.0)) == 5.0
    assert _relative_spread_percent((100.0, 110.0)) == 10.0
    assert _relative_spread_percent((-100.0, -105.0)) == 5.0


@pytest.mark.parametrize(
    ("left", "right", "threshold", "expect_flagged"),
    [
        (10.0, 10.5, 5.0, False),
        (10.5, 10.0, 5.0, False),
        (100.0, 105.0, 5.0, False),
        (105.0, 100.0, 5.0, False),
        (100.0, 110.0, 10.0, False),
        (110.0, 100.0, 10.0, False),
        (-100.0, -105.0, 5.0, False),
        (-105.0, -100.0, 5.0, False),
        (100.0, 104.999, 5.0, False),
        (100.0, 105.001, 5.0, True),
    ],
)
def test_exact_threshold_boundaries_are_not_flagged(
    left: float, right: float, threshold: float, expect_flagged: bool
) -> None:
    facts = [
        FactRecord("metric", "entity", "2024", left, "ev-a"),
        FactRecord("metric", "entity", "2024", right, "ev-b"),
    ]
    discrepancies = detect_numeric_discrepancies(facts, threshold_percent=threshold)
    if expect_flagged:
        assert len(discrepancies) == 1
    else:
        assert discrepancies == []


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (8000000000000033.0, 8240000000000034.0),
        (8240000000000034.0, 8000000000000033.0),
    ],
)
def test_spread_just_above_threshold_is_flagged(left: float, right: float) -> None:
    facts = [
        FactRecord("metric", "entity", "2024", left, "ev-a"),
        FactRecord("metric", "entity", "2024", right, "ev-b"),
    ]

    assert len(detect_numeric_discrepancies(facts, threshold_percent=3.0)) == 1


@pytest.mark.parametrize(("left", "right"), [(1.0, 1e308), (1e308, 1.0)])
def test_relative_spread_float_overflow_is_flagged(left: float, right: float) -> None:
    facts = [
        FactRecord("metric", "entity", "2024", left, "ev-a"),
        FactRecord("metric", "entity", "2024", right, "ev-b"),
    ]

    discrepancies = detect_numeric_discrepancies(facts, threshold_percent=5.0)

    assert len(discrepancies) == 1
    assert discrepancies[0].kind == "numeric_delta"


def test_zero_baseline_flags_unbounded_spread() -> None:
    facts = [
        FactRecord("metric", "entity", "2024", 0.0, "ev-a"),
        FactRecord("metric", "entity", "2024", 1.0, "ev-b"),
    ]

    assert len(detect_numeric_discrepancies(facts, threshold_percent=150.0)) == 1


def test_negative_threshold_rejected() -> None:
    with pytest.raises(ValueError, match="threshold_percent"):
        detect_numeric_discrepancies(_irr_pair(), threshold_percent=-1.0)


def test_non_finite_threshold_rejected() -> None:
    with pytest.raises(ValueError, match="threshold_percent"):
        detect_numeric_discrepancies(_irr_pair(), threshold_percent=math.nan)


def test_opposite_max_finite_values_produce_documented_spread() -> None:
    max_value = sys.float_info.max
    facts = [
        FactRecord("metric", "entity", "2024", max_value, "ev-a"),
        FactRecord("metric", "entity", "2024", -max_value, "ev-b"),
    ]

    assert detect_numeric_discrepancies(facts, threshold_percent=200.0) == []


def test_non_finite_fact_value_rejected() -> None:
    with pytest.raises(ValueError, match="finite"):
        FactRecord("metric", "entity", "2024", math.nan, "ev-a")


@pytest.mark.parametrize("value", [True, False], ids=["true", "false"])
def test_boolean_fact_value_rejected(value: bool) -> None:
    # Construction raises before detect_numeric_discrepancies can group the fact,
    # so no Discrepancy is produced for a boolean-valued fact.
    with pytest.raises(ValueError, match=f"fact value must be a finite number, got {value}"):
        FactRecord("metric", "entity", "2024", value, "ev-a")


def test_discrepancy_id_injective_for_colon_entity_refs() -> None:
    left = [
        FactRecord("a", "b:c", "d", 1.0, "ev-1"),
        FactRecord("a", "b:c", "d", 2.0, "ev-2"),
    ]
    right = [
        FactRecord("a:b", "c", "d", 1.0, "ev-3"),
        FactRecord("a:b", "c", "d", 2.0, "ev-4"),
    ]

    left_id = detect_numeric_discrepancies(left)[0].discrepancy_id
    right_id = detect_numeric_discrepancies(right)[0].discrepancy_id
    assert left_id != right_id


def test_discrepancy_id_and_display_are_permutation_stable() -> None:
    facts = [
        FactRecord("performance.irr", "fund:alpha", label, value, f"ev-{i}")
        for i, (label, value) in enumerate(
            zip(["2025Q1", "2025-Q1", "Q1 2025"], [8.0, 12.0, 16.0], strict=True)
        )
    ]
    results = [detect_numeric_discrepancies(list(order))[0] for order in permutations(facts)]
    assert len({r.discrepancy_id for r in results}) == 1
    assert {r.period for r in results} == {"2025-Q1"}
    assert json.loads(results[0].discrepancy_id) == [
        "performance.irr",
        "fund:alpha",
        ["quarter", 2025, 1],
    ]
    for result in results:
        assert set(zip(result.values, result.evidence_ids, strict=True)) == {
            (8.0, "ev-0"),
            (12.0, "ev-1"),
            (16.0, "ev-2"),
        }


@pytest.mark.parametrize("period", ["2025Q1", "2025-Q1", "Q1 2025", " 2025q1 ", "q1 2025"])
def test_discrepancy_id_is_independent_of_aliases_present(period: str) -> None:
    # A source can change its period spelling between runs without changing identity.
    facts = [
        FactRecord("performance.irr", "fund:alpha", period, 8.0, "ev-a"),
        FactRecord("performance.irr", "fund:alpha", period, 12.0, "ev-b"),
    ]

    discrepancies = detect_numeric_discrepancies(facts)

    assert len(discrepancies) == 1
    assert discrepancies[0].discrepancy_id == '["performance.irr","fund:alpha",["quarter",2025,1]]'
    assert discrepancies[0].period == period


def test_discrepancy_canonical_identity_keeps_distinct_dimensions() -> None:
    identities = [
        ("metric", "fund:a", "2025Q1"),
        ("other", "fund:a", "2025Q1"),
        ("metric", "fund:b", "2025Q1"),
        ("metric", "fund:a", "2025Q2"),
        ("metric", "fund:a", "2026Q1"),
        ("metric", "fund:a", "2025 Q1"),
        ("metric", "fund:a", '["quarter",2025,1]'),
        ("metric", "fund:a", "FY2025"),
        ("metric", "fund:a", "FY2025 "),
        ("metric", "fund:a", "FY 2025"),
    ]
    records = [
        detect_numeric_discrepancies(
            [
                FactRecord(key, entity, period, 1.0, "ev-a"),
                FactRecord(key, entity, period, 2.0, "ev-b"),
            ]
        )[0]
        for key, entity, period in identities
    ]
    assert len({r.discrepancy_id for r in records}) == len(identities)
    assert json.loads(records[-1].discrepancy_id)[2] == ["raw", "FY 2025"]


def test_discrepancy_id_preserves_raw_labels_with_json_special_characters() -> None:
    labels = ['FY"2025', r"FY\2025", "FY2025\n", "年度2025", "FY2025"]
    facts = [
        FactRecord('performance."irr"', r"fund:\alpha", label, value, f"ev-{i}-{value}")
        for i, label in enumerate(labels)
        for value in (8.0, 12.0)
    ]

    records = detect_numeric_discrepancies(facts)

    assert len(records) == len(labels)
    assert len({record.discrepancy_id for record in records}) == len(labels)
    assert {record.period for record in records} == set(labels)
    for record in records:
        assert json.loads(record.discrepancy_id) == [
            'performance."irr"',
            r"fund:\alpha",
            ["raw", record.period],
        ]


def test_detect_numeric_discrepancies_does_not_compare_differing_units() -> None:
    base = {
        "fact_key": "aum.notional",
        "entity_ref": "fund-alpha",
        "period": "2025Q1",
    }
    usd_vs_eur = [
        FactRecord(**base, value=1_000_000.0, evidence_id="ev-usd", unit="USD"),
        FactRecord(**base, value=900_000.0, evidence_id="ev-eur", unit="EUR"),
    ]
    assert detect_numeric_discrepancies(usd_vs_eur) == []

    with_unit_vs_none = [
        FactRecord(**base, value=100.0, evidence_id="ev-with", unit="USD"),
        FactRecord(**base, value=200.0, evidence_id="ev-without"),
    ]
    assert detect_numeric_discrepancies(with_unit_vs_none) == []

    unitless_discrepancies = detect_numeric_discrepancies(_irr_pair())
    assert len(unitless_discrepancies) == 1
    assert unitless_discrepancies[0].unit is None
    assert json.loads(unitless_discrepancies[0].discrepancy_id) == [
        "performance.irr",
        "fund-alpha",
        ["quarter", 2024, 4],
    ]

    same_usd = [
        FactRecord(**base, value=100.0, evidence_id="ev-a", unit="USD"),
        FactRecord(**base, value=200.0, evidence_id="ev-b", unit="USD"),
    ]
    usd_discrepancies = detect_numeric_discrepancies(same_usd)
    assert len(usd_discrepancies) == 1
    assert usd_discrepancies[0].unit == "USD"
    assert json.loads(usd_discrepancies[0].discrepancy_id) == [
        "aum.notional",
        "fund-alpha",
        ["quarter", 2025, 1],
        "USD",
    ]

    ratio_base = {
        "fact_key": "performance.fee_rate",
        "entity_ref": "fund-alpha",
        "period": "2025Q1",
        "unit": "ratio_per_year",
    }
    same_ratio = [
        FactRecord(**ratio_base, value=0.0175, evidence_id="ev-rate-a"),
        FactRecord(**ratio_base, value=0.02, evidence_id="ev-rate-b"),
    ]
    ratio_discrepancies = detect_numeric_discrepancies(same_ratio)
    assert len(ratio_discrepancies) == 1
    assert ratio_discrepancies[0].unit == "ratio_per_year"
    assert json.loads(ratio_discrepancies[0].discrepancy_id)[-1] == "ratio_per_year"


def test_as_of_periods_preserve_raw_group_key_separate_from_quarters() -> None:
    as_of_pair = [
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-03-31", 10.0, "ev-a"),
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-03-31", 15.0, "ev-b"),
    ]
    discrepancies = detect_numeric_discrepancies(as_of_pair, threshold_percent=5.0)
    assert len(discrepancies) == 1
    assert discrepancies[0].period == "as_of:2025-03-31"
    assert json.loads(discrepancies[0].discrepancy_id) == [
        "performance.irr",
        "fund-alpha",
        ["raw", "as_of:2025-03-31"],
    ]

    mixed_quarter_and_as_of = [
        FactRecord("performance.irr", "fund-alpha", "2025Q1", 10.0, "ev-q1"),
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-03-31", 15.0, "ev-as-of"),
    ]
    assert detect_numeric_discrepancies(mixed_quarter_and_as_of, threshold_percent=5.0) == []

    padded_vs_unpadded_as_of = [
        FactRecord("performance.irr", "fund-alpha", "as_of:2025-03-31", 10.0, "ev-exact"),
        FactRecord("performance.irr", "fund-alpha", "  as_of:2025-03-31  ", 15.0, "ev-padded"),
    ]
    assert detect_numeric_discrepancies(padded_vs_unpadded_as_of, threshold_percent=5.0) == []

    assert _period_group_key("2025Q1") == ("quarter", 2025, 1)
    assert _period_group_key("2025-Q1") == ("quarter", 2025, 1)
    assert _period_group_key("Q1 2025") == ("quarter", 2025, 1)
    assert _period_group_key("as_of:2025-03-31") == ("raw", "as_of:2025-03-31")
    assert _period_group_key("  as_of:2025-03-31  ") == ("raw", "  as_of:2025-03-31  ")
    assert _period_group_key("FY2025") == ("raw", "FY2025")


def test_fact_record_rejects_blank_unit() -> None:
    with pytest.raises(ValueError, match=r"unit must be a non-empty string"):
        FactRecord("metric", "entity", "2025Q1", 1.0, "ev", unit="  ")
