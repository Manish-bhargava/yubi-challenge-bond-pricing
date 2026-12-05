"""Discount factors from snapshot curves.

Expected values are derived independently of the engine's code path:

* simple and whole-period compounding: exact rational arithmetic;
* fractional powers and log-linear interpolation: via square roots. Halfway
  between two nodes (in curve time), log-linear interpolation must give the
  geometric mean ``sqrt(DF1 x DF2)``; halfway to the first node it gives
  ``sqrt(DF1)`` (the curve starts at DF = 1);
* continuous compounding: checked through ``DF x e^(r t) = 1``.

All local arithmetic uses an explicit 34-digit ROUND_HALF_EVEN context.
"""

from __future__ import annotations

import dataclasses
import itertools
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from engine.bonds import DayCountConvention
from engine.common.exceptions import MissingMarketDataError, PricingError
from engine.common.precision import financial_context
from engine.market_data import Compounding, CurveNode, CurveValueType, ValueUnit, YieldCurve
from engine.pricing import DiscountCurve, DiscountNode

_CTX = Context(prec=34, rounding=ROUND_HALF_EVEN)
VALUATION = date(2024, 1, 15)
ACT360 = DayCountConvention.ACT_360
ACT365 = DayCountConvention.ACT_365_FIXED


def days(n: int) -> date:
    return VALUATION + timedelta(days=n)


def close(actual: Decimal, expected: Decimal, tolerance: str = "1E-31") -> bool:
    return abs(_CTX.subtract(actual, expected)) <= Decimal(tolerance)


def df_curve(*nodes: tuple[date, str], day_count: DayCountConvention = ACT360) -> DiscountCurve:
    return DiscountCurve.from_yield_curve(
        YieldCurve(
            curve_id="INR-DF",
            currency="INR",
            valuation_date=VALUATION,
            value_type=CurveValueType.DISCOUNT_FACTOR,
            day_count=day_count,
            source="synthetic",
            nodes=tuple(CurveNode(day, Decimal(value)) for day, value in nodes),
        )
    )


def zero_curve(
    maturity: date,
    rate: str,
    compounding: Compounding,
    *,
    day_count: DayCountConvention = ACT365,
    unit: ValueUnit = ValueUnit.DECIMAL_FRACTION,
) -> DiscountCurve:
    return DiscountCurve.from_yield_curve(
        YieldCurve(
            curve_id="INR-ZERO",
            currency="INR",
            valuation_date=VALUATION,
            value_type=CurveValueType.ZERO_RATE,
            day_count=day_count,
            source="synthetic",
            unit=unit,
            compounding=compounding,
            nodes=(CurveNode(maturity, Decimal(rate)),),
        )
    )


# --------------------------------------------------------------------------- discount-factor curves


def test_valuation_date_and_node_dates_return_exact_values() -> None:
    curve = df_curve((days(180), "0.97"), (days(360), "0.94"))
    assert curve.discount_factor(VALUATION) == 1
    assert curve.discount_factor(days(180)) == Decimal("0.97")
    assert curve.discount_factor(days(360)) == Decimal("0.94")


def test_a_later_node_returns_its_own_value_not_a_rounded_interpolation() -> None:
    # Interpolating to this node would compute ln 0.999 + (ln 0.3 - ln 0.999) and then exp,
    # which rounds to 0.2999999999999999999999999999999999 at 34 digits. The node is exact.
    curve = df_curve((days(180), "0.999"), (days(360), "0.3"))
    assert curve.discount_factor(days(360)) == Decimal("0.3")


def test_log_linear_interpolation_halfway_is_the_geometric_mean() -> None:
    curve = df_curve((days(180), "0.97"), (days(360), "0.94"))
    expected = _CTX.sqrt(_CTX.multiply(Decimal("0.97"), Decimal("0.94")))
    assert close(curve.discount_factor(days(270)), expected)


def test_before_the_first_node_the_curve_starts_at_one() -> None:
    curve = df_curve((days(180), "0.97"), (days(360), "0.94"))
    assert close(curve.discount_factor(days(90)), _CTX.sqrt(Decimal("0.97")))


