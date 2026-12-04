"""Tests for yield-curve representation and validation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import Enum

import pytest
from hypothesis import given
from hypothesis import strategies as st

from engine.bonds import DayCountConvention
from engine.common.exceptions import MarketDataValidationError
from engine.market_data import (
    Compounding,
    CurveNode,
    CurveValueType,
    ValueUnit,
    YieldCurve,
    parse_yield_curve,
)
from engine.market_data import curves as curves_module

VALUATION = date(2024, 6, 28)


def node(maturity: str, value: str) -> CurveNode:
    return CurveNode(date.fromisoformat(maturity), Decimal(value))


def zero_curve(**overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "curve_id": "INR-ZERO",
        "currency": "INR",
        "valuation_date": VALUATION,
        "value_type": CurveValueType.ZERO_RATE,
        "day_count": DayCountConvention.ACT_365_FIXED,
        "source": "synthetic",
        "unit": ValueUnit.DECIMAL_FRACTION,
        "compounding": Compounding.ANNUAL,
        "nodes": (node("2025-06-28", "0.068"), node("2029-06-28", "0.071")),
    }
    kwargs.update(overrides)
    return kwargs


def df_curve(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "value_type": CurveValueType.DISCOUNT_FACTOR,
        "unit": None,
        "compounding": None,
        "nodes": (node("2025-06-28", "0.936"), node("2029-06-28", "0.71")),
    }
    base.update(overrides)
    return zero_curve(**base)


def curve_fields(**kwargs: object) -> frozenset[str]:
    with pytest.raises(MarketDataValidationError) as info:
        YieldCurve(**kwargs)  # type: ignore[arg-type]
    return info.value.fields


def curve_messages(**kwargs: object) -> list[str]:
    with pytest.raises(MarketDataValidationError) as info:
        YieldCurve(**kwargs)  # type: ignore[arg-type]
    return [issue.message for issue in info.value.issues]


# --------------------------------------------------------------------------- valid curves


def test_valid_zero_rate_curve() -> None:
    curve = YieldCurve(**zero_curve())  # type: ignore[arg-type]
    assert [n.maturity for n in curve.nodes] == [date(2025, 6, 28), date(2029, 6, 28)]
    assert curve.key == "INR-ZERO"


def test_valid_discount_factor_curve() -> None:
    curve = YieldCurve(**df_curve())  # type: ignore[arg-type]
    assert curve.unit is None
    assert curve.compounding is None


def test_nodes_are_stored_in_maturity_order_whatever_the_input_order() -> None:
    shuffled = (
        node("2029-06-28", "0.071"),
        node("2024-12-28", "0.066"),
        node("2025-06-28", "0.068"),
    )
    curve = YieldCurve(**zero_curve(nodes=shuffled))  # type: ignore[arg-type]
    assert [n.maturity.isoformat() for n in curve.nodes] == [
        "2024-12-28",
        "2025-06-28",
        "2029-06-28",
    ]
    assert curve == YieldCurve(**zero_curve(nodes=tuple(reversed(shuffled))))  # type: ignore[arg-type]


def test_list_of_nodes_is_frozen_into_a_tuple() -> None:
    curve = YieldCurve(**zero_curve(nodes=[node("2025-06-28", "0.068")]))  # type: ignore[arg-type]
    assert isinstance(curve.nodes, tuple)
    hash(curve)


def test_single_node_curve_is_accepted() -> None:
    assert len(YieldCurve(**zero_curve(nodes=(node("2025-06-28", "0.068"),))).nodes) == 1  # type: ignore[arg-type]


@pytest.mark.parametrize("value", ["1.0001", "1.25"])
def test_discount_factors_above_one_are_allowed_for_negative_rates(value: str) -> None:
    curve = YieldCurve(**df_curve(nodes=(node("2025-06-28", value),)))  # type: ignore[arg-type]
    assert curve.nodes[0].value == Decimal(value)


def test_negative_zero_rates_are_allowed() -> None:
    curve = YieldCurve(**zero_curve(nodes=(node("2025-06-28", "-0.005"),)))  # type: ignore[arg-type]
    assert curve.nodes[0].value == Decimal("-0.005")


# --------------------------------------------------------------------------- invalid curves


def test_empty_curve_is_rejected() -> None:
    assert curve_fields(**zero_curve(nodes=())) == {"nodes"}


def test_duplicate_nodes_are_rejected_as_duplicates() -> None:
    nodes = (node("2025-06-28", "0.068"), node("2025-06-28", "0.0680"))
    messages = curve_messages(**zero_curve(nodes=nodes))
    assert messages == ["duplicate node for maturity 2025-06-28"]


def test_conflicting_nodes_are_rejected_as_conflicts() -> None:
    nodes = (node("2025-06-28", "0.068"), node("2025-06-28", "0.07"))
    messages = curve_messages(**zero_curve(nodes=nodes))
    assert messages == ["conflicting nodes for maturity 2025-06-28: 0.068, 0.07"]


@pytest.mark.parametrize("maturity", ["2024-06-28", "2024-06-27", "2000-01-01"])
def test_nodes_must_mature_after_the_valuation_date(maturity: str) -> None:
    fields = curve_fields(**zero_curve(nodes=(node(maturity, "0.05"),)))
    assert fields == {"nodes[0].maturity"}


@pytest.mark.parametrize("value", ["0", "-0.5"])
def test_discount_factors_must_be_positive(value: str) -> None:
    assert curve_fields(**df_curve(nodes=(node("2025-06-28", value),))) == {"nodes[0].value"}


@pytest.mark.parametrize("value", ["-1", "-1.5"])
def test_zero_rates_at_or_below_minus_100_percent_are_rejected(value: str) -> None:
    fields = curve_fields(
        **zero_curve(nodes=(node("2025-06-28", "0.05"), node("2026-06-28", value)))
    )
    assert fields == {"nodes[1].value"}


def test_zero_rate_bound_respects_the_unit() -> None:
    nodes = (node("2025-06-28", "-100"),)
    assert curve_fields(**zero_curve(unit=ValueUnit.PERCENT, nodes=nodes)) == {"nodes[0].value"}
    ok = YieldCurve(**zero_curve(unit=ValueUnit.BASIS_POINTS, nodes=nodes))  # type: ignore[arg-type]
    assert ok.nodes[0].value == Decimal(-100)  # -100 bp = -1%, valid


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"unit": None}, {"unit"}),
        ({"unit": ValueUnit.PERCENT_OF_PAR}, {"unit"}),
        ({"compounding": None}, {"compounding"}),
        ({"day_count": None}, {"day_count"}),
        ({"currency": "inr"}, {"currency"}),
        ({"curve_id": ""}, {"curve_id"}),
        ({"source": None}, {"source"}),
        ({"valuation_date": "2024-06-28"}, {"valuation_date"}),
        ({"value_type": "ZERO_RATE"}, {"value_type"}),
        ({"nodes": "nodes"}, {"nodes"}),
        ({"nodes": ({"maturity": "2025-01-01", "value": "0.05"},)}, {"nodes[0]"}),
    ],
)
def test_invalid_curve_fields(overrides: dict[str, object], expected: set[str]) -> None:
    assert curve_fields(**zero_curve(**overrides)) == expected


@pytest.mark.parametrize("field", ["unit", "compounding"])
def test_discount_factor_curve_rejects_rate_terms(field: str) -> None:
    value = ValueUnit.DECIMAL_FRACTION if field == "unit" else Compounding.ANNUAL
    assert curve_fields(**df_curve(**{field: value})) == {field}


@pytest.mark.parametrize(
    ("maturity", "value", "field"),
    [
        (date(2025, 6, 28), 0.05, "value"),
        (date(2025, 6, 28), Decimal("NaN"), "value"),
        ("2025-06-28", Decimal("0.05"), "maturity"),
    ],
)
def test_curve_node_validates_its_own_types(maturity: object, value: object, field: str) -> None:
    with pytest.raises(MarketDataValidationError) as info:
        CurveNode(maturity, value)  # type: ignore[arg-type]
    assert info.value.fields == {field}


# --------------------------------------------------------------------------- parser


def raw_curve(**overrides: object) -> dict[str, object]:
    raw: dict[str, object] = {
        "curve_id": "INR-ZERO",
        "currency": "INR",
        "valuation_date": "2024-06-28",
        "value_type": "ZERO_RATE",
        "unit": "DECIMAL_FRACTION",
        "compounding": "ANNUAL",
        "day_count": "ACT_365_FIXED",
        "source": "synthetic",
        "nodes": [
            {"maturity": "2029-06-28", "value": "0.071"},
            {"maturity": "2025-06-28", "value": "0.068"},
        ],
    }
    raw.update(overrides)
    return raw


def test_parser_builds_the_same_curve_as_direct_construction() -> None:
    assert parse_yield_curve(raw_curve()) == YieldCurve(**zero_curve())  # type: ignore[arg-type]


def test_to_dict_round_trips() -> None:
    curve = YieldCurve(**zero_curve())  # type: ignore[arg-type]
    assert parse_yield_curve(curve.to_dict()) == curve


@pytest.mark.parametrize(
    ("nodes", "expected"),
    [
        ([{"maturity": "2025-06-28", "value": 0.068}], {"nodes[0].value"}),
        ([{"maturity": "2025-02-30", "value": "0.068"}], {"nodes[0].maturity"}),
        ([{"maturity": "2025-06-28"}], {"nodes[0].value"}),
        ([{"maturity": "2025-06-28", "value": "0.1", "tenor": "1Y"}], {"nodes[0].tenor"}),
        (["0.068"], {"nodes[0]"}),
        ("not a list", {"nodes"}),
        ([], {"nodes"}),
    ],
)
def test_parser_reports_node_problems_with_their_index(nodes: object, expected: set[str]) -> None:
    with pytest.raises(MarketDataValidationError) as info:
        parse_yield_curve(raw_curve(nodes=nodes))
    assert info.value.fields == expected


# --------------------------------------------------------------------------- properties


@given(
    st.lists(
        st.tuples(
            st.dates(min_value=date(2024, 6, 29), max_value=date(2100, 1, 1)),
            st.decimals(min_value=Decimal("-0.5"), max_value=Decimal("0.5"), places=6),
        ),
        min_size=1,
        max_size=15,
        unique_by=lambda pair: pair[0],
    ),
    st.randoms(use_true_random=False),
)
def test_property_curve_is_independent_of_node_order(
    pairs: list[tuple[date, Decimal]], rng: object
) -> None:
    nodes = [CurveNode(maturity, value) for maturity, value in pairs]
    shuffled = list(nodes)
    rng.shuffle(shuffled)  # type: ignore[attr-defined]
    first = YieldCurve(**zero_curve(nodes=tuple(nodes)))  # type: ignore[arg-type]
    second = YieldCurve(**zero_curve(nodes=tuple(shuffled)))  # type: ignore[arg-type]
    assert first == second
    maturities = [n.maturity for n in first.nodes]
    assert maturities == sorted(maturities)
    assert len(set(maturities)) == len(maturities)


def test_discount_factor_curve_round_trips_without_rate_terms() -> None:
    curve = YieldCurve(**df_curve())  # type: ignore[arg-type]
    data = curve.to_dict()
    assert "unit" not in data
    assert "compounding" not in data
    assert parse_yield_curve(data) == curve


class _ExtendedValueType(Enum):
    ZERO_RATE = "ZERO_RATE"
    DISCOUNT_FACTOR = "DISCOUNT_FACTOR"
    FORWARD_RATE = "FORWARD_RATE"


def test_unhandled_curve_value_type_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(curves_module, "CurveValueType", _ExtendedValueType)
    with pytest.raises(MarketDataValidationError, match="no validation rules"):
        YieldCurve(**zero_curve(value_type=_ExtendedValueType.FORWARD_RATE))  # type: ignore[arg-type]
