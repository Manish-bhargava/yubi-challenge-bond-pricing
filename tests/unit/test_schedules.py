"""Coupon schedule generation.

Expected dates are written out by hand. ICMA day counts in comments are hand
counted. Weekdays used: 2024-06-15 Sat, 2024-08-31 Sat, 2024-08-30 Fri,
2024-09-02 Mon, 2024-02-29 Thu, 2025-03-01 Sat.
"""

from __future__ import annotations

import dataclasses
import itertools
from datetime import date, timedelta
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from engine.bonds import Bond, CouponFrequency, DayCountConvention, parse_bond
from engine.common.exceptions import CalendarError, ScheduleError
from engine.schedules import (
    BusinessCalendar,
    CouponSchedule,
    PeriodType,
    ReferencePeriod,
    SchedulePeriod,
    StubConvention,
    Weekday,
    generate_schedule,
    year_fraction_exact,
)

SAT_SUN = frozenset({Weekday.SATURDAY, Weekday.SUNDAY})


def d(text: str) -> date:
    return date.fromisoformat(text)


def make_calendar(**overrides: object) -> BusinessCalendar:
    kwargs: dict[str, object] = {
        "calendar_id": "WEEKENDS_ONLY",
        "weekend_days": SAT_SUN,
        "holidays": (),
        "valid_from": date(1900, 1, 1),
        "valid_until": date(2200, 12, 31),
    }
    kwargs.update(overrides)
    return BusinessCalendar(**kwargs)  # type: ignore[arg-type]


CALENDAR = make_calendar()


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
    return make_bond(
        instrument_type="ZERO_COUPON",
        coupon_rate=None,
        coupon_frequency=None,
        day_count="ACT_365_FIXED",
        **overrides,
    )


def accruals(schedule: CouponSchedule) -> list[tuple[str, str]]:
    return [(p.accrual_start.isoformat(), p.accrual_end.isoformat()) for p in schedule.periods]


def icma(schedule: CouponSchedule, period: SchedulePeriod) -> Fraction:
    return year_fraction_exact(
        DayCountConvention.ACT_ACT_ICMA,
        period.accrual_start,
        period.accrual_end,
        frequency=schedule.frequency,
        reference_periods=period.reference_periods,
    )


# --------------------------------------------------------------------------- regular schedules


@pytest.mark.parametrize(
    ("frequency", "count"),
    [("ANNUAL", 5), ("SEMI_ANNUAL", 10), ("QUARTERLY", 20), ("MONTHLY", 60)],
)
def test_regular_schedules_for_every_frequency(frequency: str, count: int) -> None:
    schedule = generate_schedule(make_bond(coupon_frequency=frequency), CALENDAR)
    assert len(schedule.periods) == count
    assert schedule.stub is None
    assert all(p.period_type is PeriodType.REGULAR for p in schedule.periods)
    assert [p.number for p in schedule.periods] == list(range(1, count + 1))
    assert schedule.periods[0].accrual_start == d("2024-01-15")
    assert schedule.periods[-1].accrual_end == d("2029-01-15")


def test_semi_annual_dates() -> None:
    schedule = generate_schedule(make_bond(maturity_date="2026-01-15"), CALENDAR)
    assert accruals(schedule) == [
        ("2024-01-15", "2024-07-15"),
        ("2024-07-15", "2025-01-15"),
        ("2025-01-15", "2025-07-15"),
        ("2025-07-15", "2026-01-15"),
    ]
    for period in schedule.periods:
        assert period.reference_periods == (
            ReferencePeriod(period.accrual_start, period.accrual_end),
        )
        assert icma(schedule, period) == Fraction(1, 2)


def test_monthly_month_end_schedule_does_not_drift() -> None:
    # Day 31 anchor: rolling from the anchor (not from the previous date) keeps month ends.
    bond = make_bond(
        issue_date="2024-01-31", maturity_date="2024-07-31", coupon_frequency="MONTHLY"
    )
    schedule = generate_schedule(bond, CALENDAR)
    assert [p.accrual_end.isoformat() for p in schedule.periods] == [
        "2024-02-29",
        "2024-03-31",
        "2024-04-30",
        "2024-05-31",
        "2024-06-30",
        "2024-07-31",
    ]
    assert schedule.end_of_month is None  # the rule made no difference


# --------------------------------------------------------------------------- stubs