def test_discount_factors_above_one_are_supported() -> None:
    # Negative rates: DF > 1 and increasing; interpolation still log-linear.
    curve = df_curve((days(180), "1.004"), (days(360), "1.009"))
    expected = _CTX.sqrt(_CTX.multiply(Decimal("1.004"), Decimal("1.009")))
    assert close(curve.discount_factor(days(270)), expected)
    assert curve.discount_factor(days(270)) > 1


def test_no_extrapolation_after_the_last_node() -> None:
    curve = df_curve((days(180), "0.97"))
    with pytest.raises(MissingMarketDataError, match="extrapolation is not allowed") as excinfo:
        curve.discount_factor(days(181))
    assert excinfo.value.kind == "curve point"


def test_dates_before_the_valuation_date_are_rejected() -> None:
    curve = df_curve((days(180), "0.97"))
    with pytest.raises(PricingError, match="before the curve valuation date"):
        curve.discount_factor(VALUATION - timedelta(days=1))


@pytest.mark.parametrize("bad", ["2024-03-01", None, 20240301])
def test_discount_factor_needs_a_plain_date(bad: object) -> None:
    with pytest.raises(PricingError):
        df_curve((days(180), "0.97")).discount_factor(bad)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- zero-rate curves


def test_simple_rate() -> None:
    # 1 / (1 + 0.06 x 180/360) = 1 / 1.03
    curve = zero_curve(days(180), "0.06", Compounding.SIMPLE, day_count=ACT360)
    assert curve.discount_factor(days(180)) == _CTX.divide(Decimal(1), Decimal("1.03"))


@pytest.mark.parametrize(
    ("compounding", "growth"),
    [
        (Compounding.ANNUAL, "1.05"),  # (1 + 0.05)^1
        (Compounding.SEMI_ANNUAL, "1.050625"),  # (1 + 0.025)^2
        (Compounding.QUARTERLY, "1.0509453369140625"),  # 1.0125^2 = 1.02515625, squared
    ],
)
def test_periodic_compounding_over_one_year(compounding: Compounding, growth: str) -> None:
    # 2024-01-15 -> 2025-01-14 is 365 days, so t = 1 under ACT/365F.
    curve = zero_curve(days(365), "0.05", compounding)
    assert close(curve.discount_factor(days(365)), _CTX.divide(Decimal(1), Decimal(growth)))


def test_monthly_compounding_over_one_year() -> None:
    base = _CTX.add(Decimal(1), _CTX.divide(Decimal("0.05"), Decimal(12)))
    growth = Decimal(1)
    for _ in range(12):
        growth = _CTX.multiply(growth, base)
    curve = zero_curve(days(365), "0.05", Compounding.MONTHLY)
    assert close(curve.discount_factor(days(365)), _CTX.divide(Decimal(1), growth), "1E-30")


def test_fractional_period_power() -> None:
    # Annual compounding over half a year (180/360): (1.05)^-0.5 = 1 / sqrt(1.05).
    curve = zero_curve(days(180), "0.05", Compounding.ANNUAL, day_count=ACT360)
    expected = _CTX.divide(Decimal(1), _CTX.sqrt(Decimal("1.05")))
    assert close(curve.discount_factor(days(180)), expected)


def test_continuous_compounding() -> None:
    curve = zero_curve(days(365), "0.05", Compounding.CONTINUOUS)
    factor = curve.discount_factor(days(365))
    assert close(_CTX.multiply(factor, _CTX.exp(Decimal("0.05"))), Decimal(1))


@pytest.mark.parametrize(
    ("unit", "rate"),
    [
        (ValueUnit.DECIMAL_FRACTION, "0.05"),
        (ValueUnit.PERCENT, "5"),
        (ValueUnit.BASIS_POINTS, "500"),
    ],
)
def test_rate_units_are_converted_exactly(unit: ValueUnit, rate: str) -> None:
    curve = zero_curve(days(365), rate, Compounding.ANNUAL, unit=unit)
    assert close(curve.discount_factor(days(365)), _CTX.divide(Decimal(1), Decimal("1.05")))


