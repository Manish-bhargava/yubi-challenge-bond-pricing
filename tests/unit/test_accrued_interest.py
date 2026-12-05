"""Accrued interest and the settlement policy boundary.

Expected values come from hand-counted day numbers (in comments) as exact
fractions, divided once in a locally built 34-digit ROUND_HALF_EVEN context.
Weekdays used: 2024-06-14 Fri, 2024-06-15 Sat, 2024-06-16 Sun, 2024-06-17 Mon.
"""

from __future__ import annotations

import dataclasses
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from engine.bonds import Bond, parse_bond
from engine.cashflows import accrued_interest, generate_cash_flows
from engine.common.exceptions import ScheduleError, SettlementError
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


def setup(**overrides: object) -> tuple[Bond, CouponSchedule]:
    stub = overrides.pop("stub", None)
    bond = make_bond(**overrides)
    return bond, generate_schedule(bond, CALENDAR, stub=stub)  # type: ignore[arg-type]


def accrued(settlement: str, **overrides: object) -> Decimal:
    bond, schedule = setup(**overrides)
    return accrued_interest(bond, schedule, d(settlement)).amount


# --------------------------------------------------------------------------- regular periods


def test_settlement_on_the_issue_date_accrues_nothing() -> None:
    bond, schedule = setup()
    result = accrued_interest(bond, schedule, d("2024-01-15"))
    assert result.amount == 0
    assert result.period_number == 1
    assert result.accrual_start == d("2024-01-15")


def test_icma_regular_period() -> None:
    # 2024-01-15 -> 2024-04-15 = 91 days of a 182-day reference period:
    # 1000 x 0.075 x 91 / (2 x 182) = 18.75 exactly.
    bond, schedule = setup()
    result = accrued_interest(bond, schedule, d("2024-04-15"))
    assert result.amount == Decimal("18.75")
    assert result.year_fraction == exact(Fraction(91, 364))
    assert result.period_type is PeriodType.REGULAR
    assert (result.accrual_start, result.accrual_end) == (d("2024-01-15"), d("2024-07-15"))
    assert result.day_count is bond.term_sheet.conventions.day_count
    assert (result.bond_id, result.currency) == ("FRB-TEST", "INR")


def test_icma_settlement_the_day_before_the_coupon_date() -> None:
    # 181 of 182 days.
    assert accrued("2024-07-14") == exact(Fraction(75) * Fraction(181, 364))


@pytest.mark.parametrize(
    ("day_count", "fraction"),
    [
        ("ACT_360", Fraction(91, 360)),
        ("ACT_365_FIXED", Fraction(91, 365)),
        ("THIRTY_360_BOND_BASIS", Fraction(90, 360)),  # 30 x 3 + (15 - 15)
        ("THIRTY_E_360", Fraction(90, 360)),
    ],
)
def test_accrued_uses_the_bonds_day_count(day_count: str, fraction: Fraction) -> None:
    assert accrued("2024-04-15", day_count=day_count) == exact(Fraction(75) * fraction)


BOND_BASIS_TERMS: dict[str, object] = {
    "principal": "100",
    "coupon_rate": "0.07",
    "issue_date": "2023-08-31",
    "maturity_date": "2024-08-31",
}


def test_bond_basis_accrued_is_rate_times_day_count_not_a_share_of_the_coupon() -> None:
    # Approved method: 100 x 0.07 x 178/360 (D1 31 -> 30; 2024-02-28 gives 360 - 180 - 2).
    amount = accrued("2024-02-28", day_count="THIRTY_360_BOND_BASIS", **BOND_BASIS_TERMS)
    assert amount == exact(Fraction(7) * Fraction(178, 360))
    assert amount != exact(Fraction(7, 2) * Fraction(178, 179))  # the rejected method


def test_bond_basis_and_30e_differ_on_a_31st() -> None:
    # Period starts 2024-02-29. To 2024-05-31: Bond Basis keeps D2 = 31 (D1 = 29) -> 92 days;
    # 30E/360 sets D2 = 30 -> 91 days.
    basis = accrued("2024-05-31", day_count="THIRTY_360_BOND_BASIS", **BOND_BASIS_TERMS)
    euro = accrued("2024-05-31", day_count="THIRTY_E_360", **BOND_BASIS_TERMS)
    assert basis == exact(Fraction(7) * Fraction(92, 360))
    assert euro == exact(Fraction(7) * Fraction(91, 360))


