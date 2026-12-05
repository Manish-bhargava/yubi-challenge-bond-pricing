"""Business calendars and business-day adjustment.

Weekday facts used below (verified against the Gregorian calendar):
2024-03-29 Fri, 03-30 Sat, 03-31 Sun, 04-01 Mon; 2024-05-31 Fri, 06-01 Sat,
06-03 Mon; 2024-12-27 Fri, 12-28 Sat, 12-30 Mon, 12-31 Tue; 2025-01-01 Wed,
01-02 Thu.
"""

from __future__ import annotations

import dataclasses
from datetime import date, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from engine.bonds import BusinessDayConvention
from engine.common.exceptions import CalendarError
from engine.schedules import BusinessCalendar, Weekday

F = BusinessDayConvention.FOLLOWING
MF = BusinessDayConvention.MODIFIED_FOLLOWING
P = BusinessDayConvention.PRECEDING
MP = BusinessDayConvention.MODIFIED_PRECEDING
U = BusinessDayConvention.UNADJUSTED
SAT_SUN = frozenset({Weekday.SATURDAY, Weekday.SUNDAY})
YEAR_END_HOLIDAYS = (date(2024, 12, 30), date(2024, 12, 31), date(2025, 1, 1))


def d(text: str) -> date:
    return date.fromisoformat(text)


def make_calendar(**overrides: object) -> BusinessCalendar:
    kwargs: dict[str, object] = {
        "calendar_id": "TEST_CAL",
        "weekend_days": SAT_SUN,
        "holidays": (),
        "valid_from": date(2020, 1, 1),
        "valid_until": date(2030, 12, 31),
    }
    kwargs.update(overrides)
    return BusinessCalendar(**kwargs)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- queries


def test_weekends_and_business_days() -> None:
    calendar = make_calendar()
    assert calendar.is_business_day(d("2024-03-29"))
    assert calendar.is_weekend(d("2024-03-30"))
    assert calendar.is_weekend(d("2024-03-31"))
    assert not calendar.is_business_day(d("2024-03-30"))
    assert not calendar.is_holiday(d("2024-03-30"))


def test_explicit_holidays_are_not_business_days() -> None:
    calendar = make_calendar(holidays=YEAR_END_HOLIDAYS)
    assert calendar.is_holiday(d("2024-12-31"))
    assert not calendar.is_weekend(d("2024-12-31"))
    assert not calendar.is_business_day(d("2024-12-31"))
    assert calendar.is_business_day(d("2025-01-02"))


def test_empty_holiday_collection_means_weekends_only() -> None:
    calendar = make_calendar(holidays=[])
    assert calendar.holidays == frozenset()
    assert calendar.is_business_day(d("2024-12-25"))


def test_next_and_previous_business_day_are_strict() -> None:
    calendar = make_calendar()
    assert calendar.next_business_day(d("2024-03-29")) == d("2024-04-01")
    assert calendar.previous_business_day(d("2024-04-01")) == d("2024-03-29")
    assert calendar.next_business_day(d("2024-04-01")) == d("2024-04-02")
    assert calendar.previous_business_day(d("2024-03-30")) == d("2024-03-29")


def test_consecutive_holidays_across_the_year_boundary() -> None:
    calendar = make_calendar(holidays=YEAR_END_HOLIDAYS)
    assert calendar.next_business_day(d("2024-12-27")) == d("2025-01-02")
    assert calendar.previous_business_day(d("2025-01-02")) == d("2024-12-27")


# --------------------------------------------------------------------------- adjustment


@pytest.mark.parametrize(
    ("day", "convention", "expected"),
    [
        # A business day never moves.
        ("2024-03-29", F, "2024-03-29"),
        ("2024-03-29", MF, "2024-03-29"),
        ("2024-03-29", P, "2024-03-29"),
        ("2024-03-29", MP, "2024-03-29"),
        # Weekend inside a month.
        ("2024-06-15", F, "2024-06-17"),
        ("2024-06-15", P, "2024-06-14"),
        # Saturday 30 March: FOLLOWING crosses into April, so MODIFIED_FOLLOWING goes back.
        ("2024-03-30", F, "2024-04-01"),
        ("2024-03-30", MF, "2024-03-29"),
        ("2024-03-30", P, "2024-03-29"),
        ("2024-03-30", MP, "2024-03-29"),
        # Saturday 1 June: PRECEDING crosses into May, so MODIFIED_PRECEDING goes forward.
        ("2024-06-01", P, "2024-05-31"),
        ("2024-06-01", MP, "2024-06-03"),
        ("2024-06-01", F, "2024-06-03"),
        ("2024-06-01", MF, "2024-06-03"),
        # Unadjusted keeps non-business days.
        ("2024-03-30", U, "2024-03-30"),
    ],
)
def test_business_day_conventions(
    day: str, convention: BusinessDayConvention, expected: str
) -> None:
    assert make_calendar().adjust(d(day), convention) == d(expected)