def test_negative_zero_rate_gives_a_discount_factor_above_one() -> None:
    curve = zero_curve(days(365), "-0.01", Compounding.ANNUAL)
    factor = curve.discount_factor(days(365))
    assert close(factor, _CTX.divide(Decimal(1), Decimal("0.99")))
    assert factor > 1


def test_zero_rate_curve_interpolates_on_discount_factors() -> None:
    # Two simple-rate nodes; halfway in time the DF is the geometric mean of the node DFs.
    curve = DiscountCurve.from_yield_curve(
        YieldCurve(
            curve_id="INR-ZERO",
            currency="INR",
            valuation_date=VALUATION,
            value_type=CurveValueType.ZERO_RATE,
            day_count=ACT360,
            source="synthetic",
            unit=ValueUnit.DECIMAL_FRACTION,
            compounding=Compounding.SIMPLE,
            nodes=(CurveNode(days(180), Decimal("0.06")), CurveNode(days(360), Decimal("0.07"))),
        )
    )
    df1 = _CTX.divide(Decimal(1), Decimal("1.03"))  # 1 + 0.06 x 0.5
    df2 = _CTX.divide(Decimal(1), Decimal("1.07"))  # 1 + 0.07 x 1
    assert close(curve.discount_factor(days(270)), _CTX.sqrt(_CTX.multiply(df1, df2)))


# --------------------------------------------------------------------------- rejected curves


def test_icma_is_not_a_curve_time_measure() -> None:
    with pytest.raises(PricingError, match="cannot be a curve time measure"):
        df_curve((days(180), "0.97"), day_count=DayCountConvention.ACT_ACT_ICMA)


def test_nodes_at_the_same_thirty_360_time_are_rejected() -> None:
    # From 2024-01-30 (D1 = 30), Bond Basis turns D2 = 31 into 30, so 2024-03-30 and
    # 2024-03-31 are both 60 days away: two nodes at the same curve time.
    curve = YieldCurve(
        curve_id="INR-DF",
        currency="INR",
        valuation_date=date(2024, 1, 30),
        value_type=CurveValueType.DISCOUNT_FACTOR,
        day_count=DayCountConvention.THIRTY_360_BOND_BASIS,
        source="synthetic",
        nodes=(
            CurveNode(date(2024, 3, 30), Decimal("0.99")),
            CurveNode(date(2024, 3, 31), Decimal("0.98")),
        ),
    )
    with pytest.raises(PricingError, match="not later in THIRTY_360_BOND_BASIS time"):
        DiscountCurve.from_yield_curve(curve)


def test_node_at_time_zero_is_rejected() -> None:
    # From 2024-01-30, 2024-01-31 is 0 days in 30/360 Bond Basis (D1 = 30, so D2 31 -> 30).
    curve = YieldCurve(
        curve_id="INR-DF",
        currency="INR",
        valuation_date=date(2024, 1, 30),
        value_type=CurveValueType.DISCOUNT_FACTOR,
        day_count=DayCountConvention.THIRTY_360_BOND_BASIS,
        source="synthetic",
        nodes=(CurveNode(date(2024, 1, 31), Decimal("0.999")),),
    )
    with pytest.raises(PricingError, match="valuation date"):
        DiscountCurve.from_yield_curve(curve)


def test_simple_rate_with_non_positive_growth_is_rejected() -> None:
    # 1 + (-0.9) x 720/360 = -0.8
    with pytest.raises(PricingError, match=r"1 \+ r t <= 0"):
        zero_curve(days(720), "-0.9", Compounding.SIMPLE, day_count=ACT360)


def test_from_yield_curve_needs_a_yield_curve() -> None:
    with pytest.raises(PricingError, match="curve"):
        DiscountCurve.from_yield_curve("INR-ZERO")  # type: ignore[arg-type]


