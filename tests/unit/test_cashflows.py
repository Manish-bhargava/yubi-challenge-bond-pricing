"""Cash-flow generation, coupon amounts, redemption and aggregation.

Expected amounts are built from hand-counted day numbers (in comments) as exact
fractions, then divided once in a locally built 34-digit ROUND_HALF_EVEN
context. They are not produced by the engine's own helpers.
Weekdays used: 2024-08-31 Sat, 2024-08-30 Fri, 2024-09-02 Mon, 2024-02-29 Thu.
"""

from __future__ import annotations

import dataclasses
from datetime import date
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction

import pytest

from engine.bonds import Bond, parse_bond
from engine.cashflows import (
    BondCashFlows,
    CashFlow,
    CashFlowType,
    aggregate,
    amounts_by_payment_date,
    coupon_amount,
    generate_cash_flows,
    redemption_amount,
)
from engine.common.exceptions import (
    CashFlowError,
    NumericPolicyError,
    ScheduleError,
    TermSheetValidationError,
    UnsupportedInstrumentError,
)
from engine.schedules import (
    BusinessCalendar,
    CouponSchedule,
    PeriodType,
    StubConvention,
    Weekday,
    generate_schedule,
    year_fraction_exact,
)

_CTX = Context(prec=34, rounding=ROUND_HALF_EVEN)
COUPON = CashFlowType.COUPON
REDEMPTION = CashFlowType.REDEMPTION


def exact(value: Fraction) -> Decimal:
    return _CTX.divide(Decimal(value.numerator), Decimal(value.denominator))


def d(text: str) -> date:
    return date.fromisoformat(text)


CALENDAR = BusinessCalendar(
    calendar_id="WEEKENDS_ONLY",
    weekend_days=frozenset({Weekday.SATURDAY, Weekday.SUNDAY}),
    holidays=frozenset(),
    valid_from=date(1900, 1, 1),
    valid_until=date(2200, 12, 31),
)


def make_bond(**overrides: object) -> Bond:
    raw: dict[str, object] = {
        "bond_id": "FRB-TEST",
        "instrument_type": "FIXED_RATE_BULLET",
        "currency": "INR",
        "principal": "1000",
        "issue_date": "2024-01-15",
        "maturity_date": "2029-01-15",
        "coupon_rate": "0.075",
        "coupon_frequency": "SEMI_ANNUAL",
        "day_count": "ACT_ACT_ICMA",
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
        "day_count": "ACT_365_FIXED",
    }
    return make_bond(**{**base, **overrides})


def flows_for(bond: Bond, **schedule_args: object) -> tuple[CouponSchedule, BondCashFlows]:
    schedule = generate_schedule(bond, CALENDAR, **schedule_args)  # type: ignore[arg-type]
    return schedule, generate_cash_flows(bond, schedule)


# --------------------------------------------------------------------------- regular coupons


@pytest.mark.parametrize(
    ("frequency", "maturity", "count", "expected"),
    [
        ("ANNUAL", "2027-01-15", 3, Fraction(75)),  # 1000 x 0.075 / 1
        ("SEMI_ANNUAL", "2027-01-15", 6, Fraction(75, 2)),  # 37.5
        ("QUARTERLY", "2025-01-15", 4, Fraction(75, 4)),  # 18.75
        ("MONTHLY", "2024-07-15", 6, Fraction(75, 12)),  # 6.25
    ],
)
def test_regular_coupon_is_principal_times_rate_over_frequency(
    frequency: str, maturity: str, count: int, expected: Fraction
) -> None:
    _, cash_flows = flows_for(make_bond(coupon_frequency=frequency, maturity_date=maturity))
    coupons = cash_flows.coupons
    assert len(coupons) == count
    assert all(c.period_type is PeriodType.REGULAR for c in coupons)
    assert {c.amount for c in coupons} == {exact(expected)}


@pytest.mark.parametrize(
    ("principal", "rate", "expected"),
    [
        ("1000000", "0.0525", Fraction(26250)),  # 1e6 x 0.0525 / 2
        ("0.01", "0.05", Fraction(1, 4000)),  # 0.00025
        ("100", "0.0001", Fraction(1, 200)),  # very low coupon: 0.005
        ("250", "0.5", Fraction(125, 2)),  # high but valid coupon
    ],
)
def test_regular_coupon_for_different_face_values_and_rates(
    principal: str, rate: str, expected: Fraction
) -> None:
    _, cash_flows = flows_for(
        make_bond(principal=principal, coupon_rate=rate, maturity_date="2025-01-15")
    )
    assert {c.amount for c in cash_flows.coupons} == {exact(expected)}