IRREGULAR = {"issue_date": "2024-03-01", "maturity_date": "2026-01-15"}


def test_irregular_dates_without_a_stub_rule_are_rejected() -> None:
    with pytest.raises(ScheduleError, match="explicit stub rule is required") as info:
        generate_schedule(make_bond(**IRREGULAR), CALENDAR)
    assert info.value.fields == {"stub"}


def test_short_initial_stub() -> None:
    schedule = generate_schedule(
        make_bond(**IRREGULAR), CALENDAR, stub=StubConvention.SHORT_INITIAL
    )
    assert accruals(schedule) == [
        ("2024-03-01", "2024-07-15"),
        ("2024-07-15", "2025-01-15"),
        ("2025-01-15", "2025-07-15"),
        ("2025-07-15", "2026-01-15"),
    ]
    first = schedule.periods[0]
    assert first.period_type is PeriodType.SHORT_INITIAL
    assert first.reference_periods == (ReferencePeriod(d("2024-01-15"), d("2024-07-15")),)
    # 2024-03-01..07-15 = 136 days of a 182-day notional period.
    assert icma(schedule, first) == Fraction(136, 2 * 182)
    assert schedule.stub is StubConvention.SHORT_INITIAL


def test_long_initial_stub() -> None:
    schedule = generate_schedule(make_bond(**IRREGULAR), CALENDAR, stub=StubConvention.LONG_INITIAL)
    assert accruals(schedule) == [
        ("2024-03-01", "2025-01-15"),
        ("2025-01-15", "2025-07-15"),
        ("2025-07-15", "2026-01-15"),
    ]
    first = schedule.periods[0]
    assert first.period_type is PeriodType.LONG_INITIAL
    assert first.reference_periods == (
        ReferencePeriod(d("2024-01-15"), d("2024-07-15")),
        ReferencePeriod(d("2024-07-15"), d("2025-01-15")),
    )
    # 136/(2*182) for the stub part plus a full 184-day period (1/2).
    assert icma(schedule, first) == Fraction(136, 364) + Fraction(1, 2)


def test_short_final_stub() -> None:
    schedule = generate_schedule(make_bond(**IRREGULAR), CALENDAR, stub=StubConvention.SHORT_FINAL)
    assert accruals(schedule) == [
        ("2024-03-01", "2024-09-01"),
        ("2024-09-01", "2025-03-01"),
        ("2025-03-01", "2025-09-01"),
        ("2025-09-01", "2026-01-15"),
    ]
    last = schedule.periods[-1]
    assert last.period_type is PeriodType.SHORT_FINAL
    assert last.reference_periods == (ReferencePeriod(d("2025-09-01"), d("2026-03-01")),)
    # 2025-09-01..2026-01-15 = 136 days of a 181-day notional period.
    assert icma(schedule, last) == Fraction(136, 2 * 181)


def test_long_final_stub() -> None:
    schedule = generate_schedule(make_bond(**IRREGULAR), CALENDAR, stub=StubConvention.LONG_FINAL)
    assert accruals(schedule) == [
        ("2024-03-01", "2024-09-01"),
        ("2024-09-01", "2025-03-01"),
        ("2025-03-01", "2026-01-15"),
    ]
    last = schedule.periods[-1]
    assert last.period_type is PeriodType.LONG_FINAL
    assert last.reference_periods == (
        ReferencePeriod(d("2025-03-01"), d("2025-09-01")),
        ReferencePeriod(d("2025-09-01"), d("2026-03-01")),
    )


SHORT_TERM = {"issue_date": "2024-01-15", "maturity_date": "2024-04-15"}


@pytest.mark.parametrize(
    ("stub", "reference"),
    [
        (StubConvention.SHORT_INITIAL, ("2023-10-15", "2024-04-15")),
        (StubConvention.SHORT_FINAL, ("2024-01-15", "2024-07-15")),
    ],
)
def test_term_shorter_than_one_period_is_a_single_short_stub(
    stub: StubConvention, reference: tuple[str, str]
) -> None:
    schedule = generate_schedule(make_bond(**SHORT_TERM), CALENDAR, stub=stub)
    assert accruals(schedule) == [("2024-01-15", "2024-04-15")]
    assert schedule.periods[0].period_type is PeriodType[stub.name]
    assert schedule.periods[0].reference_periods == (
        ReferencePeriod(d(reference[0]), d(reference[1])),
    )


