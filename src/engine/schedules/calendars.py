"""Explicit business-day calendars and business-day adjustment.

A :class:`BusinessCalendar` is configured entirely by its inputs. No country's
holidays are built in, nothing is downloaded and nothing is inferred:

* ``weekend_days``: the weekdays that are never business days. Required and
  explicit, because weekends differ between markets. It may be empty, but it
  may not contain all seven days.
* ``holidays``: explicit non-business dates. Any iterable of dates is accepted
  and stored as a ``frozenset`` (duplicates collapse; order is irrelevant).
* ``valid_from`` / ``valid_until``: the inclusive date range for which the
  holiday list is declared complete. Asking about a date outside it raises
  :class:`CalendarError` instead of silently assuming "no holidays there".
  A purely weekend-based calendar can declare ``date.min`` to ``date.max``.

``calendar_id`` is the identifier a term sheet refers to
(``ConventionSet.calendar``), validated with the same pattern.

Business-day conventions are documented on
:class:`engine.bonds.conventions.BusinessDayConvention`. ``UNADJUSTED`` never
consults the calendar, so it needs no coverage.
"""

from __future__ import annotations

import calendar as _gregorian
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from enum import IntEnum, unique
from typing import Never, NoReturn

from engine.bonds.conventions import CALENDAR_ID_PATTERN, BusinessDayConvention
from engine.common.exceptions import CalendarError, ValidationIssue
from engine.common.validation import (
    IssueCollector,
    check_identifier,
    check_instance,
    check_plain_date,
)

_ONE_DAY = timedelta(days=1)


def _unhandled_convention(convention: Never) -> NoReturn:
    raise CalendarError([ValidationIssue("convention", f"{convention!r} has no adjustment rule")])


@unique
class Weekday(IntEnum):
    """ISO 8601 weekday numbers, matching ``date.isoweekday()``."""

    MONDAY = 1
    TUESDAY = 2
    WEDNESDAY = 3
    THURSDAY = 4
    FRIDAY = 5
    SATURDAY = 6
    SUNDAY = 7


