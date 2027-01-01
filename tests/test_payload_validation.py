"""Raw validation preserves independent checks and the typed semantic API."""

from __future__ import annotations

import json
import math
from copy import deepcopy
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from manager_mosaic import Store, validate, validate_payload

FIXTURE = Path(__file__).parent / "fixtures" / "model" / "minimal_store.json"


@pytest.fixture
def payload() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return loaded


@pytest.mark.parametrize(
    ("parts", "value", "message"),
    [
        (("entries", 0, "first"), "unknown", "referenced but not defined"),
        (("entries", 0, "last"), "unknown", "referenced but not defined"),
        (("entries", 0, "last"), "2025Q1", "after last period"),
        (("entries", 0, "peak"), math.inf, "peak must be finite"),
        (("entries", 0, "flag"), "$B", "truncated currency"),
        (("entries", 0, "status"), "INVALID", "is not allowed"),
        (("entries", 0, "pub", "src"), "unknown", "referenced but not defined"),
        (("entries", 0, "mentions", 0, "src"), "unknown", "referenced but not defined"),
        (("entries", 0, "mentions", 0, "period"), "unknown", "referenced but not defined"),
        (("entries", 0, "mentions", 0, "bps"), math.inf, "bps must be finite"),
        (("entries", 0, "mentions", 0, "size"), "$B", "truncated currency"),
        (("themes", 0, "periods", 0), "unknown", "referenced but not defined"),
    ],
)
def test_raw_and_typed_apis_report_independent_semantics(
    payload: dict[str, Any], parts: tuple[str | int, ...], value: Any, message: str
) -> None:
    payload["themes"] = [{"id": "theme", "name": "Theme", "desc": "", "periods": ["2025Q1"]}]
    payload["entries"][0]["first"] = "2025Q2"
    payload["entries"][0]["mentions"][0]["period"] = "2025Q2"
    target: Any = payload
    path = "$"
    for part in parts[:-1]:
        target = target[part]
        path += f"[{part}]" if isinstance(part, int) else f".{part}"
    target[parts[-1]] = value
    path += f"[{parts[-1]}]" if isinstance(parts[-1], int) else f".{parts[-1]}"
    if message == "after last period":
        path = "$.entries[0]"

    raw_violations = validate_payload(payload)
    typed_violations = validate(Store.from_dict(payload))

    assert len(raw_violations) == len(typed_violations) == 1
    assert raw_violations[0].record_id == path
    assert message in raw_violations[0].message
    assert message in typed_violations[0].message


@pytest.mark.parametrize(
    ("last", "period_id", "outside"),
    [
        ("2025Q2", "early", True),
        ("2025Q2", "2025Q1", False),
        ("2025Q2", "2025Q2", False),
        ("2025Q2", "late", True),
        ("2025Q2", "q1-report", False),
        ("2025Q2", "q2-report", False),
        ("q1-meeting", "q1-report", False),
    ],
)
def test_mention_period_range_parity(
    payload: dict[str, Any], last: str, period_id: str, outside: bool
) -> None:
    first_period, last_period = payload["periods"]
    payload["periods"].extend(
        [
            dict(first_period, id="early", sort=0),
            dict(last_period, id="late", sort=3),
            dict(first_period, id="q1-meeting"),
            dict(first_period, id="q1-report"),
            dict(last_period, id="q2-report"),
        ]
    )
    entry = payload["entries"][0]
    entry["last"] = last
    entry["mentions"][0]["period"] = period_id

    raw_violations = validate_payload(payload)
    typed_violations = validate(Store.from_dict(payload))

    message = f"mention period {period_id!r} is outside entry range '2025Q1' to {last!r}"
    assert [(v.record_id, v.message) for v in raw_violations] == (
        [("$.entries[0].mentions[0].period", message)] if outside else []
    )
    assert [(v.record_id, v.message) for v in typed_violations] == (
        [("alpha-fund:mention[0]", message)] if outside else []
    )


@pytest.mark.parametrize(
    ("mention_outside_range", "omit_id", "expected"),
    [
        pytest.param(
            True,
            False,
            [
                ("$.periods[3].id", "None is not of type 'string'"),
                (
                    "$.entries[0].mentions[0].period",
                    "mention period 'late' is outside entry range '2025Q1' to '2025Q2'",
                ),
            ],
            id="mention-outside-range-with-null-id",
        ),
        pytest.param(
            False,
            False,
            [
                ("$.periods[2].id", "None is not of type 'string'"),
                ("$.entries[0]", "first period '2025Q2' is after last period '2025Q1'"),
            ],
            id="entry-inversion-with-null-id",
        ),
        pytest.param(
            False,
            True,
            [
                ("$.periods[2].id", "required field is missing"),
                ("$.entries[0]", "first period '2025Q2' is after last period '2025Q1'"),
            ],
            id="entry-inversion-with-missing-id",
        ),
    ],
)
def test_resolved_mention_range_is_checked_with_an_unrelated_invalid_period(
    payload: dict[str, Any],
    mention_outside_range: bool,
    omit_id: bool,
    expected: list[tuple[str, str]],
) -> None:
    template = payload["periods"][0]
    if mention_outside_range:
        payload["periods"].append(dict(template, id="late", sort=3))
        payload["entries"][0]["mentions"][0]["period"] = "late"
    else:
        payload["entries"][0].update(first="2025Q2", last="2025Q1")
    invalid_period = dict(template, id=None)
    if omit_id:
        del invalid_period["id"]
    payload["periods"].append(invalid_period)

    violations = validate_payload(payload)

    assert [(v.record_id, v.message) for v in violations] == expected
    with pytest.raises(ValueError) as error:
        Store.from_dict(payload)
    for record_id, message in expected:
        assert f"{record_id}: {message}" in str(error.value)