@pytest.mark.parametrize("stub", [StubConvention.LONG_INITIAL, StubConvention.LONG_FINAL])
def test_long_stub_without_a_regular_period_to_merge_into_is_rejected(
    stub: StubConvention,
) -> None:
    with pytest.raises(ScheduleError, match="use a short stub") as info:
        generate_schedule(make_bond(**SHORT_TERM), CALENDAR, stub=stub)
    assert info.value.fields == {"stub"}


@pytest.mark.parametrize("stub", list(StubConvention))
def test_stub_rule_is_not_applied_when_dates_are_regular(stub: StubConvention) -> None:
    schedule = generate_schedule(make_bond(maturity_date="2026-01-15"), CALENDAR, stub=stub)
    assert schedule.stub is None
    assert len(schedule.periods) == 4
    assert all(p.period_type is PeriodType.REGULAR for p in schedule.periods)


# --------------------------------------------------------------------------- end of month


def test_month_end_anchor_before_the_31st_needs_an_explicit_rule() -> None:
    bond = make_bond(issue_date="2024-04-30", maturity_date="2025-04-30")
    with pytest.raises(ScheduleError, match="end-of-month rule") as info:
        generate_schedule(bond, CALENDAR)
    assert info.value.fields == {"end_of_month"}
    keep_day = generate_schedule(bond, CALENDAR, end_of_month=False)
    month_end = generate_schedule(bond, CALENDAR, end_of_month=True)
    assert keep_day.periods[0].accrual_end == d("2024-10-30")
    assert month_end.periods[0].accrual_end == d("2024-10-31")
    assert (keep_day.end_of_month, month_end.end_of_month) == (False, True)


def test_quarterly_month_end_through_leap_february() -> None:
    bond = make_bond(
        issue_date="2023-11-30", maturity_date="2024-11-30", coupon_frequency="QUARTERLY"
    )
    with pytest.raises(ScheduleError, match="end-of-month rule"):
        generate_schedule(bond, CALENDAR)
    month_end = generate_schedule(bond, CALENDAR, end_of_month=True)
    assert [p.accrual_end.isoformat() for p in month_end.periods] == [
        "2024-02-29",
        "2024-05-31",
        "2024-08-31",
        "2024-11-30",
    ]
    keep_day = generate_schedule(bond, CALENDAR, end_of_month=False)
    assert [p.accrual_end.isoformat() for p in keep_day.periods] == [
        "2024-02-29",  # 30 February does not exist: last day of the month
        "2024-05-30",
        "2024-08-30",
        "2024-11-30",
    ]


def test_leap_february_maturity_with_a_31st_issue_is_regular_without_a_rule() -> None:
    bond = make_bond(issue_date="2023-08-31", maturity_date="2024-02-29")
    schedule = generate_schedule(bond, CALENDAR)
    assert accruals(schedule) == [("2023-08-31", "2024-02-29")]


def test_non_leap_february_anchor_where_the_rule_does_not_matter() -> None:
    # Rolling back from 28 Feb 2024 (not a month end in a leap year) fits exactly.
    bond = make_bond(issue_date="2023-02-28", maturity_date="2024-02-28")
    schedule = generate_schedule(bond, CALENDAR)
    assert accruals(schedule) == [("2023-02-28", "2023-08-28"), ("2023-08-28", "2024-02-28")]


def test_end_of_month_rule_with_a_stub() -> None:
    bond = make_bond(issue_date="2024-02-10", maturity_date="2025-04-30")
    with pytest.raises(ScheduleError, match="end-of-month rule"):
        generate_schedule(bond, CALENDAR, stub=StubConvention.SHORT_INITIAL)
    schedule = generate_schedule(
        bond, CALENDAR, stub=StubConvention.SHORT_INITIAL, end_of_month=True
    )
    assert accruals(schedule) == [
        ("2024-02-10", "2024-04-30"),
        ("2024-04-30", "2024-10-31"),
        ("2024-10-31", "2025-04-30"),
    ]


# --------------------------------------------------------------------------- business days