# --------------------------------------------------------------------------- stubs


def test_short_initial_stub() -> None:
    # 2024-03-01 -> 2024-05-01 = 61 days; reference 2024-01-15 -> 2024-07-15 = 182.
    amount = accrued("2024-05-01", issue_date="2024-03-01", stub=StubConvention.SHORT_INITIAL)
    assert amount == exact(Fraction(75) * Fraction(61, 364))


def test_long_initial_stub_in_its_first_reference_period() -> None:
    # 2023-11-01 -> 2023-12-01 = 30 days of reference 2023-07-15 -> 2024-01-15 (184).
    amount = accrued("2023-12-01", issue_date="2023-11-01", stub=StubConvention.LONG_INITIAL)
    assert amount == exact(Fraction(75) * Fraction(30, 368))


def test_long_initial_stub_across_both_reference_periods() -> None:
    # 75 days (to 2024-01-15) of 184, then 60 days (to 2024-03-15) of 182.
    amount = accrued("2024-03-15", issue_date="2023-11-01", stub=StubConvention.LONG_INITIAL)
    assert amount == exact(Fraction(75) * (Fraction(75, 368) + Fraction(60, 364)))


def test_long_final_stub() -> None:
    # Whole reference 2028-01-15 -> 2028-07-15, then 31 of 184 days to 2028-08-15.
    amount = accrued("2028-08-15", maturity_date="2028-10-01", stub=StubConvention.LONG_FINAL)
    assert amount == exact(Fraction(75) * (Fraction(1, 2) + Fraction(31, 368)))


def test_stub_accrual_and_stub_coupon_use_the_same_day_count() -> None:
    # Accrued one day before the stub ends is the stub coupon less one day of accrual.
    bond, schedule = setup(maturity_date="2028-10-01", stub=StubConvention.SHORT_FINAL)
    stub = generate_cash_flows(bond, schedule).coupons[-1]
    before_end = accrued_interest(bond, schedule, d("2028-09-30")).amount
    # 77 of the stub's 78 days (reference 184): the remaining day is 75 x 1/368.
    assert before_end == exact(Fraction(75) * Fraction(77, 368))
    assert stub.amount == exact(Fraction(75) * Fraction(78, 368))


# -------------------------------------------------------------------- adjusted vs contractual


ADJUSTED_TERMS: dict[str, object] = {
    "issue_date": "2023-06-15",
    "maturity_date": "2025-06-15",
    "business_day_convention": "FOLLOWING",
}


def test_accrual_uses_contractual_boundaries_not_adjusted_payment_dates() -> None:
    bond, schedule = setup(**ADJUSTED_TERMS)
    period = schedule.periods[1]
    assert (period.accrual_end, period.payment_date) == (d("2024-06-15"), d("2024-06-17"))
    # Before: 2023-12-15 -> 2024-06-14 = 182 of 183 days.
    before = accrued_interest(bond, schedule, d("2024-06-14"))
    assert before.amount == exact(Fraction(75) * Fraction(182, 366))
    # After: the new period starts on the contractual 2024-06-15, not the Monday:
    # 2024-06-15 -> 2024-06-18 = 3 of 183 days (from the Monday it would be 1).
    after = accrued_interest(bond, schedule, d("2024-06-18"))
    assert after.accrual_start == d("2024-06-15")
    assert after.amount == exact(Fraction(75) * Fraction(3, 366))


# --------------------------------------------------------------------------- policy boundary


@pytest.mark.parametrize("settlement", ["2024-06-15", "2024-06-16", "2024-06-17"])
def test_settlement_between_contractual_and_adjusted_payment_date_is_undecided(
    settlement: str,
) -> None:
    bond, schedule = setup(**ADJUSTED_TERMS)
    with pytest.raises(SettlementError, match="coupon-entitlement") as excinfo:
        accrued_interest(bond, schedule, d(settlement))
    assert {i.field for i in excinfo.value.issues} == {"settlement_date"}
    assert "2024-06-15" in str(excinfo.value)
    assert "2024-06-17" in str(excinfo.value)


def test_settlement_on_an_unadjusted_coupon_date_is_undecided() -> None:
    bond, schedule = setup()
    with pytest.raises(SettlementError, match="coupon-entitlement"):
        accrued_interest(bond, schedule, d("2024-07-15"))