def test_regular_coupon_is_not_rounded_to_currency_units() -> None:
    # 100 x 0.07 / 12 = 7/12 = 0.58333... carried to 34 significant digits.
    _, cash_flows = flows_for(
        make_bond(
            principal="100",
            coupon_rate="0.07",
            coupon_frequency="MONTHLY",
            maturity_date="2024-03-15",
        )
    )
    amount = cash_flows.coupons[0].amount
    assert amount == exact(Fraction(7, 12))
    assert amount == Decimal("0.5833333333333333333333333333333333")


def test_bond_basis_regular_coupons_do_not_follow_their_day_count() -> None:
    # 2023-08-31 -> 2024-02-29 is 179 days in 30/360 Bond Basis (D1 31->30, D2 29),
    # 2024-02-29 -> 2024-08-31 is 182 (D2 31 stays 31 because D1 = 29).
    bond = make_bond(
        principal="100",
        coupon_rate="0.07",
        issue_date="2023-08-31",
        maturity_date="2024-08-31",
        day_count="THIRTY_360_BOND_BASIS",
    )
    _, cash_flows = flows_for(bond)
    first, second = cash_flows.coupons
    fractions = [
        year_fraction_exact(bond.term_sheet.conventions.day_count, c.accrual_start, c.accrual_end)  # type: ignore[arg-type]
        for c in (first, second)
    ]
    assert fractions == [Fraction(179, 360), Fraction(182, 360)]
    assert first.amount == second.amount == Decimal("3.5")


def test_act_365_regular_coupons_are_equal_although_periods_differ_in_length() -> None:
    # 2024-01-15 -> 2024-07-15 is 182 actual days; 2024-07-15 -> 2025-01-15 is 184.
    _, cash_flows = flows_for(make_bond(day_count="ACT_365_FIXED", maturity_date="2025-01-15"))
    assert {c.amount for c in cash_flows.coupons} == {Decimal("37.5")}


# --------------------------------------------------------------------------- stub coupons


def test_short_initial_stub_icma() -> None:
    # Stub 2024-03-01 -> 2024-07-15 = 136 days; reference 2024-01-15 -> 2024-07-15 = 182.
    bond = make_bond(issue_date="2024-03-01")
    _, cash_flows = flows_for(bond, stub=StubConvention.SHORT_INITIAL)
    stub, regular = cash_flows.coupons[0], cash_flows.coupons[1]
    assert stub.period_type is PeriodType.SHORT_INITIAL
    assert (stub.accrual_start, stub.accrual_end) == (d("2024-03-01"), d("2024-07-15"))
    assert stub.amount == exact(Fraction(75) * Fraction(136, 2 * 182))
    assert regular.amount == Decimal("37.5")


def test_long_initial_stub_icma_sums_its_reference_periods() -> None:
    # 2023-11-01 -> 2024-01-15 = 75 days of reference 2023-07-15 -> 2024-01-15 (184 days),
    # then the whole reference 2024-01-15 -> 2024-07-15 (182 days).
    _, cash_flows = flows_for(make_bond(issue_date="2023-11-01"), stub=StubConvention.LONG_INITIAL)
    stub = cash_flows.coupons[0]
    assert stub.period_type is PeriodType.LONG_INITIAL
    assert (stub.accrual_start, stub.accrual_end) == (d("2023-11-01"), d("2024-07-15"))
    assert stub.amount == exact(Fraction(75) * (Fraction(75, 2 * 184) + Fraction(1, 2)))


def test_short_final_stub_icma() -> None:
    # 2028-07-15 -> 2028-10-01 = 78 days; reference 2028-07-15 -> 2029-01-15 = 184.
    _, cash_flows = flows_for(
        make_bond(maturity_date="2028-10-01"), stub=StubConvention.SHORT_FINAL
    )
    stub = cash_flows.coupons[-1]
    assert stub.period_type is PeriodType.SHORT_FINAL
    assert (stub.accrual_start, stub.accrual_end) == (d("2028-07-15"), d("2028-10-01"))
    assert stub.amount == exact(Fraction(75) * Fraction(78, 2 * 184))


