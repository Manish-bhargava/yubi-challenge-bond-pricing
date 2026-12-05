"""Curve-based bond pricing.

Most curves here are discount-factor curves with nodes exactly on the payment
(and settlement) dates, so expected prices are plain sums of hand-computed
cash flows times given discount factors: no interpolation is involved in the
expectation. Coupon amounts in expectations are written from the approved
formulas (principal x rate / frequency; stubs from hand-counted days), never
read back from the engine. Local arithmetic uses an explicit 34-digit context.
Weekdays: 2024-08-31 Sat, 2024-08-30 Fri, 2024-09-02 Mon.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from engine.bonds import Bond, DayCountConvention, parse_bond
from engine.cashflows import accrued_interest
from engine.common.exceptions import (
    MissingMarketDataError,
    NumericPolicyError,
    PricingError,
    SettlementError,
)
from engine.market_data import (
    Compounding,
    CurveNode,
    CurveValueType,
    MarketDataSnapshot,
    ValueUnit,
    YieldCurve,
)
from engine.pricing import BondPrice, CashFlowValuation, price_bond
from engine.schedules import (
    BusinessCalendar,
    CouponSchedule,
    StubConvention,
    Weekday,
    generate_schedule,
)

_CTX = Context(prec=34, rounding=ROUND_HALF_EVEN)
VALUATION = date(2024, 1, 15)
CALENDAR = BusinessCalendar(
    calendar_id="WEEKENDS_ONLY",
    weekend_days=frozenset({Weekday.SATURDAY, Weekday.SUNDAY}),
    holidays=frozenset(),
    valid_from=date(1900, 1, 1),
    valid_until=date(2200, 12, 31),
)


def d(text: str) -> date:
    return date.fromisoformat(text)


def exact(value: Fraction) -> Decimal:
    return _CTX.divide(Decimal(value.numerator), Decimal(value.denominator))


def total(*terms: tuple[object, str]) -> Decimal:
    """sum(amount x DF) in the local 34-digit context."""
    result = Decimal(0)
    for amount, factor in terms:
        value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
        result = _CTX.add(result, _CTX.multiply(value, Decimal(factor)))
    return result


def close(actual: Decimal, expected: Decimal, tolerance: str = "1E-28") -> bool:
    return abs(_CTX.subtract(actual, expected)) <= Decimal(tolerance)


def make_bond(**overrides: object) -> Bond:
    raw: dict[str, object] = {
        "bond_id": "FRB-TEST",
        "instrument_type": "FIXED_RATE_BULLET",
        "currency": "INR",
        "principal": "100",
        "issue_date": "2024-01-15",
        "maturity_date": "2026-01-15",
        "coupon_rate": "0.05",
        "coupon_frequency": "ANNUAL",
        "day_count": "ACT_365_FIXED",
        "business_day_convention": "UNADJUSTED",
        "calendar": "WEEKENDS_ONLY",
    }
    raw.update(overrides)
    return parse_bond({k: v for k, v in raw.items() if v is not None})


def zero_bond(**overrides: object) -> Bond:
    base: dict[str, object] = {
        "instrument_type": "ZERO_COUPON",
        "coupon_rate": None,
        "coupon_frequency": None,
    }
    return make_bond(**{**base, **overrides})


def df_snapshot(*nodes: tuple[str, str], currency: str = "INR") -> MarketDataSnapshot:
    curve = YieldCurve(
        curve_id="CURVE",
        currency=currency,
        valuation_date=VALUATION,
        value_type=CurveValueType.DISCOUNT_FACTOR,
        day_count=DayCountConvention.ACT_365_FIXED,
        source="synthetic",
        nodes=tuple(CurveNode(d(day), Decimal(value)) for day, value in nodes),
    )
    return snapshot_with(curve)


def zero_snapshot(rate: str, maturity: str = "2035-01-15") -> MarketDataSnapshot:
    curve = YieldCurve(
        curve_id="CURVE",
        currency="INR",
        valuation_date=VALUATION,
        value_type=CurveValueType.ZERO_RATE,
        day_count=DayCountConvention.ACT_365_FIXED,
        source="synthetic",
        unit=ValueUnit.DECIMAL_FRACTION,
        compounding=Compounding.ANNUAL,
        nodes=(CurveNode(d(maturity), Decimal(rate)),),
    )
    return snapshot_with(curve)


def snapshot_with(curve: YieldCurve) -> MarketDataSnapshot:
    return MarketDataSnapshot(
        snapshot_id="SNAP-PRICING",
        valuation_date=VALUATION,
        created_at=datetime(2024, 1, 15, 18, 0, tzinfo=UTC),
        max_observation_age_days=None,
        curves=(curve,),
    )


def price(
    bond: Bond,
    snapshot: MarketDataSnapshot,
    settlement: str = "2024-01-15",
    stub: StubConvention | None = None,
) -> BondPrice:
    schedule = generate_schedule(bond, CALENDAR, stub=stub)
    return price_bond(bond, schedule, snapshot, curve_id="CURVE", settlement_date=d(settlement))


TWO_YEAR = df_snapshot(("2025-01-15", "0.95"), ("2026-01-15", "0.90"))


# --------------------------------------------------------------------------- zero-coupon


@pytest.mark.parametrize(("percent", "dirty"), [("100", "900"), ("102.5", "922.5")])
def test_zero_coupon_price_is_the_discounted_redemption(percent: str, dirty: str) -> None:
    result = price(zero_bond(principal="1000", redemption_percent=percent), TWO_YEAR)
    assert result.dirty_price == Decimal(dirty)  # 1000 x percent/100 x 0.90
    assert result.accrued_interest == 0
    assert result.clean_price == result.dirty_price
    assert result.clean_price_per_100 == Decimal(dirty) / 10
    assert len(result.cash_flows) == 1


# --------------------------------------------------------------------------- fixed-rate bullets


def test_annual_bullet_on_curve_nodes() -> None:
    # 5 x 0.95 + 105 x 0.90 = 99.25
    result = price(make_bond(), TWO_YEAR)
    assert result.dirty_price == Decimal("99.25")
    assert result.clean_price == Decimal("99.25")
    assert result.dirty_price_per_100 == Decimal("99.25")


def test_price_per_100_is_independent_of_face_value() -> None:
    result = price(make_bond(principal="250000"), TWO_YEAR)
    assert result.dirty_price == Decimal("248125")  # 250000 x 0.9925
    assert result.dirty_price_per_100 == Decimal("99.25")


def test_non_par_redemption() -> None:
    # 5 x 0.95 + (5 + 101) x 0.90 = 100.15
    result = price(make_bond(redemption_percent="101"), TWO_YEAR)
    assert result.dirty_price == Decimal("100.15")


@pytest.mark.parametrize(
    ("frequency", "dates"),
    [
        ("SEMI_ANNUAL", ["2024-07-15", "2025-01-15"]),
        ("QUARTERLY", ["2024-04-15", "2024-07-15", "2024-10-15", "2025-01-15"]),
        ("MONTHLY", ["2024-02-15", "2024-03-15", "2024-04-15"]),
    ],
)
def test_coupon_frequencies(frequency: str, dates: list[str]) -> None:
    per_year = {"SEMI_ANNUAL": 2, "QUARTERLY": 4, "MONTHLY": 12}[frequency]
    factors = [f"0.{999 - 7 * i}" for i in range(len(dates))]  # 0.999, 0.992, ...
    bond = make_bond(coupon_frequency=frequency, maturity_date=dates[-1], principal="1000")
    coupon = exact(Fraction(1000) * Fraction(5, 100) / per_year)
    expected = total(*[(coupon, f) for f in factors], (Decimal(1000), factors[-1]))
    snapshot = df_snapshot(*zip(dates, factors, strict=True))
    assert close(price(bond, snapshot).dirty_price, expected, "1E-29")


def test_short_initial_stub() -> None:
    # Stub 2024-03-01 -> 2024-07-15: 136 days of a 182-day ICMA reference period.
    bond = make_bond(
        issue_date="2024-03-01",
        maturity_date="2025-01-15",
        coupon_frequency="SEMI_ANNUAL",
        day_count="ACT_ACT_ICMA",
        principal="1000",
    )
    stub = exact(Fraction(1000) * Fraction(5, 100) * Fraction(136, 364))
    # Settle on the issue date (a curve node), so values move forward by DF = 0.995.
    snapshot = df_snapshot(("2024-03-01", "0.995"), ("2024-07-15", "0.98"), ("2025-01-15", "0.96"))
    expected = _CTX.divide(
        total((stub, "0.98"), (Decimal(25), "0.96"), (Decimal(1000), "0.96")), Decimal("0.995")
    )
    result = price(bond, snapshot, settlement="2024-03-01", stub=StubConvention.SHORT_INITIAL)
    assert result.accrued_interest == 0
    assert close(result.dirty_price, expected)


def test_long_final_stub() -> None:
    # Last period 2024-01-15 -> 2024-10-01 (long final): 182/182 + 78/184 of ICMA periods.
    bond = make_bond(
        maturity_date="2024-10-01",
        coupon_frequency="SEMI_ANNUAL",
        day_count="ACT_ACT_ICMA",
        principal="1000",
    )
    stub = exact(Fraction(50) * (Fraction(1, 2) + Fraction(78, 368)))
    snapshot = df_snapshot(("2024-10-01", "0.97"))
    expected = total((stub, "0.97"), (Decimal(1000), "0.97"))
    assert close(price(bond, snapshot, stub=StubConvention.LONG_FINAL).dirty_price, expected)


def test_payments_are_discounted_at_their_adjusted_dates() -> None:
    # FOLLOWING: maturity Sat 2024-08-31 pays Mon 2024-09-02; the node sits on the Monday.
    bond = make_bond(
        issue_date="2023-08-31",
        maturity_date="2024-08-31",
        coupon_frequency="SEMI_ANNUAL",
        business_day_convention="FOLLOWING",
    )
    snapshot = df_snapshot(("2024-02-29", "0.98"), ("2024-09-02", "0.95"))
    result = price(bond, snapshot, settlement="2024-01-15")
    # 2.5 x 0.98 + 102.5 x 0.95 exactly: the Monday node is used, not interpolation.
    assert result.dirty_price == total((Decimal("2.5"), "0.98"), (Decimal("102.5"), "0.95"))


def test_modified_following_payment_before_maturity_uses_that_date() -> None:
    # MODIFIED_FOLLOWING: Sat 2024-08-31 pays Fri 2024-08-30; the curve ends on the Friday.
    bond = make_bond(
        issue_date="2023-08-31",
        maturity_date="2024-08-31",
        coupon_frequency="SEMI_ANNUAL",
        business_day_convention="MODIFIED_FOLLOWING",
    )
    snapshot = df_snapshot(("2024-02-29", "0.98"), ("2024-08-30", "0.95"))
    result = price(bond, snapshot)
    assert result.dirty_price == total((Decimal("2.5"), "0.98"), (Decimal("102.5"), "0.95"))


# --------------------------------------------------------------------------- settlement


def test_settlement_after_valuation_moves_values_forward() -> None:
    # Node on the settlement date: dirty = (5 x 0.95 + 105 x 0.90) / 0.975.
    snapshot = df_snapshot(("2024-07-15", "0.975"), ("2025-01-15", "0.95"), ("2026-01-15", "0.90"))
    result = price(make_bond(), snapshot, settlement="2024-07-15")
    assert result.settlement_discount_factor == Decimal("0.975")
    assert close(result.dirty_price, _CTX.divide(Decimal("99.25"), Decimal("0.975")))
    # Accrued 2024-01-15 -> 2024-07-15 = 182 days ACT/365F: 100 x 0.05 x 182/365.
    assert result.accrued_interest == exact(Fraction(5 * 182, 365))
    assert result.clean_price == _CTX.subtract(result.dirty_price, result.accrued_interest)


def test_cash_flows_paid_before_settlement_are_excluded() -> None:
    snapshot = df_snapshot(("2025-03-03", "0.94"), ("2026-01-15", "0.90"))
    result = price(make_bond(), snapshot, settlement="2025-03-03")
    paid = [v.cash_flow.payment_date for v in result.cash_flows]
    assert paid == [d("2026-01-15"), d("2026-01-15")]
    assert close(result.dirty_price, _CTX.divide(Decimal("94.5"), Decimal("0.94")))  # 105 x 0.90


@pytest.mark.parametrize(
    ("settlement", "message"),
    [
        ("2025-01-15", "coupon-entitlement"),  # on a coupon date
        ("2026-01-15", "contractual maturity"),
        ("2024-01-14", "before the issue date"),
    ],
)
def test_phase_5_settlement_rules_are_enforced(settlement: str, message: str) -> None:
    with pytest.raises(SettlementError, match=message):
        price(make_bond(), TWO_YEAR, settlement=settlement)


def test_settlement_before_the_snapshot_valuation_date_is_rejected() -> None:
    bond = make_bond(issue_date="2023-06-15", maturity_date="2025-06-15")
    snapshot = df_snapshot(("2024-06-17", "0.97"), ("2025-06-16", "0.93"))
    with pytest.raises(SettlementError, match="before the valuation date 2024-01-15"):
        price(bond, snapshot, settlement="2024-01-10")


# --------------------------------------------------------------------------- market-data errors


def test_curve_in_another_currency_is_rejected() -> None:
    snapshot = df_snapshot(("2025-01-15", "0.95"), ("2026-01-15", "0.90"), currency="USD")
    with pytest.raises(PricingError, match="currencies are never mixed"):
        price(make_bond(), snapshot)


def test_missing_curve_is_reported() -> None:
    bond = make_bond()
    schedule = generate_schedule(bond, CALENDAR)
    with pytest.raises(MissingMarketDataError, match="missing curve: OTHER"):
        price_bond(bond, schedule, TWO_YEAR, curve_id="OTHER", settlement_date=VALUATION)


def test_payment_beyond_the_curve_is_reported() -> None:
    snapshot = df_snapshot(("2025-01-15", "0.95"))
    with pytest.raises(MissingMarketDataError, match="extrapolation is not allowed"):
        price(make_bond(), snapshot)


@pytest.mark.parametrize(
    ("snapshot", "curve_id", "field"),
    [("SNAP", "CURVE", "snapshot"), (TWO_YEAR, 7, "curve_id")],
)
def test_price_bond_rejects_wrong_argument_types(
    snapshot: object, curve_id: object, field: str
) -> None:
    bond = make_bond()
    schedule = generate_schedule(bond, CALENDAR)
    with pytest.raises(PricingError) as excinfo:
        price_bond(bond, schedule, snapshot, curve_id=curve_id, settlement_date=VALUATION)  # type: ignore[arg-type]
    assert field in {i.field for i in excinfo.value.issues}


# --------------------------------------------------------------------------- rates


def test_negative_rates_price_above_the_undiscounted_cash_flows() -> None:
    result = price(make_bond(), zero_snapshot("-0.005"))
    assert all(v.discount_factor > 1 for v in result.cash_flows)
    assert result.dirty_price > Decimal(110)  # 5 + 5 + 100 undiscounted


def test_zero_rate_curve_price() -> None:
    # Annual zero rate 4%; payment times under ACT/365F from 2024-01-15:
    # 2025-01-15 = 366 days, 2026-01-15 = 731 days. Expected via exact powers of 1.04.
    snapshot = zero_snapshot("0.04", maturity="2026-01-15")
    result = price(make_bond(), snapshot)
    df1 = _CTX.power(Decimal("1.04"), _CTX.divide(Decimal(-366), Decimal(365)))
    df2 = _CTX.power(Decimal("1.04"), _CTX.divide(Decimal(-731), Decimal(365)))
    expected = _CTX.add(_CTX.multiply(Decimal(5), df1), _CTX.multiply(Decimal(105), df2))
    # 2025-01-15 lies between t = 0 and the node, so its DF is log-linearly interpolated:
    # ln DF is linear, which for a single annual node equals the same zero rate.
    assert close(result.dirty_price, expected)


@pytest.mark.parametrize(
    ("lower", "higher"), [("0.01", "0.02"), ("-0.01", "0.0"), ("0.05", "0.09")]
)
def test_higher_rates_give_lower_prices(lower: str, higher: str) -> None:
    assert (
        price(make_bond(), zero_snapshot(higher)).dirty_price
        < price(make_bond(), zero_snapshot(lower)).dirty_price
    )


# --------------------------------------------------------------------------- day counts and accrued


@pytest.mark.parametrize(
    ("day_count", "accrued"),
    [
        ("ACT_360", Fraction(1000 * 5 * 91, 100 * 360)),
        ("ACT_365_FIXED", Fraction(1000 * 5 * 91, 100 * 365)),
        ("THIRTY_360_BOND_BASIS", Fraction(1000 * 5 * 90, 100 * 360)),
        ("THIRTY_E_360", Fraction(1000 * 5 * 90, 100 * 360)),
        ("ACT_ACT_ICMA", Fraction(1000 * 5 * 91, 100 * 366)),  # 91 of 366 days, F = 1
    ],
)
def test_clean_price_subtracts_the_phase_5_accrued_interest(
    day_count: str, accrued: Fraction
) -> None:
    bond = make_bond(day_count=day_count, principal="1000")
    snapshot = df_snapshot(("2024-04-15", "0.99"), ("2025-01-15", "0.95"), ("2026-01-15", "0.90"))
    result = price(bond, snapshot, settlement="2024-04-15")
    assert result.accrued_interest == exact(accrued)
    assert result.clean_price == _CTX.subtract(result.dirty_price, exact(accrued))
    assert result.accrued_interest_per_100 == exact(accrued / 10)


# --------------------------------------------------------------------------- invariants


_PROPERTY_BOND = make_bond(coupon_frequency="SEMI_ANNUAL", maturity_date="2030-01-15")
_PROPERTY_SCHEDULE: CouponSchedule = generate_schedule(_PROPERTY_BOND, CALENDAR)
_PROPERTY_SNAPSHOT = zero_snapshot("0.045")
_BOUNDARIES = {p.accrual_end for p in _PROPERTY_SCHEDULE.periods}


@settings(max_examples=150, deadline=None)
@given(
    st.dates(VALUATION, d("2030-01-14")).filter(lambda day: day not in _BOUNDARIES),
)
def test_property_pricing_invariants(settlement: date) -> None:
    result = price_bond(
        _PROPERTY_BOND,
        _PROPERTY_SCHEDULE,
        _PROPERTY_SNAPSHOT,
        curve_id="CURVE",
        settlement_date=settlement,
    )
    present_values = Decimal(0)
    for valuation in result.cash_flows:
        assert valuation.cash_flow.payment_date > settlement
        assert valuation.discount_factor > 0
        present_values = _CTX.add(present_values, valuation.present_value)
    assert present_values == result.dirty_price
    assert result.clean_price == _CTX.subtract(result.dirty_price, result.accrued_interest)
    assert result.clean_price_per_100 == _CTX.subtract(
        result.dirty_price_per_100, result.accrued_interest_per_100
    )
    assert result.dirty_price_per_100 == _CTX.divide(
        _CTX.multiply(result.dirty_price, Decimal(100)), Decimal(100)
    )
    accrued = accrued_interest(_PROPERTY_BOND, _PROPERTY_SCHEDULE, settlement)
    assert result.accrued_interest == accrued.amount


def test_result_is_deterministic_traceable_and_immutable() -> None:
    first, second = price(make_bond(), TWO_YEAR), price(make_bond(), TWO_YEAR)
    assert first == second
    assert repr(first) == repr(second)
    assert first.snapshot_id == "SNAP-PRICING"
    assert first.snapshot_fingerprint == TWO_YEAR.fingerprint
    assert (first.curve_id, first.valuation_date) == ("CURVE", VALUATION)
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.dirty_price = Decimal(0)  # type: ignore[misc]


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"dirty_price": Decimal("99.26")}, "dirty_price"),
        ({"clean_price": Decimal("99")}, "clean_price"),
        ({"clean_price_per_100": Decimal("99")}, "clean_price_per_100"),
        ({"cash_flows": []}, "cash_flows"),
    ],
)
def test_bond_price_rejects_broken_invariants(overrides: dict[str, object], field: str) -> None:
    result = price(make_bond(), TWO_YEAR)
    with pytest.raises(PricingError) as excinfo:
        dataclasses.replace(result, **overrides)  # type: ignore[arg-type]
    assert field in {i.field for i in excinfo.value.issues}


def test_values_outside_the_decimal_range_raise() -> None:
    bond = make_bond(principal="1E+999999")
    with pytest.raises(NumericPolicyError, match="Overflow"):
        price(bond, TWO_YEAR)


def test_no_cash_flow_on_or_before_settlement_is_valued() -> None:
    result = price(make_bond(), TWO_YEAR, settlement="2024-06-01")
    assert all(v.cash_flow.payment_date > d("2024-06-01") for v in result.cash_flows)
    assert sum(1 for _ in result.cash_flows) == 3
    assert result.valuation_date == VALUATION


@pytest.mark.parametrize(
    ("factor", "value", "field"),
    [
        ("0.9", "94.6", "present_value"),  # 105 x 0.9 = 94.5
        ("0", "0", "discount_factor"),
        ("-0.9", "-94.5", "discount_factor"),
    ],
)
def test_cash_flow_valuation_is_validated(factor: str, value: str, field: str) -> None:
    flow = price(make_bond(), TWO_YEAR).cash_flows[-1].cash_flow
    with pytest.raises(PricingError) as excinfo:
        CashFlowValuation(flow, Decimal(factor), Decimal(value))
    assert field in excinfo.value.fields


def test_cash_flow_valuation_needs_a_cash_flow() -> None:
    with pytest.raises(PricingError) as excinfo:
        CashFlowValuation("flow", Decimal("0.9"), Decimal("1"))  # type: ignore[arg-type]
    assert "cash_flow" in excinfo.value.fields