@pytest.mark.parametrize(
    ("day", "convention", "expected"),
    [
        ("2024-12-28", F, "2025-01-02"),  # weekend + 3 holidays, into the next year
        ("2024-12-28", MF, "2024-12-27"),  # would leave December, so back to Friday
        ("2025-01-01", P, "2024-12-27"),
        ("2025-01-01", MP, "2025-01-02"),  # would leave January, so forward
        ("2024-12-31", MF, "2024-12-27"),
    ],
)
def test_adjustment_with_consecutive_holidays(
    day: str, convention: BusinessDayConvention, expected: str
) -> None:
    calendar = make_calendar(holidays=YEAR_END_HOLIDAYS)
    assert calendar.adjust(d(day), convention) == d(expected)


def test_configurable_weekend_friday_saturday() -> None:
    calendar = make_calendar(weekend_days={Weekday.FRIDAY, Weekday.SATURDAY})
    assert not calendar.is_business_day(d("2024-03-29"))  # Friday
    assert calendar.is_business_day(d("2024-03-31"))  # Sunday
    assert calendar.adjust(d("2024-03-29"), F) == d("2024-03-31")
    assert calendar.adjust(d("2024-03-30"), P) == d("2024-03-28")


def test_calendar_without_weekends() -> None:
    calendar = make_calendar(weekend_days=frozenset())
    assert calendar.is_business_day(d("2024-03-30"))
    assert calendar.adjust(d("2024-03-30"), F) == d("2024-03-30")


# --------------------------------------------------------------------------- coverage


def test_dates_outside_coverage_raise_instead_of_assuming_no_holidays() -> None:
    calendar = make_calendar(valid_from=date(2024, 1, 1), valid_until=date(2024, 12, 31))
    for query in (
        lambda: calendar.is_business_day(d("2025-01-02")),
        lambda: calendar.is_holiday(d("2023-12-31")),
        lambda: calendar.adjust(d("2025-06-02"), F),
        lambda: calendar.next_business_day(d("2025-01-01")),
    ):
        with pytest.raises(CalendarError, match="outside calendar TEST_CAL's coverage"):
            query()


def test_weekends_are_known_outside_coverage_but_weekdays_are_not() -> None:
    calendar = make_calendar(valid_from=date(2024, 1, 1), valid_until=date(2024, 3, 30))
    assert calendar.is_weekend(d("2024-03-31"))  # Sunday, outside coverage
    assert not calendar.is_business_day(d("2024-03-31"))
    with pytest.raises(CalendarError, match="its holidays there are unknown"):
        calendar.is_business_day(d("2024-04-01"))  # Monday, outside coverage


def test_rolling_onto_an_uncovered_weekday_raises() -> None:
    calendar = make_calendar(valid_from=date(2024, 1, 1), valid_until=date(2024, 3, 30))
    with pytest.raises(CalendarError, match="outside calendar TEST_CAL's coverage"):
        calendar.adjust(d("2024-03-30"), F)  # Sunday 31 March is known, Monday 1 April is not
    # MODIFIED_FOLLOWING never looks past month end: 31 March is a Sunday, so it goes back.
    assert calendar.adjust(d("2024-03-30"), MF) == d("2024-03-29")


def test_modified_convention_raises_when_coverage_ends_inside_the_month() -> None:
    calendar = make_calendar(valid_from=date(2024, 1, 1), valid_until=date(2024, 3, 23))
    with pytest.raises(CalendarError, match="coverage"):
        calendar.adjust(d("2024-03-23"), MF)  # Saturday; Monday 25 March is unknown
    late_start = make_calendar(valid_from=date(2024, 6, 9), valid_until=date(2024, 12, 31))
    with pytest.raises(CalendarError, match="coverage"):
        late_start.adjust(d("2024-06-09"), MP)  # Sunday; Friday 7 June is unknown


def test_modified_preceding_uses_weekend_knowledge_before_coverage() -> None:
    calendar = make_calendar(valid_from=date(2024, 6, 2), valid_until=date(2024, 12, 31))
    # Sunday 2 June: 1 June is a Saturday (known), so MP goes forward to Monday 3 June.
    assert calendar.adjust(d("2024-06-02"), MP) == d("2024-06-03")


def test_running_off_the_date_range_raises() -> None:
    calendar = make_calendar(
        valid_from=date.min, valid_until=date.max, holidays=(date(9999, 12, 31),)
    )
    with pytest.raises(CalendarError, match="representable date range"):
        calendar.adjust(date(9999, 12, 31), F)
    assert calendar.adjust(date(9999, 12, 31), MF) == date(9999, 12, 30)