@dataclass(frozen=True, slots=True, kw_only=True)
class BusinessCalendar:
    calendar_id: str
    weekend_days: frozenset[Weekday]
    holidays: frozenset[date]
    valid_from: date
    valid_until: date

    def __post_init__(self) -> None:
        issues = IssueCollector(CalendarError)
        check_identifier(
            self.calendar_id,
            CALENDAR_ID_PATTERN,
            "an upper-case identifier (A-Z, 0-9, '_'; max 32 chars), e.g. 'WEEKENDS_ONLY'",
            "calendar_id",
            issues,
        )
        weekend = self._check_weekend(issues)
        from_ok = check_plain_date(self.valid_from, "valid_from", issues)
        until_ok = check_plain_date(self.valid_until, "valid_until", issues)
        window_ok = from_ok and until_ok
        if window_ok and self.valid_until < self.valid_from:
            issues.add(
                "valid_until",
                f"must not be before valid_from ({self.valid_from.isoformat()}), "
                f"got {self.valid_until.isoformat()}",
            )
            window_ok = False
        holidays = self._check_holidays(issues, window_ok)
        issues.raise_if_any()
        object.__setattr__(self, "weekend_days", weekend)
        object.__setattr__(self, "holidays", holidays)

    def _check_weekend(self, issues: IssueCollector) -> frozenset[Weekday]:
        raw: object = self.weekend_days
        if isinstance(raw, (str, bytes)) or not isinstance(raw, Iterable):
            issues.add("weekend_days", "must be a collection of Weekday values")
            return frozenset()
        values = list(raw)
        if not all(isinstance(day, Weekday) for day in values):
            issues.add("weekend_days", "must contain only Weekday values")
            return frozenset()
        weekend = frozenset(values)
        if len(weekend) == len(Weekday):
            issues.add("weekend_days", "cannot contain all seven days (no business days)")
        return weekend

    def _check_holidays(self, issues: IssueCollector, window_ok: bool) -> frozenset[date]:
        raw: object = self.holidays
        if isinstance(raw, (str, bytes)) or not isinstance(raw, Iterable):
            issues.add("holidays", "must be a collection of dates (it may be empty)")
            return frozenset()
        values = list(raw)
        for i, value in enumerate(values):
            if not check_plain_date(value, f"holidays[{i}]", issues):
                continue
            if window_ok and not self.valid_from <= value <= self.valid_until:
                issues.add(
                    f"holidays[{i}]",
                    f"{value.isoformat()} is outside the calendar's coverage "
                    f"{self.valid_from.isoformat()} to {self.valid_until.isoformat()}",
                )
        return frozenset(values)

    # ----------------------------------------------------------------- queries

    def covers(self, day: date) -> bool:
        return self.valid_from <= day <= self.valid_until

    def is_weekend(self, day: date) -> bool:
        """Weekends follow from ``weekend_days`` alone, so this works for any date."""
        return Weekday(self._checked(day).isoweekday()) in self.weekend_days

    def is_holiday(self, day: date) -> bool:
        """Holidays are known only inside the coverage window; outside it this raises."""
        return self._covered(day) in self.holidays

    def is_business_day(self, day: date) -> bool:
        """A weekend day is never a business day, even outside coverage. A weekday
        outside coverage raises, because whether it is a holiday is unknown."""
        return not (self.is_weekend(day) or self.is_holiday(day))

    def next_business_day(self, day: date) -> date:
        """The first business day strictly after ``day``."""
        return self._roll(self._covered(day), forward=True, include_start=False)

    def previous_business_day(self, day: date) -> date:
        """The last business day strictly before ``day``."""
        return self._roll(self._covered(day), forward=False, include_start=False)

    def adjust(self, day: date, convention: BusinessDayConvention) -> date:
        """Move ``day`` to a business day according to ``convention``."""
        issues = IssueCollector(CalendarError)
        check_plain_date(day, "date", issues)
        check_instance(convention, BusinessDayConvention, "convention", issues)
        issues.raise_if_any()
        match convention:
            case BusinessDayConvention.UNADJUSTED:
                return day
            case BusinessDayConvention.FOLLOWING:
                return self._roll(self._covered(day), forward=True, include_start=True)
            case BusinessDayConvention.PRECEDING:
                return self._roll(self._covered(day), forward=False, include_start=True)
            case BusinessDayConvention.MODIFIED_FOLLOWING:
                return self._modified(self._covered(day), forward=True)
            case BusinessDayConvention.MODIFIED_PRECEDING:
                return self._modified(self._covered(day), forward=False)
            case unhandled:
                _unhandled_convention(unhandled)

    # ----------------------------------------------------------------- internals

    def _checked(self, day: date) -> date:
        issues = IssueCollector(CalendarError)
        check_plain_date(day, "date", issues)
        issues.raise_if_any()
        return day

    def _covered(self, day: date) -> date:
        issues = IssueCollector(CalendarError)
        if check_plain_date(day, "date", issues) and not self.covers(day):
            issues.add(
                "date",
                f"{day.isoformat()} is outside calendar {self.calendar_id}'s coverage "
                f"{self.valid_from.isoformat()} to {self.valid_until.isoformat()}; "
                "its holidays there are unknown",
            )
        issues.raise_if_any()
        return day

    def _modified(self, day: date, *, forward: bool) -> date:
        """Search in ``forward`` direction but only within ``day``'s month, else go back.

        Bounding the first search at the month boundary means a modified
        convention never looks at the neighbouring month.
        """
        if forward:
            boundary = date(day.year, day.month, _gregorian.monthrange(day.year, day.month)[1])
        else:
            boundary = date(day.year, day.month, 1)
        found = self._search(day, forward=forward, include_start=True, stop=boundary)
        if found is not None:
            return found
        return self._search_or_raise(day, forward=not forward, include_start=True)

    def _roll(self, day: date, *, forward: bool, include_start: bool) -> date:
        return self._search_or_raise(day, forward=forward, include_start=include_start)

    def _search_or_raise(self, day: date, *, forward: bool, include_start: bool) -> date:
        found = self._search(day, forward=forward, include_start=include_start, stop=None)
        if found is None:  # pragma: no cover - _search raises at the date-range edge instead
            raise self._edge_error(day, forward=forward)
        return found

    def _search(
        self, day: date, *, forward: bool, include_start: bool, stop: date | None
    ) -> date | None:
        """The first business day from ``day`` towards ``stop`` (inclusive).

        Returns None if ``stop`` is reached without one. Meeting a weekday outside
        coverage raises (its holiday status is unknown), and so does running off
        the representable date range.
        """
        candidate = day
        if include_start and self.is_business_day(candidate):
            return candidate
        while candidate != stop:
            if candidate == (date.max if forward else date.min):
                raise self._edge_error(day, forward=forward)
            candidate = candidate + _ONE_DAY if forward else candidate - _ONE_DAY
            if self.is_business_day(candidate):
                return candidate
        return None

    def _edge_error(self, day: date, *, forward: bool) -> CalendarError:
        return CalendarError(
            [
                ValidationIssue(
                    "date",
                    f"no business day {'after' if forward else 'before'} "
                    f"{day.isoformat()} within the representable date range",
                )
            ]
        )