def test_discount_curve_is_immutable_and_deterministic() -> None:
    a = df_curve((days(180), "0.97"), (days(360), "0.94"))
    b = df_curve((days(180), "0.97"), (days(360), "0.94"))
    assert a == b
    assert a.discount_factor(days(200)) == b.discount_factor(days(200))
    with pytest.raises(dataclasses.FrozenInstanceError):
        a.curve_id = "OTHER"  # type: ignore[misc]


# --------------------------------------------------------------------------- properties

_FALLING = df_curve((days(100), "0.99"), (days(400), "0.95"), (days(900), "0.88"))


@settings(max_examples=200, deadline=None)
@given(st.integers(1, 900))
def test_property_interpolated_factors_stay_between_neighbouring_nodes(offset: int) -> None:
    factor = _FALLING.discount_factor(days(offset))
    knots = [
        (0, Decimal(1)),
        (100, Decimal("0.99")),
        (400, Decimal("0.95")),
        (900, Decimal("0.88")),
    ]
    for (left_day, left), (right_day, right) in itertools.pairwise(knots):
        if left_day <= offset <= right_day:
            assert right <= factor <= left
    later = _FALLING.discount_factor(days(min(offset + 1, 900)))
    assert later <= factor


def test_unhandled_compounding_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    import enum

    from engine.pricing import discounting as discounting_module

    members = {m.name: m.value for m in Compounding} | {"DAILY": "DAILY"}
    extended = enum.Enum("Extended", members)  # type: ignore[misc]
    monkeypatch.setattr(discounting_module, "Compounding", extended)
    with pytest.raises(PricingError, match="is not supported"):
        zero_curve(days(365), "0.05", Compounding.ANNUAL)


# --------------------------------------------------------------------------- direct construction


def _node(day: date, factor: str, time: Fraction | None = None) -> DiscountNode:
    value = Decimal(factor)
    with financial_context():
        log = value.ln()
    return DiscountNode(
        day, time if time is not None else Fraction((day - VALUATION).days, 360), value, log
    )


def test_direct_construction_accepts_a_valid_curve() -> None:
    curve = DiscountCurve("INR-DF", "INR", VALUATION, ACT360, (_node(days(180), "0.97"),))
    assert curve.discount_factor(days(180)) == Decimal("0.97")


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"curve_id": ""}, "curve_id"),
        ({"currency": "inr"}, "currency"),
        ({"valuation_date": "2024-01-15"}, "valuation_date"),
        ({"day_count": DayCountConvention.ACT_ACT_ICMA}, "day_count"),
        ({"day_count": "ACT_360"}, "day_count"),
        ({"nodes": ()}, "nodes"),
        ({"nodes": [_node(days(180), "0.97")]}, "nodes"),
        ({"nodes": (_node(days(180), "0.97"), _node(days(90), "0.98"))}, "nodes[1].maturity"),
        ({"nodes": (_node(days(180), "0.97", Fraction(0)),)}, "nodes[0].time"),
        (
            {
                "nodes": (
                    DiscountNode(days(180), Fraction(1, 2), Decimal("0.97"), Decimal("-0.03")),
                )
            },
            "nodes[0].log_discount_factor",
        ),
        (
            {"nodes": (DiscountNode(days(180), Fraction(1, 2), Decimal("-0.97"), Decimal(0)),)},
            "nodes[0].discount_factor",
        ),
        (
            {"nodes": (DiscountNode(days(180), Fraction(1, 2), 0.97, Decimal(0)),)},  # type: ignore[arg-type]
            "nodes[0].discount_factor",
        ),
        (
            {"nodes": (DiscountNode("2024-07-13", Fraction(1, 2), Decimal("0.97"), Decimal(0)),)},  # type: ignore[arg-type]
            "nodes[0]",
        ),
    ],
)
def test_direct_construction_is_validated(overrides: dict[str, object], field: str) -> None:
    arguments: dict[str, object] = {
        "curve_id": "INR-DF",
        "currency": "INR",
        "valuation_date": VALUATION,
        "day_count": ACT360,
        "nodes": (_node(days(180), "0.97"),),
    } | overrides
    with pytest.raises(PricingError) as excinfo:
        DiscountCurve(**arguments)  # type: ignore[arg-type]
    assert field in excinfo.value.fields