def test_unadjusted_needs_no_coverage() -> None:
    calendar = make_calendar(valid_from=date(2024, 1, 1), valid_until=date(2024, 1, 31))
    assert calendar.adjust(d("2030-06-01"), U) == d("2030-06-01")


def test_full_range_weekend_calendar_is_supported() -> None:
    calendar = make_calendar(valid_from=date.min, valid_until=date.max)
    assert calendar.adjust(date(9999, 12, 31), F) == date(9999, 12, 31)  # a Friday
    assert calendar.adjust(date(1, 1, 1), P) == date(1, 1, 1)  # a Monday


# --------------------------------------------------------------------------- construction


def test_holidays_are_normalised_and_immutable() -> None:
    holidays = [d("2024-12-31"), d("2024-12-30"), d("2024-12-31")]
    calendar = make_calendar(holidays=holidays)
    holidays.append(d("2024-06-03"))
    assert calendar.holidays == frozenset({d("2024-12-30"), d("2024-12-31")})
    assert isinstance(calendar.weekend_days, frozenset)
    with pytest.raises(dataclasses.FrozenInstanceError):
        calendar.holidays = frozenset()  # type: ignore[misc]
    assert calendar == make_calendar(holidays=(d("2024-12-30"), d("2024-12-31")))
    assert hash(calendar) == hash(make_calendar(holidays={d("2024-12-31"), d("2024-12-30")}))


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"calendar_id": "test_cal"}, "calendar_id"),
        ({"calendar_id": ""}, "calendar_id"),
        ({"weekend_days": {6, 7}}, "weekend_days"),
        ({"weekend_days": "SATURDAY"}, "weekend_days"),
        ({"weekend_days": None}, "weekend_days"),
        ({"weekend_days": frozenset(Weekday)}, "weekend_days"),
        ({"holidays": None}, "holidays"),
        ({"holidays": ["2024-12-25"]}, "holidays[0]"),
        ({"holidays": [datetime(2024, 12, 25)]}, "holidays[0]"),
        ({"holidays": [date(2031, 1, 1)]}, "holidays[0]"),
        ({"valid_from": "2020-01-01"}, "valid_from"),
        ({"valid_until": date(2019, 1, 1)}, "valid_until"),
    ],
)
def test_invalid_calendars_are_rejected(overrides: dict[str, object], field: str) -> None:
    with pytest.raises(CalendarError) as info:
        make_calendar(**overrides)
    assert info.value.fields == {field}


@pytest.mark.parametrize(
    ("day", "convention", "field"),
    [
        (datetime(2024, 3, 30, 10), F, "date"),
        ("2024-03-30", F, "date"),
        (date(2024, 3, 30), "FOLLOWING", "convention"),
        (date(2024, 3, 30), None, "convention"),
    ],
)
def test_adjust_rejects_invalid_arguments(day: object, convention: object, field: str) -> None:
    with pytest.raises(CalendarError) as info:
        make_calendar().adjust(day, convention)  # type: ignore[arg-type]
    assert info.value.fields == {field}


# --------------------------------------------------------------------------- properties

_DAYS = st.dates(min_value=date(2024, 1, 1), max_value=date(2024, 12, 31))
_HOLIDAYS = st.lists(_DAYS, max_size=10)


@given(_DAYS, _HOLIDAYS, st.sampled_from([F, MF, P, MP]))
def test_property_adjusted_dates_are_business_days_in_the_right_direction(
    day: date, holidays: list[date], convention: BusinessDayConvention
) -> None:
    calendar = make_calendar(holidays=holidays)
    adjusted = calendar.adjust(day, convention)
    assert calendar.is_business_day(adjusted)
    assert abs((adjusted - day).days) <= 7 + len(holidays)
    if convention is F:
        assert adjusted >= day
    if convention is P:
        assert adjusted <= day
    if convention in (MF, MP):
        assert adjusted.month == day.month  # every month keeps a business day here
    if calendar.is_business_day(day):
        assert adjusted == day
    assert calendar.adjust(day, convention) == adjusted


@given(_DAYS, _HOLIDAYS)
def test_property_no_business_day_is_skipped(day: date, holidays: list[date]) -> None:
    calendar = make_calendar(holidays=holidays)
    following = calendar.next_business_day(day)
    gap = (following - day).days
    assert all(not calendar.is_business_day(day + timedelta(days=i)) for i in range(1, gap))


def test_unhandled_business_day_convention_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    import enum

    from engine.schedules import calendars as calendars_module

    members = {m.name: m.value for m in BusinessDayConvention} | {"NEAREST": "NEAREST"}
    Extended = enum.Enum("Extended", members)  # type: ignore[misc]  # noqa: N806

    monkeypatch.setattr(calendars_module, "BusinessDayConvention", Extended)
    with pytest.raises(CalendarError, match="no adjustment rule"):
        make_calendar().adjust(d("2024-03-30"), Extended["NEAREST"])  # type: ignore[arg-type]