@pytest.mark.parametrize(
    ("duplicate_id", "sort", "high_sort_first", "entry_bounds"),
    [
        pytest.param("2025Q1", 0, False, None, id="mention-first"),
        pytest.param("2025Q2", 1, False, None, id="mention-last"),
        pytest.param("late", 4, False, None, id="mention-period"),
        pytest.param("2025Q1", 3, False, ("2025Q1", "2025Q2"), id="entry-first-q1-sorts-1-3"),
        pytest.param("2025Q1", 3, True, ("2025Q1", "2025Q2"), id="entry-first-q1-sorts-3-1"),
        pytest.param("2025Q1", 3, False, ("2025Q2", "2025Q1"), id="entry-last-q1-sorts-1-3"),
        pytest.param("2025Q1", 3, True, ("2025Q2", "2025Q1"), id="entry-last-q1-sorts-3-1"),
    ],
)
def test_ambiguous_period_keeps_duplicate_diagnostic(
    payload: dict[str, Any],
    duplicate_id: str,
    sort: int,
    high_sort_first: bool,
    entry_bounds: tuple[str, str] | None,
) -> None:
    q1, q2 = payload["periods"]
    duplicate = dict(q1, id=duplicate_id, sort=sort)
    entry = payload["entries"][0]
    if entry_bounds is None:
        payload["periods"].extend([dict(q1, id="late", sort=3), duplicate])
        entry["mentions"][0]["period"] = "late"
        duplicate_index = 3
    else:
        first_q1, second_q1 = (duplicate, q1) if high_sort_first else (q1, duplicate)
        payload["periods"] = [first_q1, q2, second_q1]
        first, last = entry_bounds
        entry.update(first=first, last=last)
        duplicate_index = 2

    raw_violations = validate_payload(payload)

    message = f"identifier {duplicate_id!r} defined twice"
    assert [(v.record_id, v.message) for v in raw_violations] == [
        (f"$.periods[{duplicate_index}].id", message)
    ]
    if entry_bounds is None:
        typed_violations = validate(Store.from_dict(payload))
        assert [(v.record_id, v.message) for v in typed_violations] == [
            (duplicate_id, f"{message} in periods")
        ]


def test_duplicate_entry_endpoint_with_agreeing_sorts_skips_inversion(
    payload: dict[str, Any],
) -> None:
    q1, q2 = payload["periods"]
    payload["periods"].append(dict(q1))
    payload["entries"][0].update(first=q2["id"], last=q1["id"])

    raw_violations = validate_payload(payload)
    typed_violations = validate(Store.from_dict(payload))

    duplicate = "identifier '2025Q1' defined twice"
    assert [(v.record_id, v.message) for v in raw_violations] == [("$.periods[2].id", duplicate)]
    assert [(v.record_id, v.message) for v in typed_violations] == [
        ("2025Q1", f"{duplicate} in periods")
    ]


def test_entry_inversion_is_reported_with_an_unrelated_duplicate_period(
    payload: dict[str, Any],
) -> None:
    q1, q2 = payload["periods"]
    payload["periods"].extend([dict(q1, id="late", sort=3), dict(q1, id="late", sort=4)])
    payload["entries"][0].update(first=q2["id"], last=q1["id"])

    raw_violations = validate_payload(payload)
    typed_violations = validate(Store.from_dict(payload))

    inversion = "first period '2025Q2' is after last period '2025Q1'"
    duplicate = "identifier 'late' defined twice"
    assert [(v.record_id, v.message) for v in raw_violations] == [
        ("$.periods[3].id", duplicate),
        ("$.entries[0]", inversion),
    ]
    assert [(v.record_id, v.message) for v in typed_violations] == [
        ("late", f"{duplicate} in periods"),
        ("alpha-fund", inversion),
    ]