def test_preceding_adjustment_opens_the_gap_before_the_coupon_date() -> None:
    bond, schedule = setup(**{**ADJUSTED_TERMS, "business_day_convention": "PRECEDING"})
    assert schedule.periods[1].payment_date == d("2024-06-14")
    for settlement in ("2024-06-14", "2024-06-15"):
        with pytest.raises(SettlementError, match="coupon-entitlement"):
            accrued_interest(bond, schedule, d(settlement))
    # 2023-12-15 -> 2024-06-13 = 181 of 183 days.
    assert accrued_interest(bond, schedule, d("2024-06-13")).amount == exact(
        Fraction(75) * Fraction(181, 366)
    )


# --------------------------------------------------------------------------- settlement validation


@pytest.mark.parametrize(
    ("settlement", "message"),
    [
        ("2024-01-14", "before the issue date"),
        ("2029-01-15", "on or after the contractual maturity"),
        ("2030-06-01", "on or after the contractual maturity"),
    ],
)
def test_settlement_outside_the_bonds_life_is_rejected(settlement: str, message: str) -> None:
    bond, schedule = setup()
    with pytest.raises(SettlementError, match=message):
        accrued_interest(bond, schedule, d(settlement))


def test_settlement_before_the_valuation_date_is_rejected() -> None:
    bond, schedule = setup()
    with pytest.raises(SettlementError, match="before the valuation date 2024-05-01"):
        accrued_interest(bond, schedule, d("2024-04-15"), valuation_date=d("2024-05-01"))
    same_day = accrued_interest(bond, schedule, d("2024-04-15"), valuation_date=d("2024-04-15"))
    assert same_day.amount == Decimal("18.75")


@pytest.mark.parametrize(
    ("settlement", "valuation", "fields"),
    [
        ("2024-04-15", None, {"settlement_date"}),
        (datetime(2024, 4, 15, 12, 0), None, {"settlement_date"}),
        (d("2024-04-15"), "2024-04-01", {"valuation_date"}),
    ],
)
def test_settlement_and_valuation_must_be_plain_dates(
    settlement: object, valuation: object, fields: set[str]
) -> None:
    bond, schedule = setup()
    with pytest.raises(SettlementError) as excinfo:
        accrued_interest(bond, schedule, settlement, valuation_date=valuation)  # type: ignore[arg-type]
    assert {i.field for i in excinfo.value.issues} == fields


def test_schedule_for_another_bond_is_rejected() -> None:
    bond, _ = setup()
    _, other = setup(maturity_date="2030-01-15")
    with pytest.raises(SettlementError, match=r"schedule\.maturity_date"):
        accrued_interest(bond, other, d("2024-04-15"))


def test_zero_coupon_bond_accrues_nothing() -> None:
    bond = make_bond(
        instrument_type="ZERO_COUPON",
        coupon_rate=None,
        coupon_frequency=None,
        day_count="ACT_365_FIXED",
    )
    schedule = generate_schedule(bond, CALENDAR)
    result = accrued_interest(bond, schedule, d("2025-06-01"))
    assert (result.amount, result.year_fraction) == (Decimal(0), Decimal(0))
    assert (result.period_number, result.accrual_start, result.day_count) == (None, None, None)
    with pytest.raises(SettlementError, match="contractual maturity"):
        accrued_interest(bond, schedule, d("2029-01-15"))


def test_schedule_periods_without_valid_reference_periods_cannot_exist() -> None:
    # ICMA accrual relies on each period's reference periods; the schedule model
    # refuses periods whose reference periods are missing or do not cover them.
    _, schedule = setup()
    period = schedule.periods[0]
    with pytest.raises(ScheduleError, match="reference_periods"):
        dataclasses.replace(period, reference_periods=())


# ------------------------------------------------------------------ precision and determinism


def test_result_is_deterministic_immutable_and_unrounded() -> None:
    bond, schedule = setup(day_count="ACT_365_FIXED")
    first = accrued_interest(bond, schedule, d("2024-02-01"))
    assert first == accrued_interest(bond, schedule, d("2024-02-01"))
    # 17 days: 1000 x 0.075 x 17/365 = 3.4931506849315068493150684931506849...
    assert first.amount == exact(Fraction(75 * 17, 365))
    assert len(first.amount.as_tuple().digits) == 34
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.amount = Decimal(0)  # type: ignore[misc]


# --------------------------------------------------------------------------- properties

_ICMA_BOND, _ICMA_SCHEDULE = setup()
_BASIS_BOND, _BASIS_SCHEDULE = setup(day_count="THIRTY_360_BOND_BASIS")