@pytest.mark.parametrize(
    ("convention", "final_payment"),
    [
        ("UNADJUSTED", "2024-08-31"),
        ("FOLLOWING", "2024-09-02"),
        ("MODIFIED_FOLLOWING", "2024-08-30"),
        ("PRECEDING", "2024-08-30"),
        ("MODIFIED_PRECEDING", "2024-08-30"),
    ],
)
def test_payment_dates_are_adjusted_but_accrual_dates_are_not(
    convention: str, final_payment: str
) -> None:
    bond = make_bond(
        issue_date="2023-08-31", maturity_date="2024-08-31", business_day_convention=convention
    )
    schedule = generate_schedule(bond, CALENDAR)
    last = schedule.periods[-1]
    assert last.accrual_end == d("2024-08-31")  # contractual, a Saturday
    assert last.payment_date == d(final_payment)
    assert schedule.redemption_payment_date == d(final_payment)
    assert schedule.maturity_date == d("2024-08-31")
    assert schedule.periods[0].payment_date == d("2024-02-29")  # a Thursday
    assert schedule.periods[1].accrual_start == d("2024-02-29")


def test_explicit_holiday_moves_a_payment_date() -> None:
    calendar = make_calendar(holidays=(d("2024-07-15"),))
    bond = make_bond(maturity_date="2025-01-15", business_day_convention="FOLLOWING")
    schedule = generate_schedule(bond, calendar)
    assert schedule.periods[0].accrual_end == d("2024-07-15")
    assert schedule.periods[0].payment_date == d("2024-07-16")


def test_adjustment_that_reorders_payments_is_rejected() -> None:
    blocked = [d("2024-02-15") + timedelta(days=i) for i in range(33)]  # 15 Feb .. 18 Mar
    calendar = make_calendar(holidays=blocked)
    bond = make_bond(
        maturity_date="2024-04-15", coupon_frequency="MONTHLY", business_day_convention="FOLLOWING"
    )
    with pytest.raises(ScheduleError, match="made two payments coincide or cross"):
        generate_schedule(bond, calendar)


def test_one_day_weekend_stub_whose_payments_coincide_is_rejected_not_merged() -> None:
    # Found by the property test: annual, SHORT_FINAL leaves a one-day stub from
    # Saturday 2005-02-05 to Sunday 2005-02-06. FOLLOWING moves both payments to
    # Monday 2005-02-07, so two coupons would share one date.
    bond = make_bond(
        issue_date="2001-02-05",
        maturity_date="2005-02-06",
        coupon_frequency="ANNUAL",
        business_day_convention="FOLLOWING",
    )
    with pytest.raises(ScheduleError, match="made two payments coincide") as info:
        generate_schedule(bond, CALENDAR, stub=StubConvention.SHORT_FINAL, end_of_month=False)
    assert info.value.fields == {"periods[4].payment_date"}
    # The same dates are valid unadjusted, or with the stub merged (long final).
    unadjusted = make_bond(
        issue_date="2001-02-05", maturity_date="2005-02-06", coupon_frequency="ANNUAL"
    )
    short = generate_schedule(unadjusted, CALENDAR, stub=StubConvention.SHORT_FINAL)
    assert accruals(short)[-1] == ("2005-02-05", "2005-02-06")
    merged = generate_schedule(bond, CALENDAR, stub=StubConvention.LONG_FINAL)
    assert accruals(merged)[-1] == ("2004-02-05", "2005-02-06")


def test_calendar_must_match_the_bond_reference() -> None:
    with pytest.raises(ScheduleError) as info:
        generate_schedule(make_bond(), make_calendar(calendar_id="OTHER_CAL"))
    assert info.value.fields == {"calendar"}


def test_calendar_must_cover_adjusted_dates() -> None:
    short = make_calendar(valid_from=date(2024, 1, 1), valid_until=date(2025, 12, 31))
    with pytest.raises(CalendarError, match="coverage"):
        generate_schedule(make_bond(business_day_convention="FOLLOWING"), short)
    # UNADJUSTED never consults the calendar.
    assert len(generate_schedule(make_bond(), short).periods) == 10


# --------------------------------------------------------------------------- zero coupon


def test_zero_coupon_bond_has_no_coupon_periods() -> None:
    bond = zero_bond(maturity_date="2024-08-31", business_day_convention="FOLLOWING")
    schedule = generate_schedule(bond, CALENDAR)
    assert schedule.periods == ()
    assert schedule.frequency is None
    assert schedule.redemption_payment_date == d("2024-09-02")
    assert schedule.maturity_date == d("2024-08-31")