def test_long_final_stub_icma() -> None:
    # Whole reference 2028-01-15 -> 2028-07-15, then 78 of 184 days.
    _, cash_flows = flows_for(make_bond(maturity_date="2028-10-01"), stub=StubConvention.LONG_FINAL)
    stub = cash_flows.coupons[-1]
    assert stub.period_type is PeriodType.LONG_FINAL
    assert (stub.accrual_start, stub.accrual_end) == (d("2028-01-15"), d("2028-10-01"))
    assert stub.amount == exact(Fraction(75) * (Fraction(1, 2) + Fraction(78, 2 * 184)))


@pytest.mark.parametrize(
    ("day_count", "fraction"),
    [
        ("ACT_365_FIXED", Fraction(136, 365)),  # 136 actual days
        ("ACT_360", Fraction(136, 360)),
        ("THIRTY_360_BOND_BASIS", Fraction(134, 360)),  # 30*4 + (15-1) = 134
        ("THIRTY_E_360", Fraction(134, 360)),
    ],
)
def test_stub_coupon_uses_the_bonds_day_count(day_count: str, fraction: Fraction) -> None:
    bond = make_bond(issue_date="2024-03-01", day_count=day_count)
    _, cash_flows = flows_for(bond, stub=StubConvention.SHORT_INITIAL)
    assert cash_flows.coupons[0].amount == exact(Fraction(75) * fraction)
    assert cash_flows.coupons[1].amount == Decimal("37.5")


def test_stub_coupon_is_not_a_fixed_share_of_the_regular_coupon() -> None:
    _, short = flows_for(make_bond(issue_date="2024-03-01"), stub=StubConvention.SHORT_INITIAL)
    _, long = flows_for(make_bond(issue_date="2023-11-01"), stub=StubConvention.LONG_INITIAL)
    regular = Decimal("37.5")
    assert short.coupons[0].amount not in {regular, regular / 2}
    assert long.coupons[0].amount not in {regular, regular * 2}


def test_coupon_amount_rejects_zero_coupon_bonds_and_bad_arguments() -> None:
    schedule = generate_schedule(make_bond(), CALENDAR)
    with pytest.raises(CashFlowError, match="zero-coupon bond; it has no coupons"):
        coupon_amount(zero_bond(), schedule.periods[0])
    with pytest.raises(CashFlowError) as excinfo:
        coupon_amount("bond", "period")  # type: ignore[arg-type]
    assert {i.field for i in excinfo.value.issues} == {"bond", "period"}


# --------------------------------------------------------------------------- redemption


@pytest.mark.parametrize(
    ("percent", "expected"), [("100", "1000"), ("102.5", "1025"), ("99.75", "997.5")]
)
def test_redemption_is_principal_times_percent_over_100(percent: str, expected: str) -> None:
    bond = make_bond(redemption_percent=percent, maturity_date="2025-01-15")
    _, cash_flows = flows_for(bond)
    assert cash_flows.redemption.amount == Decimal(expected)
    assert redemption_amount(bond) == Decimal(expected)


@pytest.mark.parametrize(
    ("convention", "payment"),
    [
        ("FOLLOWING", "2024-09-02"),
        ("MODIFIED_FOLLOWING", "2024-08-30"),
        ("UNADJUSTED", "2024-08-31"),
    ],
)
def test_redemption_is_paid_on_the_adjusted_date_but_keeps_contractual_maturity(
    convention: str, payment: str
) -> None:
    bond = make_bond(
        issue_date="2023-08-31", maturity_date="2024-08-31", business_day_convention=convention
    )
    _, cash_flows = flows_for(bond)
    redemption = cash_flows.redemption
    assert redemption.contractual_date == d("2024-08-31")
    assert redemption.payment_date == d(payment)
    assert cash_flows.maturity_date == d("2024-08-31")
    assert cash_flows.redemption_payment_date == d(payment)
    # The final coupon and the redemption share the payment date as separate records.
    last_coupon = cash_flows.coupons[-1]
    assert last_coupon.payment_date == redemption.payment_date
    assert last_coupon.accrual_end == d("2024-08-31")


def test_redemption_after_contractual_maturity_is_allowed() -> None:
    bond = make_bond(
        issue_date="2023-08-31", maturity_date="2024-08-31", business_day_convention="FOLLOWING"
    )
    _, cash_flows = flows_for(bond)
    assert cash_flows.redemption.payment_date > cash_flows.redemption.contractual_date