def _settlement_days(schedule: CouponSchedule) -> st.SearchStrategy[date]:
    boundaries = {p.accrual_end for p in schedule.periods}
    return st.dates(schedule.issue_date, schedule.maturity_date - timedelta(days=1)).filter(
        lambda day: day not in boundaries
    )


@settings(max_examples=300, deadline=None)
@given(_settlement_days(_ICMA_SCHEDULE))
def test_property_icma_regular_accrual_is_the_coupon_times_elapsed_share(day: date) -> None:
    result = accrued_interest(_ICMA_BOND, _ICMA_SCHEDULE, day)
    assert result.accrual_start is not None
    assert result.accrual_end is not None
    elapsed = (day - result.accrual_start).days
    length = (result.accrual_end - result.accrual_start).days
    assert result.amount == exact(Fraction(75, 2) * Fraction(elapsed, length))
    assert 0 <= result.amount < Decimal("37.5")


@settings(max_examples=300, deadline=None)
@given(_settlement_days(_BASIS_SCHEDULE))
def test_property_bond_basis_accrual_is_rate_times_day_count(day: date) -> None:
    result = accrued_interest(_BASIS_BOND, _BASIS_SCHEDULE, day)
    assert result.accrual_start is not None
    fraction = year_fraction_exact(
        _BASIS_BOND.term_sheet.conventions.day_count, result.accrual_start, day
    )
    assert result.amount == exact(Fraction(75) * fraction)
    nxt = day + timedelta(days=1)
    if nxt < result.accrual_end:  # type: ignore[operator]
        assert accrued_interest(_BASIS_BOND, _BASIS_SCHEDULE, nxt).amount >= result.amount


# ------------------------------------------------------------------ entitlement boundary, exact


# Coupon dates on weekends (hand-checked): 2024-06-15 Sat (Fri 06-14, Mon 06-17),
# 2024-08-31 Sat (Fri 08-30; Monday 09-02 is next month), 2024-06-01 Sat (Fri 05-31 is the
# previous month; Mon 06-03).
@pytest.mark.parametrize(
    ("terms", "convention", "coupon", "payment"),
    [
        (ADJUSTED_TERMS, "UNADJUSTED", "2024-06-15", "2024-06-15"),
        (ADJUSTED_TERMS, "FOLLOWING", "2024-06-15", "2024-06-17"),
        (ADJUSTED_TERMS, "MODIFIED_FOLLOWING", "2024-06-15", "2024-06-17"),
        (ADJUSTED_TERMS, "PRECEDING", "2024-06-15", "2024-06-14"),
        (ADJUSTED_TERMS, "MODIFIED_PRECEDING", "2024-06-15", "2024-06-14"),
        # Modified Following rolls back across nothing: the payment is before the coupon date.
        (
            {"issue_date": "2023-08-31", "maturity_date": "2025-08-31"},
            "MODIFIED_FOLLOWING",
            "2024-08-31",
            "2024-08-30",
        ),
        # Modified Preceding rolls forward: the payment is after the coupon date.
        (
            {"issue_date": "2023-12-01", "maturity_date": "2025-06-01"},
            "MODIFIED_PRECEDING",
            "2024-06-01",
            "2024-06-03",
        ),
    ],
)
def test_entitlement_boundary_is_exactly_the_closed_interval(
    terms: dict[str, object], convention: str, coupon: str, payment: str
) -> None:
    bond, schedule = setup(**{**terms, "business_day_convention": convention})
    period = next(p for p in schedule.periods if p.accrual_end == d(coupon))
    assert period.payment_date == d(payment)
    low, high = sorted((d(coupon), d(payment)))
    day = low
    while day <= high:  # every day of the closed interval, both ends included
        with pytest.raises(SettlementError, match="coupon-entitlement"):
            accrued_interest(bond, schedule, day)
        day += timedelta(days=1)
    before = accrued_interest(bond, schedule, low - timedelta(days=1))
    after = accrued_interest(bond, schedule, high + timedelta(days=1))
    # Outside the interval the contractual period is used, whatever the payment date.
    assert before.accrual_end == d(coupon)
    assert after.accrual_start == d(coupon)