@pytest.mark.parametrize("kwargs", [{"stub": StubConvention.SHORT_INITIAL}, {"end_of_month": True}])
def test_zero_coupon_rejects_coupon_schedule_options(kwargs: dict[str, object]) -> None:
    with pytest.raises(ScheduleError, match="does not apply to a zero-coupon bond"):
        generate_schedule(zero_bond(), CALENDAR, **kwargs)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- invalid input


@pytest.mark.parametrize(
    ("args", "kwargs", "field"),
    [
        (("bond", CALENDAR), {}, "bond"),
        ((make_bond(), "calendar"), {}, "calendar"),
        ((make_bond(), CALENDAR), {"stub": "SHORT_INITIAL"}, "stub"),
        ((make_bond(), CALENDAR), {"end_of_month": "yes"}, "end_of_month"),
        ((make_bond(), CALENDAR), {"end_of_month": 1}, "end_of_month"),
    ],
)
def test_generate_schedule_rejects_invalid_arguments(
    args: tuple[object, ...], kwargs: dict[str, object], field: str
) -> None:
    with pytest.raises(ScheduleError) as info:
        generate_schedule(*args, **kwargs)  # type: ignore[arg-type]
    assert field in info.value.fields


@pytest.mark.parametrize(
    "overrides",
    [
        {"coupon_frequency": "WEEKLY"},
        {"coupon_frequency": "DAILY"},
        {"maturity_date": "2024-01-15"},
        {"maturity_date": "2023-01-15"},
    ],
)
def test_unsupported_frequencies_and_bad_dates_never_reach_the_generator(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(Exception, match="invalid term sheet"):
        make_bond(**overrides)


def test_schedule_model_rejects_inconsistent_periods() -> None:
    good = generate_schedule(make_bond(maturity_date="2025-01-15"), CALENDAR)
    first, second = good.periods
    gap = dataclasses.replace(second, accrual_start=d("2024-07-16"))
    with pytest.raises(ScheduleError, match="contiguous"):
        dataclasses.replace(good, periods=(first, gap))
    with pytest.raises(ScheduleError, match="last period must end on the maturity date"):
        dataclasses.replace(good, periods=(first,))
    with pytest.raises(ScheduleError, match="numbered"):
        dataclasses.replace(good, periods=(first, dataclasses.replace(second, number=3)))
    with pytest.raises(ScheduleError, match="no periods"):
        dataclasses.replace(good, frequency=None)
    with pytest.raises(ScheduleError, match="at least one period"):
        dataclasses.replace(good, periods=())


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"number": 0}, "number"),
        ({"number": True}, "number"),
        ({"accrual_end": d("2024-01-15")}, "accrual_end"),
        ({"reference_periods": ()}, "reference_periods"),
        (
            {"reference_periods": (ReferencePeriod(d("2024-02-01"), d("2024-07-15")),)},
            "reference_periods",
        ),
        ({"period_type": "REGULAR"}, "period_type"),
    ],
)
def test_schedule_period_validates_itself(overrides: dict[str, object], field: str) -> None:
    period = generate_schedule(make_bond(maturity_date="2024-07-15"), CALENDAR).periods[0]
    with pytest.raises(ScheduleError) as info:
        dataclasses.replace(period, **overrides)  # type: ignore[arg-type]
    assert field in info.value.fields


# --------------------------------------------------------------------------- immutability


def test_schedule_is_deeply_immutable_and_deterministic() -> None:
    bond = make_bond(**IRREGULAR)
    schedule = generate_schedule(bond, CALENDAR, stub=StubConvention.LONG_INITIAL)
    with pytest.raises(dataclasses.FrozenInstanceError):
        schedule.periods = ()  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        schedule.periods[0].payment_date = d("2030-01-01")  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        schedule.periods[0].reference_periods[0].start = d("2000-01-01")  # type: ignore[misc]
    assert isinstance(schedule.periods, tuple)
    assert isinstance(schedule.periods[0].reference_periods, tuple)
    again = generate_schedule(bond, CALENDAR, stub=StubConvention.LONG_INITIAL)
    assert again == schedule
    assert hash(again) == hash(schedule)


# --------------------------------------------------------------------------- properties