def test_zero_coupon_bond_has_only_the_redemption() -> None:
    bond = zero_bond(redemption_percent="100", maturity_date="2026-03-15")
    _, cash_flows = flows_for(bond)
    assert len(cash_flows.cash_flows) == 1
    only = cash_flows.cash_flows[0]
    assert only.cash_flow_type is REDEMPTION
    assert only.amount == Decimal("1000")
    assert (only.coupon_rate, only.day_count, only.accrual_start) == (None, None, None)
    assert cash_flows.coupons == ()
    assert cash_flows.totals().coupons == 0


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"redemption_percent": "0"}, TermSheetValidationError),
        ({"redemption_percent": "-5"}, TermSheetValidationError),
        ({"instrument_type": "FLOATING_RATE"}, UnsupportedInstrumentError),
        ({"instrument_type": "AMORTIZING"}, UnsupportedInstrumentError),
    ],
)
def test_invalid_redemption_and_unsupported_instruments_never_reach_cash_flows(
    overrides: dict[str, object], error: type[Exception]
) -> None:
    with pytest.raises(error):
        make_bond(**overrides)


def test_amount_outside_the_decimal_range_raises_instead_of_overflowing() -> None:
    bond = make_bond(principal="1E+999999", redemption_percent="102.5", maturity_date="2025-01-15")
    # The shared decimal context traps the overflow; nothing is clamped or rounded away.
    with pytest.raises(NumericPolicyError, match="Overflow"):
        flows_for(bond)


# --------------------------------------------------------------------------- generation


def test_cash_flows_carry_contractual_and_adjusted_dates_and_terms() -> None:
    bond = make_bond(
        issue_date="2023-08-31",
        maturity_date="2024-08-31",
        business_day_convention="FOLLOWING",
        currency="USD",
    )
    schedule, cash_flows = flows_for(bond)
    coupons = cash_flows.coupons
    assert [c.sequence for c in cash_flows.cash_flows] == [1, 2, 3]
    assert [c.cash_flow_type for c in cash_flows.cash_flows] == [COUPON, COUPON, REDEMPTION]
    for flow, period in zip(coupons, schedule.periods, strict=True):
        assert (flow.accrual_start, flow.accrual_end) == (period.accrual_start, period.accrual_end)
        assert flow.contractual_date == period.accrual_end
        assert flow.payment_date == period.payment_date
        assert flow.period_number == period.number
        assert flow.coupon_rate == Decimal("0.075")
        assert flow.day_count is bond.term_sheet.conventions.day_count
    assert coupons[-1].accrual_end == d("2024-08-31")  # contractual, not the Monday
    assert coupons[-1].payment_date == d("2024-09-02")
    assert {f.currency for f in cash_flows.cash_flows} == {"USD"}
    assert {f.bond_id for f in cash_flows.cash_flows} == {"FRB-TEST"}


def test_generation_is_deterministic_and_output_is_immutable() -> None:
    bond = make_bond(issue_date="2024-03-01")
    schedule = generate_schedule(bond, CALENDAR, stub=StubConvention.SHORT_INITIAL)
    first, second = generate_cash_flows(bond, schedule), generate_cash_flows(bond, schedule)
    assert first == second
    assert repr(first) == repr(second)
    assert isinstance(first.cash_flows, tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.cash_flows[0].amount = Decimal(0)  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.currency = "USD"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("field", "other"),
    [
        ("bond_id", {"bond_id": "OTHER"}),
        ("maturity_date", {"maturity_date": "2030-01-15"}),
        ("issue_date", {"issue_date": "2024-01-16", "maturity_date": "2029-01-16"}),
        ("frequency", {"coupon_frequency": "ANNUAL"}),
        ("business_day_convention", {"business_day_convention": "FOLLOWING"}),
    ],
)
def test_schedule_generated_for_other_terms_is_rejected(
    field: str, other: dict[str, object]
) -> None:
    schedule = generate_schedule(make_bond(**other), CALENDAR)
    with pytest.raises(CashFlowError) as excinfo:
        generate_cash_flows(make_bond(), schedule)
    assert f"schedule.{field}" in {i.field for i in excinfo.value.issues}