@pytest.mark.parametrize("collection", ["periods", "themes", "documents", "entries"])
def test_duplicate_identifiers_have_source_paths(payload: dict[str, Any], collection: str) -> None:
    payload["themes"] = [{"id": "theme", "name": "Theme", "desc": "", "periods": []}]
    duplicate = deepcopy(payload[collection][0])
    payload[collection].append(duplicate)
    field = "name" if collection == "documents" else "id"
    index = len(payload[collection]) - 1

    raw_violations = validate_payload(payload)
    typed_violations = validate(Store.from_dict(payload))

    assert len(raw_violations) == len(typed_violations) == 1
    assert raw_violations[0].record_id == f"$.{collection}[{index}].{field}"
    assert "defined twice" in raw_violations[0].message
    assert "defined twice" in typed_violations[0].message


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("pub", None),
        ("mentions", None),
        ("mentions", [None]),
        ("mentions", [{"period": [], "src": {}, "size": 36}]),
        ("kind", []),
        ("first", {}),
    ],
)
def test_malformed_prerequisites_preserve_other_semantic_checks(
    payload: dict[str, Any], field: str, value: Any
) -> None:
    payload["entries"][0][field] = value
    payload["entries"][0]["last"] = "unknown"
    payload["entries"][0]["flag"] = "$B"
    original = deepcopy(payload)

    violations = validate_payload(payload)

    assert any(v.record_id.startswith(f"$.entries[0].{field}") for v in violations)
    assert any(
        v.record_id == "$.entries[0].last" and "referenced but not defined" in v.message
        for v in violations
    )
    assert any(
        v.record_id == "$.entries[0].flag" and "truncated currency" in v.message for v in violations
    )
    with pytest.raises(ValueError) as error:
        Store.from_dict(payload)
    assert all(v.record_id in str(error.value) for v in violations)
    assert payload == original


def test_missing_fields_are_each_reported_once(payload: dict[str, Any]) -> None:
    del payload["entries"][0]["id"]
    del payload["entries"][0]["name"]
    del payload["entries"][0]["mentions"][0]["src"]
    del payload["entries"][0]["mentions"][0]["inferred"]

    violations = validate_payload(payload)

    assert sorted(v.record_id for v in violations) == [
        "$.entries[0].id",
        "$.entries[0].mentions[0].inferred",
        "$.entries[0].mentions[0].src",
        "$.entries[0].name",
    ]


@pytest.mark.parametrize(
    ("period_index", "bad_sort"),
    [
        pytest.param(0, None, id="invalid-last-sort"),
        pytest.param(1, None, id="invalid-first-sort"),
        pytest.param(0, -math.inf, id="infinite-last-sort"),
        pytest.param(1, math.inf, id="infinite-first-sort"),
    ],
)
def test_bad_sort_skips_only_range_check(
    payload: dict[str, Any], period_index: int, bad_sort: float | None
) -> None:
    payload["periods"][period_index]["sort"] = bad_sort
    valid_period = payload["periods"][1 - period_index]
    payload["periods"].append(dict(valid_period, id="late", sort=3))
    entry = payload["entries"][0]
    payload["entries"].append(
        dict(entry, id="independent-fund", first="late", last=valid_period["id"], mentions=[])
    )
    entry.update(first="2025Q2", last="2025Q1", status="INVALID")

    violations = validate_payload(payload)

    assert any(v.record_id == f"$.periods[{period_index}].sort" for v in violations)
    assert any(v.record_id == "$.entries[0].status" for v in violations)
    assert [(v.record_id, v.message) for v in violations if "after last period" in v.message] == [
        ("$.entries[1]", f"first period 'late' is after last period {valid_period['id']!r}")
    ]
    with pytest.raises(ValueError) as error:
        Store.from_dict(payload)
    assert all(f"{v.record_id}: {v.message}" in str(error.value) for v in violations)
    assert str(error.value).count("after last period") == 1


@pytest.mark.parametrize("bad", [None, [], "text", 3])
def test_non_mapping_payload_is_reported(bad: Any) -> None:
    assert validate_payload(bad)
    with pytest.raises(ValueError):
        Store.from_dict(bad)


def test_read_only_mapping_payload_preserves_input_contract(payload: dict[str, Any]) -> None:
    payload["entries"][0]["pub"] = MappingProxyType(payload["entries"][0]["pub"])
    readonly = MappingProxyType(payload)
    assert validate_payload(readonly) == []
    assert validate(Store.from_dict(readonly)) == []


@pytest.mark.parametrize("bad", [None, 3, [None], [{"name": []}]])
def test_unusable_documents_skip_only_dependent_references(
    payload: dict[str, Any], bad: Any
) -> None:
    payload["documents"] = bad
    payload["entries"][0]["first"] = "unknown-period"
    violations = validate_payload(payload)
    assert any(v.record_id.startswith("$.documents") for v in violations)
    assert any(v.record_id == "$.entries[0].first" for v in violations)
    assert not any(
        "document " in v.message and "referenced but not defined" in v.message for v in violations
    )