@st.composite
def bonds_with_rules(draw: st.DrawFn) -> tuple[Bond, StubConvention, bool, str]:
    issue = draw(st.dates(min_value=date(1990, 1, 1), max_value=date(2060, 12, 31)))
    maturity = issue + timedelta(days=draw(st.integers(1, 365 * 12)))
    frequency = draw(st.sampled_from([f.name for f in CouponFrequency]))
    convention = draw(
        st.sampled_from(
            ["UNADJUSTED", "FOLLOWING", "MODIFIED_FOLLOWING", "PRECEDING", "MODIFIED_PRECEDING"]
        )
    )
    bond = make_bond(
        issue_date=issue.isoformat(),
        maturity_date=maturity.isoformat(),
        coupon_frequency=frequency,
        business_day_convention=convention,
    )
    return bond, draw(st.sampled_from(list(StubConvention))), draw(st.booleans()), convention


@settings(max_examples=300, deadline=None)
@given(bonds_with_rules())
def test_property_schedule_invariants(args: tuple[Bond, StubConvention, bool, str]) -> None:
    bond, stub, eom, convention = args
    terms = bond.term_sheet
    error: ScheduleError | None = None
    try:
        schedule = generate_schedule(bond, CALENDAR, stub=stub, end_of_month=eom)
    except ScheduleError as exc:
        error = exc
    if error is not None:
        # The two legitimate refusals with explicit rules: a long stub with nothing to
        # merge into, or business-day adjustment making two payment dates coincide
        # (for example a one-day stub over a weekend).
        long_without_regular = stub.is_long and "use a short stub" in str(error)
        payments_collide = "made two payments coincide or cross" in str(error)
        assert long_without_regular or payments_collide
        return
    periods = schedule.periods
    assert periods[0].accrual_start == terms.issue_date
    assert periods[-1].accrual_end == terms.maturity_date
    for left, right in itertools.pairwise(periods):
        assert left.accrual_end == right.accrual_start
        assert left.payment_date < right.payment_date
    stubs = [p for p in periods if p.period_type is not PeriodType.REGULAR]
    assert len(stubs) <= 1
    assert (schedule.stub is None) == (not stubs)
    one_period = Fraction(1, int(schedule.frequency))  # type: ignore[arg-type]
    for period in periods:
        assert terms.issue_date <= period.accrual_start < period.accrual_end
        assert period.accrual_end <= terms.maturity_date
        fraction = icma(schedule, period)
        if period.period_type is PeriodType.REGULAR:
            assert fraction == one_period
        elif period.period_type.name.startswith("SHORT"):
            assert 0 < fraction < one_period
        else:
            assert one_period < fraction < 2 * one_period
        if convention != "UNADJUSTED":
            assert CALENDAR.is_business_day(period.payment_date)
    assert generate_schedule(bond, CALENDAR, stub=stub, end_of_month=eom) == schedule


@settings(max_examples=200, deadline=None)
@given(bonds_with_rules())
def test_property_without_rules_the_generator_never_guesses(
    args: tuple[Bond, StubConvention, bool, str],
) -> None:
    bond = args[0]
    error: ScheduleError | None = None
    try:
        schedule = generate_schedule(bond, CALENDAR)
    except ScheduleError as exc:
        error = exc
    if error is not None:
        assert error.fields <= {"stub", "end_of_month"}
        return
    assert schedule.stub is None
    assert all(p.period_type is PeriodType.REGULAR for p in schedule.periods)


def test_schedule_model_checks_period_container_start_and_numbering() -> None:
    good = generate_schedule(make_bond(maturity_date="2025-01-15"), CALENDAR)
    first, second = good.periods
    with pytest.raises(ScheduleError, match="must be a tuple of SchedulePeriod"):
        dataclasses.replace(good, periods=[first, second])  # type: ignore[arg-type]
    with pytest.raises(ScheduleError, match="first period must start on the issue date"):
        dataclasses.replace(good, issue_date=d("2024-01-01"))
    renumbered = (dataclasses.replace(first, number=2), dataclasses.replace(second, number=3))
    with pytest.raises(ScheduleError, match="numbered from 1"):
        dataclasses.replace(good, periods=renumbered)


def test_schedule_running_off_the_date_range_is_rejected() -> None:
    # Rolling back from 0002-01-15 needs a notional date before year 1.
    calendar = make_calendar(valid_from=date.min, valid_until=date.max)
    bond = make_bond(issue_date="0001-01-10", maturity_date="0002-01-15")
    with pytest.raises(ScheduleError, match="explicit stub rule is required"):
        generate_schedule(bond, calendar)
    with pytest.raises(ScheduleError, match="outside the supported date range"):
        generate_schedule(bond, calendar, stub=StubConvention.SHORT_INITIAL)