def test_schedule_with_another_calendar_id_is_rejected() -> None:
    other = dataclasses.replace(CALENDAR, calendar_id="OTHER_CAL")
    schedule = generate_schedule(make_bond(calendar="OTHER_CAL"), other)
    with pytest.raises(CashFlowError, match=r"schedule\.calendar_id"):
        generate_cash_flows(make_bond(), schedule)


def test_generate_cash_flows_rejects_wrong_argument_types() -> None:
    with pytest.raises(CashFlowError) as excinfo:
        generate_cash_flows("bond", "schedule")  # type: ignore[arg-type]
    assert {i.field for i in excinfo.value.issues} == {"bond", "schedule"}


def test_payment_collisions_are_rejected_before_cash_flows_exist() -> None:
    # Phase 4 policy: a one-day weekend final stub would put two payments on one Monday.
    bond = make_bond(
        issue_date="2001-02-05",
        maturity_date="2005-02-06",
        coupon_frequency="ANNUAL",
        business_day_convention="FOLLOWING",
    )
    with pytest.raises(ScheduleError, match="coincide or cross"):
        generate_schedule(bond, CALENDAR, stub=StubConvention.SHORT_FINAL)


def test_long_monthly_schedule_and_repeated_generation() -> None:
    bond = make_bond(coupon_frequency="MONTHLY", maturity_date="2074-01-15")
    schedule = generate_schedule(bond, CALENDAR)
    results = [generate_cash_flows(bond, schedule) for _ in range(5)]
    assert all(r == results[0] for r in results)
    cash_flows = results[0]
    assert len(cash_flows.coupons) == 600
    totals = cash_flows.totals()
    assert totals.coupons == exact(Fraction(75, 12)) * 600
    assert totals.total == totals.coupons + Decimal(1000)
    payment_dates = [c.payment_date for c in cash_flows.coupons]
    assert payment_dates == sorted(set(payment_dates))


# --------------------------------------------------------------------------- model validation


def _coupon(**overrides: object) -> CashFlow:
    kwargs: dict[str, object] = {
        "sequence": 1,
        "bond_id": "B1",
        "cash_flow_type": COUPON,
        "currency": "INR",
        "amount": Decimal("37.5"),
        "contractual_date": d("2024-07-15"),
        "payment_date": d("2024-07-15"),
        "accrual_start": d("2024-01-15"),
        "accrual_end": d("2024-07-15"),
        "period_number": 1,
        "period_type": PeriodType.REGULAR,
        "coupon_rate": Decimal("0.075"),
        "day_count": make_bond().term_sheet.conventions.day_count,
    }
    kwargs.update(overrides)
    return CashFlow(**kwargs)  # type: ignore[arg-type]


def _redemption(**overrides: object) -> CashFlow:
    kwargs: dict[str, object] = {
        "sequence": 2,
        "bond_id": "B1",
        "cash_flow_type": REDEMPTION,
        "currency": "INR",
        "amount": Decimal("1000"),
        "contractual_date": d("2024-07-15"),
        "payment_date": d("2024-07-15"),
    }
    kwargs.update(overrides)
    return CashFlow(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"amount": Decimal(0)}, "amount"),
        ({"amount": Decimal("-1")}, "amount"),
        ({"amount": 37.5}, "amount"),
        ({"sequence": 0}, "sequence"),
        ({"sequence": True}, "sequence"),
        ({"currency": "inr"}, "currency"),
        ({"bond_id": ""}, "bond_id"),
        ({"payment_date": "2024-07-15"}, "payment_date"),
        ({"accrual_end": d("2024-01-15")}, "accrual_end"),
        ({"contractual_date": d("2024-07-16")}, "contractual_date"),
        ({"accrual_start": None}, "accrual_start"),
        ({"period_number": None}, "period_number"),
        ({"period_type": "REGULAR"}, "period_type"),
        ({"coupon_rate": None}, "coupon_rate"),
        ({"day_count": "ACT_360"}, "day_count"),
        ({"cash_flow_type": "COUPON"}, "cash_flow_type"),
    ],
)
def test_invalid_coupon_records_are_rejected(overrides: dict[str, object], field: str) -> None:
    with pytest.raises(CashFlowError) as excinfo:
        _coupon(**overrides)
    assert field in {i.field for i in excinfo.value.issues}


def test_redemption_record_may_not_carry_coupon_fields() -> None:
    with pytest.raises(CashFlowError) as excinfo:
        _redemption(period_number=1, coupon_rate=Decimal("0.075"))
    assert {i.field for i in excinfo.value.issues} == {"period_number", "coupon_rate"}


