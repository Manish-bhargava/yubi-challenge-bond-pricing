"""parse_calendar: untrusted calendar input -> BusinessCalendar, with every issue reported."""

from __future__ import annotations

from datetime import date

import pytest

from engine.common.exceptions import CalendarError
from engine.schedules import BusinessCalendar, Weekday, parse_calendar

VALID: dict[str, object] = {
    "calendar_id": "SYNTH_HOLIDAYS",
    "weekend_days": ["SATURDAY", "SUNDAY"],
    "holidays": ["2024-04-24", "2024-01-26"],
    "valid_from": "2024-01-01",
    "valid_until": "2030-12-31",
}


def test_valid_calendar_equals_the_directly_constructed_one() -> None:
    assert parse_calendar(VALID) == BusinessCalendar(
        calendar_id="SYNTH_HOLIDAYS",
        weekend_days=frozenset({Weekday.SATURDAY, Weekday.SUNDAY}),
        holidays=frozenset({date(2024, 4, 24), date(2024, 1, 26)}),
        valid_from=date(2024, 1, 1),
        valid_until=date(2030, 12, 31),
    )


def test_empty_weekend_and_holiday_lists_are_allowed() -> None:
    calendar = parse_calendar(VALID | {"weekend_days": [], "holidays": []})
    assert calendar.weekend_days == frozenset()
    assert calendar.holidays == frozenset()


def test_every_key_is_required() -> None:
    with pytest.raises(CalendarError) as excinfo:
        parse_calendar({})
    assert excinfo.value.fields == set(VALID)
    assert {issue.message for issue in excinfo.value.issues} == {"is required"}


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"extra": 1}, "extra"),
        ({"weekend_days": ["SAT"]}, "weekend_days[0]"),
        ({"weekend_days": "SATURDAY"}, "weekend_days"),
        ({"weekend_days": [6]}, "weekend_days[0]"),
        ({"holidays": "2024-01-26"}, "holidays"),
        ({"holidays": ["2024-02-30"]}, "holidays[0]"),
        ({"holidays": ["26/01/2024"]}, "holidays[0]"),
        ({"holidays": ["2031-01-01"]}, "holidays[0]"),  # outside the coverage window
        ({"valid_from": "2024-1-1"}, "valid_from"),
        ({"valid_until": "2023-12-31"}, "valid_until"),  # before valid_from
        ({"calendar_id": "weekends"}, "calendar_id"),
        ({"weekend_days": [d.name for d in Weekday]}, "weekend_days"),  # no business days
    ],
)
def test_invalid_fields_are_reported(overrides: dict[str, object], field: str) -> None:
    with pytest.raises(CalendarError) as excinfo:
        parse_calendar(VALID | overrides)
    assert field in excinfo.value.fields


def test_problems_are_reported_together_without_follow_on_duplicates() -> None:
    with pytest.raises(CalendarError) as excinfo:
        parse_calendar(VALID | {"weekend_days": ["SAT"], "holidays": "x", "valid_from": "bad"})
    assert excinfo.value.fields == {"weekend_days[0]", "holidays", "valid_from"}


def test_non_mapping_is_rejected() -> None:
    with pytest.raises(CalendarError) as excinfo:
        parse_calendar(["WEEKENDS_ONLY"])
    assert excinfo.value.fields == {"calendar"}