def test_settlement_after_maturity_but_before_a_later_redemption_payment_is_rejected() -> None:
    # Maturity 2024-08-31 (Sat) paid Monday 2024-09-02 under FOLLOWING.
    bond, schedule = setup(
        issue_date="2023-08-31", maturity_date="2024-08-31", business_day_convention="FOLLOWING"
    )
    assert schedule.redemption_payment_date == d("2024-09-02")
    for day in ("2024-08-31", "2024-09-01", "2024-09-02"):
        with pytest.raises(SettlementError, match="on or after the contractual maturity"):
            accrued_interest(bond, schedule, d(day))


def test_settlement_after_an_earlier_redemption_payment_but_before_maturity_is_rejected() -> None:
    # Maturity 2024-08-31 (Sat) paid Friday 2024-08-30 under MODIFIED_FOLLOWING.
    bond, schedule = setup(
        issue_date="2023-08-31",
        maturity_date="2024-08-31",
        business_day_convention="MODIFIED_FOLLOWING",
    )
    assert schedule.redemption_payment_date == d("2024-08-30")
    with pytest.raises(SettlementError, match="coupon-entitlement"):
        accrued_interest(bond, schedule, d("2024-08-30"))
    with pytest.raises(SettlementError, match="contractual maturity"):
        accrued_interest(bond, schedule, d("2024-08-31"))
    assert accrued_interest(bond, schedule, d("2024-08-29")).accrual_end == d("2024-08-31")


# ------------------------------------------------------------------ AccruedInterest validation


def _result(**overrides: object) -> object:
    from engine.cashflows import AccruedInterest

    kwargs: dict[str, object] = {
        "bond_id": "FRB-TEST",
        "currency": "INR",
        "settlement_date": d("2024-04-15"),
        "amount": Decimal("18.75"),
        "year_fraction": Decimal("0.25"),
        "period_number": 1,
        "period_type": PeriodType.REGULAR,
        "accrual_start": d("2024-01-15"),
        "accrual_end": d("2024-07-15"),
        "day_count": make_bond().term_sheet.conventions.day_count,
    }
    kwargs.update(overrides)
    return AccruedInterest(**kwargs)  # type: ignore[arg-type]


ZERO_COUPON_SHAPE: dict[str, object] = {
    "amount": Decimal(0),
    "year_fraction": Decimal(0),
    "period_number": None,
    "period_type": None,
    "accrual_start": None,
    "accrual_end": None,
    "day_count": None,
}


def test_valid_direct_construction() -> None:
    _result()
    _result(settlement_date=d("2024-01-15"), amount=Decimal(0), year_fraction=Decimal(0))
    _result(**ZERO_COUPON_SHAPE)


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"bond_id": ""}, "bond_id"),
        ({"currency": "Rs"}, "currency"),
        ({"settlement_date": "2024-04-15"}, "settlement_date"),
        ({"settlement_date": datetime(2024, 4, 15)}, "settlement_date"),
        ({"amount": Decimal("-1")}, "amount"),
        ({"amount": 18.75}, "amount"),
        ({"amount": Decimal("NaN")}, "amount"),
        ({"year_fraction": Decimal("-0.25")}, "year_fraction"),
        ({"year_fraction": "0.25"}, "year_fraction"),
        ({"amount": Decimal(0)}, "amount"),  # zero amount with a positive fraction
        ({"year_fraction": Decimal(0)}, "amount"),  # positive amount with a zero fraction
        ({"period_number": 0}, "period_number"),
        ({"period_number": None}, "period_number"),
        ({"period_type": "REGULAR"}, "period_type"),
        ({"day_count": None}, "day_count"),
        ({"accrual_start": None}, "accrual_start"),
        ({"accrual_end": d("2024-01-15")}, "accrual_end"),
        ({"settlement_date": d("2024-07-15")}, "settlement_date"),  # = accrual_end
        ({"settlement_date": d("2024-01-14")}, "settlement_date"),  # before accrual_start
        ({**ZERO_COUPON_SHAPE, "amount": Decimal(1), "year_fraction": Decimal(1)}, "amount"),
    ],
)
def test_invalid_direct_construction_is_rejected(overrides: dict[str, object], field: str) -> None:
    from engine.common.exceptions import CashFlowError

    with pytest.raises(CashFlowError) as excinfo:
        _result(**overrides)
    assert field in {i.field for i in excinfo.value.issues}


def test_engine_results_pass_their_own_validation() -> None:
    bond, schedule = setup(issue_date="2023-11-01", stub=StubConvention.LONG_INITIAL)
    result = accrued_interest(bond, schedule, d("2024-03-15"))
    assert dataclasses.replace(result) == result