def _collection(*flows: CashFlow, **overrides: object) -> BondCashFlows:
    kwargs: dict[str, object] = {
        "bond_id": "B1",
        "currency": "INR",
        "maturity_date": d("2024-07-15"),
        "redemption_payment_date": d("2024-07-15"),
        "cash_flows": flows,
    }
    kwargs.update(overrides)
    return BondCashFlows(**kwargs)  # type: ignore[arg-type]


def test_valid_collection_and_its_views() -> None:
    collection = _collection(_coupon(), _redemption())
    assert collection.coupons == (_coupon(),)
    assert collection.redemption == _redemption()
    assert collection.amounts_by_payment_date() == ((d("2024-07-15"), Decimal("1037.5")),)


@pytest.mark.parametrize(
    ("flows", "overrides", "field"),
    [
        ((), {}, "cash_flows"),
        ([_coupon(), _redemption()], {}, "cash_flows"),
        ((_coupon(), _redemption(bond_id="B2")), {}, "cash_flows[1].bond_id"),
        ((_coupon(), _redemption(currency="USD")), {}, "cash_flows[1].currency"),
        ((_coupon(), _redemption(sequence=3)), {}, "cash_flows[1].sequence"),
        ((_coupon(),), {}, "cash_flows"),
        ((_redemption(sequence=1), _coupon(sequence=2)), {}, "cash_flows"),
        (
            (_redemption(sequence=1), _redemption()),
            {},
            "cash_flows",
        ),
        (
            (_coupon(), _redemption()),
            {"redemption_payment_date": d("2024-07-16")},
            "cash_flows[-1].payment_date",
        ),
        (
            (_coupon(), _redemption()),
            {"maturity_date": d("2024-07-16")},
            "cash_flows[-1].contractual_date",
        ),
        ((_coupon(), _redemption()), {"currency": "IN"}, "currency"),
    ],
)
def test_invalid_collections_are_rejected(
    flows: object, overrides: dict[str, object], field: str
) -> None:
    with pytest.raises(CashFlowError) as excinfo:
        _collection(*flows, **overrides) if isinstance(flows, tuple) else _collection(
            cash_flows=flows, **overrides
        )
    assert field in {i.field for i in excinfo.value.issues}


def test_collection_rejects_colliding_or_non_contiguous_coupons() -> None:
    first = _coupon(
        accrual_start=d("2024-01-15"),
        accrual_end=d("2024-04-15"),
        contractual_date=d("2024-04-15"),
        payment_date=d("2024-07-15"),
    )
    second = _coupon(sequence=2, period_number=2)
    with pytest.raises(CashFlowError, match="strictly increase"):
        _collection(first, second, _redemption(sequence=3))
    gap = _coupon(
        sequence=2,
        period_number=2,
        accrual_start=d("2024-05-15"),
        accrual_end=d("2024-07-15"),
    )
    early = dataclasses.replace(first, payment_date=d("2024-04-15"))
    with pytest.raises(CashFlowError, match="previous coupon's accrual_end"):
        _collection(early, gap, _redemption(sequence=3))


# --------------------------------------------------------------------------- aggregation


def test_totals_for_one_bond() -> None:
    _, cash_flows = flows_for(make_bond(maturity_date="2025-01-15"))
    totals = cash_flows.totals()
    assert totals.currency == "INR"
    assert totals.count == 3
    assert totals.coupons == Decimal("75")
    assert totals.redemption == Decimal("1000")
    assert totals.total == Decimal("1075")


def test_amounts_by_payment_date_sum_same_day_payments_without_merging_records() -> None:
    _, cash_flows = flows_for(make_bond(maturity_date="2025-01-15"))
    assert cash_flows.amounts_by_payment_date() == (
        (d("2024-07-15"), Decimal("37.5")),
        (d("2025-01-15"), Decimal("1037.5")),
    )
    assert len(cash_flows.cash_flows) == 3


def test_same_currency_bonds_can_be_aggregated_together() -> None:
    _, a = flows_for(make_bond(maturity_date="2025-01-15"))
    _, b = flows_for(make_bond(bond_id="FRB-OTHER", maturity_date="2025-01-15"))
    totals = aggregate(a.cash_flows + b.cash_flows)
    assert totals.count == 6
    assert totals.total == Decimal("2150")


def test_different_currencies_are_never_aggregated() -> None:
    _, inr = flows_for(make_bond(maturity_date="2025-01-15"))
    _, usd = flows_for(make_bond(bond_id="FRB-USD", currency="USD", maturity_date="2025-01-15"))
    mixed = inr.cash_flows + usd.cash_flows
    with pytest.raises(CashFlowError, match="cannot aggregate different currencies INR, USD"):
        aggregate(mixed)
    with pytest.raises(CashFlowError, match="different currencies"):
        amounts_by_payment_date(mixed)
    # Each bond on its own is still fine.
    assert usd.totals().currency == "USD"


def test_empty_collection_aggregates_to_zero_without_a_currency() -> None:
    totals = aggregate([])
    assert (totals.currency, totals.count, totals.total) == (None, 0, Decimal(0))
    assert amounts_by_payment_date(()) == ()


def test_aggregation_is_deterministic_regardless_of_input_order() -> None:
    _, cash_flows = flows_for(make_bond(maturity_date="2026-01-15"))
    forward = cash_flows.cash_flows
    assert aggregate(forward) == aggregate(tuple(reversed(forward)))
    assert amounts_by_payment_date(forward) == amounts_by_payment_date(reversed(forward))


@pytest.mark.parametrize("bad", ["flows", 5, [object()]])
def test_aggregation_rejects_non_cash_flow_input(bad: object) -> None:
    with pytest.raises(CashFlowError):
        aggregate(bad)  # type: ignore[arg-type]


# ------------------------------------------------------------------ completeness of payments


@pytest.mark.parametrize(
    ("overrides", "stub"),
    [
        ({}, None),
        ({"issue_date": "2024-03-01"}, StubConvention.SHORT_INITIAL),
        ({"issue_date": "2023-11-01"}, StubConvention.LONG_INITIAL),
        ({"maturity_date": "2028-10-01"}, StubConvention.SHORT_FINAL),
        ({"maturity_date": "2028-10-01"}, StubConvention.LONG_FINAL),
        (
            {
                "issue_date": "2023-08-31",
                "maturity_date": "2024-08-31",
                "business_day_convention": "FOLLOWING",
            },
            None,
        ),
        (
            {
                "issue_date": "2023-08-31",
                "maturity_date": "2024-08-31",
                "business_day_convention": "MODIFIED_FOLLOWING",
            },
            None,
        ),
        ({"coupon_frequency": "MONTHLY", "business_day_convention": "MODIFIED_PRECEDING"}, None),
    ],
)
def test_every_period_pays_once_and_redemption_comes_last(
    overrides: dict[str, object], stub: StubConvention | None
) -> None:
    bond = make_bond(**overrides)
    schedule, cash_flows = flows_for(bond, stub=stub)
    coupons = cash_flows.coupons
    # One coupon per schedule period, none missing, none duplicated.
    assert [c.period_number for c in coupons] == [p.number for p in schedule.periods]
    assert [c.amount for c in coupons] == [coupon_amount(bond, p) for p in schedule.periods]
    # Exactly one redemption, after every coupon, sharing the final coupon's payment date.
    types = [f.cash_flow_type for f in cash_flows.cash_flows]
    assert types.count(REDEMPTION) == 1
    assert types[-1] is REDEMPTION
    assert types[-2] is COUPON
    assert cash_flows.cash_flows[-2].payment_date == cash_flows.redemption.payment_date
    assert len(cash_flows.cash_flows) == len(schedule.periods) + 1
    # Totals reconcile with the individual records.
    totals = cash_flows.totals()
    # Summed in the local 34-digit context (the default context has only 28 digits).
    expected = Decimal(0)
    for c in coupons:
        expected = _CTX.add(expected, c.amount)
    assert totals.coupons == expected
    assert totals.redemption == redemption_amount(bond)


def test_amount_representation_does_not_change_value_equality_or_hashing() -> None:
    # 3.50 (coupon) and 100 (redemption) differ only in exponent, not in value.
    assert Decimal("3.50") == Decimal("3.5")
    assert hash(Decimal("3.50")) == hash(Decimal("3.5"))
    _, cash_flows = flows_for(make_bond(maturity_date="2025-01-15"))
    from engine.market_data.models import canonical_decimal

    texts = [canonical_decimal(f.amount) for f in cash_flows.cash_flows]
    assert texts == ["37.5", "37.5", "1000"]
