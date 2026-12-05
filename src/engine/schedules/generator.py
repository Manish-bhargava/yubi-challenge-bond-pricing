"""Coupon schedule generation from a validated :class:`Bond`.

The output is a :class:`CouponSchedule`: an immutable, validated tuple of
:class:`SchedulePeriod` values. It contains dates only. Coupon amounts,
accrued interest and pricing belong to later phases.

Dates
-----
* ``accrual_start`` / ``accrual_end`` are the **unadjusted contractual**
  dates. They are never overwritten by adjusted dates.
* ``payment_date`` is ``accrual_end`` moved by the bond's business-day
  convention on the supplied calendar. It says when cash moves; it never
  changes the contractual accrual period, which accrued interest uses.
* ``reference_periods`` are the regular (notional) coupon periods that overlap
  the accrual period, for ACT/ACT ICMA. A regular period is its own reference
  period; a stub refers to the notional period(s) it falls in.

Roll rule (no drift)
--------------------
Every schedule date is computed from one anchor date as ``anchor +/- k x
(12 / frequency)`` months, never by stepping from the previous date. A day
that does not exist in the target month becomes that month's last day (31
January + 1 month = 28 or 29 February, and + 2 months = 31 March, not 28 March).

End-of-month rule (``end_of_month``)
    If True and the anchor is the last day of its month, every date is the last
    day of its month (30 April -> 31 October). If False, the anchor's day number
    is kept (30 April -> 30 October). It only matters when the anchor is a month
    end before the 31st.

Stubs (``stub``)
    * SHORT_INITIAL / LONG_INITIAL: dates roll backward from maturity; the
      irregular remainder is at the start. SHORT keeps it as its own short
      period; LONG merges it into the following regular period.
    * SHORT_FINAL / LONG_FINAL: dates roll forward from issue; the remainder is
      at the end, kept short or merged into the preceding regular period.
    If the dates divide into whole regular periods, no stub is created.

No guessing
-----------
The bond model does not yet carry a stub rule or an end-of-month flag. The
generator therefore takes them as explicit arguments, and requires one only
when its absence would change the result:

* with no ``stub``, the dates must form whole regular periods, rolling from
  maturity or from issue. If they do not, or if different readings give
  different schedules, :class:`ScheduleError` asks for a stub;
* with no ``end_of_month``, both settings are tried; if they give different
  schedules, :class:`ScheduleError` asks for an explicit choice.

Zero-coupon bonds get no coupon periods, only the adjusted redemption date.
"""

from __future__ import annotations

import calendar as _gregorian
import itertools
from dataclasses import dataclass, field
from datetime import date
from enum import Enum, unique
from typing import Final

from engine.bonds.conventions import BusinessDayConvention, CouponFrequency
from engine.bonds.models import Bond
from engine.common.exceptions import ScheduleError, ValidationIssue
from engine.common.validation import IssueCollector, check_instance, check_plain_date
from engine.schedules.calendars import BusinessCalendar
from engine.schedules.day_count import ReferencePeriod

MONTHS_PER_YEAR: Final[int] = 12


@unique
class StubConvention(Enum):
    """Where an irregular period goes and whether it stays short or is merged (long)."""

    SHORT_INITIAL = "SHORT_INITIAL"
    LONG_INITIAL = "LONG_INITIAL"
    SHORT_FINAL = "SHORT_FINAL"
    LONG_FINAL = "LONG_FINAL"

    @property
    def is_initial(self) -> bool:
        return self in (StubConvention.SHORT_INITIAL, StubConvention.LONG_INITIAL)

    @property
    def is_long(self) -> bool:
        return self in (StubConvention.LONG_INITIAL, StubConvention.LONG_FINAL)


@unique
class PeriodType(Enum):
    REGULAR = "REGULAR"
    SHORT_INITIAL = "SHORT_INITIAL"
    LONG_INITIAL = "LONG_INITIAL"
    SHORT_FINAL = "SHORT_FINAL"
    LONG_FINAL = "LONG_FINAL"


@dataclass(frozen=True, slots=True)
class SchedulePeriod:
    number: int
    accrual_start: date
    accrual_end: date
    payment_date: date
    period_type: PeriodType
    reference_periods: tuple[ReferencePeriod, ...]

    def __post_init__(self) -> None:
        issues = IssueCollector(ScheduleError)
        if isinstance(self.number, bool) or not isinstance(self.number, int) or self.number < 1:
            issues.add("number", f"must be a positive int, got {self.number!r}")
        dates_ok = all(
            check_plain_date(getattr(self, name), name, issues)
            for name in ("accrual_start", "accrual_end", "payment_date")
        )
        if dates_ok and self.accrual_end <= self.accrual_start:
            issues.add("accrual_end", "must be after accrual_start")
        check_instance(self.period_type, PeriodType, "period_type", issues)
        refs = self.reference_periods
        if (
            not isinstance(refs, tuple)
            or not refs
            or not all(isinstance(r, ReferencePeriod) for r in refs)
        ):
            issues.add("reference_periods", "must be a non-empty tuple of ReferencePeriod")
        elif dates_ok and (
            refs[0].start > self.accrual_start
            or refs[-1].end < self.accrual_end
            or any(a.end != b.start for a, b in itertools.pairwise(refs))
        ):
            issues.add("reference_periods", "must be contiguous and cover the accrual period")
        issues.raise_if_any()


@dataclass(frozen=True, slots=True, kw_only=True)
class CouponSchedule:
    """A validated schedule. ``periods`` is empty for a zero-coupon bond.

    ``stub`` is the stub rule that shaped the schedule (None if every period is
    regular). ``end_of_month`` is the rule used, or None if it made no
    difference to any date.
    """

    bond_id: str
    issue_date: date
    maturity_date: date
    frequency: CouponFrequency | None
    business_day_convention: BusinessDayConvention
    calendar_id: str
    stub: StubConvention | None
    end_of_month: bool | None
    redemption_payment_date: date
    periods: tuple[SchedulePeriod, ...] = field(default=())

    def __post_init__(self) -> None:
        issues = IssueCollector(ScheduleError)
        if not isinstance(self.periods, tuple) or not all(
            isinstance(p, SchedulePeriod) for p in self.periods
        ):
            issues.add("periods", "must be a tuple of SchedulePeriod")
            issues.raise_if_any()
        if self.frequency is None:
            if self.periods:
                issues.add("periods", "a schedule without a coupon frequency has no periods")
        elif not self.periods:
            issues.add("periods", "a coupon schedule needs at least one period")
        else:
            self._check_periods(issues)
        issues.raise_if_any()

    def _check_periods(self, issues: IssueCollector) -> None:
        first, last = self.periods[0], self.periods[-1]
        if first.accrual_start != self.issue_date:
            issues.add("periods", "the first period must start on the issue date")
        if last.accrual_end != self.maturity_date:
            issues.add("periods", "the last period must end on the maturity date")
        if last.payment_date != self.redemption_payment_date:
            issues.add("redemption_payment_date", "must equal the last coupon payment date")
        for i, (left, right) in enumerate(zip(self.periods, self.periods[1:], strict=False)):
            if right.number != left.number + 1:
                issues.add(f"periods[{i + 1}].number", "periods must be numbered 1, 2, 3, ...")
            if right.accrual_start != left.accrual_end:
                issues.add(f"periods[{i + 1}]", "periods must be contiguous")
            if right.payment_date <= left.payment_date:
                issues.add(
                    f"periods[{i + 1}].payment_date",
                    f"{right.payment_date.isoformat()} is not after the previous payment date "
                    f"{left.payment_date.isoformat()}: business-day adjustment made two "
                    "payments coincide or cross. Payments are not merged silently; choose "
                    "another stub rule or business-day convention",
                )
        if first.number != 1:
            issues.add("periods[0].number", "periods must be numbered from 1")


# --------------------------------------------------------------------------- generation


def generate_schedule(
    bond: Bond,
    calendar: BusinessCalendar,
    *,
    stub: StubConvention | None = None,
    end_of_month: bool | None = None,
) -> CouponSchedule:
    """Generate the coupon schedule of ``bond`` on ``calendar``.

    ``calendar.calendar_id`` must equal the bond's calendar reference. ``stub``
    and ``end_of_month`` are needed only when the dates require them (see the
    module docstring); for a zero-coupon bond they must be omitted.
    """
    issues = IssueCollector(ScheduleError)
    bond_ok = check_instance(bond, Bond, "bond", issues)
    calendar_ok = check_instance(calendar, BusinessCalendar, "calendar", issues)
    if stub is not None:
        check_instance(stub, StubConvention, "stub", issues)
    if end_of_month is not None and not isinstance(end_of_month, bool):
        issues.add("end_of_month", f"must be True, False or None, got {end_of_month!r}")
    if bond_ok and calendar_ok:
        expected = bond.term_sheet.conventions.calendar
        if calendar.calendar_id != expected:
            issues.add(
                "calendar",
                f"the bond refers to calendar {expected!r}, got {calendar.calendar_id!r}",
            )
        if bond.is_zero_coupon:
            for name, value in (("stub", stub), ("end_of_month", end_of_month)):
                if value is not None:
                    issues.add(name, "does not apply to a zero-coupon bond (no coupon periods)")
    issues.raise_if_any()

    terms = bond.term_sheet
    convention = terms.conventions.business_day_convention
    redemption = calendar.adjust(terms.maturity_date, convention)
    common = {
        "bond_id": bond.bond_id,
        "issue_date": terms.issue_date,
        "maturity_date": terms.maturity_date,
        "business_day_convention": convention,
        "calendar_id": calendar.calendar_id,
        "redemption_payment_date": redemption,
    }
    if terms.coupon_frequency is None:
        return CouponSchedule(frequency=None, stub=None, end_of_month=None, **common)  # type: ignore[arg-type]

    frequency = terms.coupon_frequency
    plan = _resolve_plan(terms.issue_date, terms.maturity_date, frequency, stub, end_of_month)
    periods = tuple(
        SchedulePeriod(
            number=i,
            accrual_start=draft.start,
            accrual_end=draft.end,
            payment_date=calendar.adjust(draft.end, convention),
            period_type=draft.period_type,
            reference_periods=draft.references,
        )
        for i, draft in enumerate(plan.periods, start=1)
    )
    return CouponSchedule(
        frequency=frequency,
        stub=plan.stub,
        end_of_month=plan.end_of_month,
        periods=periods,
        **common,  # type: ignore[arg-type]
    )


# --------------------------------------------------------------------------- planning


@dataclass(frozen=True, slots=True)
class _DraftPeriod:
    start: date
    end: date
    period_type: PeriodType
    references: tuple[ReferencePeriod, ...]


@dataclass(frozen=True, slots=True)
class _Plan:
    periods: tuple[_DraftPeriod, ...]
    stub: StubConvention | None
    end_of_month: bool | None


def _resolve_plan(
    issue: date,
    maturity: date,
    frequency: CouponFrequency,
    stub: StubConvention | None,
    end_of_month: bool | None,
) -> _Plan:
    months = MONTHS_PER_YEAR // int(frequency)
    eom_options = (False, True) if end_of_month is None else (end_of_month,)
    if stub is None:
        return _resolve_regular(issue, maturity, months, eom_options, end_of_month)
    outcomes: list[tuple[_DraftPeriod, ...] | ScheduleError] = []
    for eom in eom_options:
        try:
            outcomes.append(_build(issue, maturity, months, stub, eom))
        except ScheduleError as exc:
            outcomes.append(exc)
    # Errors compare by their issues, so "both settings fail the same way" is not a conflict.
    keys = {o.issues if isinstance(o, ScheduleError) else o for o in outcomes}
    if len(keys) > 1:
        raise _needs("end_of_month", _eom_message(issue, maturity, stub.name))
    result = outcomes[0]
    if isinstance(result, ScheduleError):
        raise result
    applied = stub if any(p.period_type is not PeriodType.REGULAR for p in result) else None
    return _Plan(result, applied, end_of_month)


def _resolve_regular(
    issue: date,
    maturity: date,
    months: int,
    eom_options: tuple[bool, ...],
    end_of_month: bool | None,
) -> _Plan:
    regular: dict[tuple[bool, bool], tuple[_DraftPeriod, ...]] = {}
    for backward in (True, False):
        for eom in eom_options:
            dates = _regular_dates(issue, maturity, months, eom, backward=backward)
            if dates is not None:
                regular[(backward, eom)] = tuple(
                    _DraftPeriod(a, b, PeriodType.REGULAR, (ReferencePeriod(a, b),))
                    for a, b in itertools.pairwise(dates)
                )
    if not regular:
        raise _needs(
            "stub",
            f"{issue.isoformat()} to {maturity.isoformat()} is not a whole number of "
            f"{months}-month periods; an explicit stub rule is required "
            f"({', '.join(s.name for s in StubConvention)})",
        )
    if len(set(regular.values())) > 1:
        eom_matters = (
            len({regular[k] for k in regular if k[0]}) > 1
            or len({regular[k] for k in regular if not k[0]}) > 1
        )
        if eom_matters:
            raise _needs("end_of_month", _eom_message(issue, maturity, "a regular schedule"))
        # Unreachable: with one shared end-of-month rule, two whole-period readings
        # that both fit must use the same day number, hence the same dates.
        raise _needs(  # pragma: no cover
            "stub", "rolling from issue and from maturity give different schedules"
        )
    return _Plan(next(iter(regular.values())), None, end_of_month)


def _regular_dates(
    issue: date, maturity: date, months: int, eom: bool, *, backward: bool
) -> tuple[date, ...] | None:
    """Whole-period dates from issue to maturity, or None if they do not fit exactly."""
    anchor, target = (maturity, issue) if backward else (issue, maturity)
    step = -months if backward else months
    dates = [anchor]
    k = 1
    while True:
        rolled = _roll(anchor, k * step, eom)
        if rolled is None:
            return None
        if (rolled <= target) if backward else (rolled >= target):
            if rolled != target:
                return None
            dates.append(rolled)
            break
        dates.append(rolled)
        k += 1
    return tuple(reversed(dates)) if backward else tuple(dates)


def _build(
    issue: date, maturity: date, months: int, stub: StubConvention, eom: bool
) -> tuple[_DraftPeriod, ...]:
    backward = stub.is_initial
    anchor, target = (maturity, issue) if backward else (issue, maturity)
    step = -months if backward else months
    grid = [anchor]
    k = 1
    while True:
        rolled = _roll(anchor, k * step, eom)
        if rolled is None:
            raise ScheduleError(
                [ValidationIssue("stub", "the schedule extends outside the supported date range")]
            )
        grid.append(rolled)
        if (rolled <= target) if backward else (rolled >= target):
            break
        k += 1
    if backward:
        grid.reverse()  # grid[0] <= issue < grid[1] < ... < grid[-1] == maturity
    # Forward: grid[0] == issue < ... < grid[-2] < maturity <= grid[-1]
    if grid[0] == issue and grid[-1] == maturity:
        return tuple(
            _DraftPeriod(a, b, PeriodType.REGULAR, (ReferencePeriod(a, b),))
            for a, b in itertools.pairwise(grid)
        )
    references = tuple(ReferencePeriod(a, b) for a, b in itertools.pairwise(grid))
    boundaries = [issue, *grid[1:]] if backward else [*grid[:-1], maturity]
    if stub.is_long:
        if len(boundaries) < 3:
            raise ScheduleError(
                [
                    ValidationIssue(
                        "stub",
                        f"{stub.name} needs at least one regular period to merge the stub "
                        f"into, but {issue.isoformat()} to {maturity.isoformat()} is shorter "
                        f"than one {months}-month period; use a short stub",
                    )
                ]
            )
        del boundaries[1 if backward else -2]
    stub_type = PeriodType[stub.name]
    stub_index = 0 if backward else len(boundaries) - 2
    periods = []
    for i, (a, b) in enumerate(itertools.pairwise(boundaries)):
        period_type = stub_type if i == stub_index else PeriodType.REGULAR
        refs = tuple(r for r in references if r.start < b and r.end > a)
        periods.append(_DraftPeriod(a, b, period_type, refs))
    return tuple(periods)


# --------------------------------------------------------------------------- dates


def _is_month_end(day: date) -> bool:
    return day.day == _gregorian.monthrange(day.year, day.month)[1]


def _roll(anchor: date, months: int, end_of_month: bool) -> date | None:
    """``anchor`` moved by whole months; None if outside 0001-01 to 9999-12."""
    index = anchor.year * MONTHS_PER_YEAR + (anchor.month - 1) + months
    year, month0 = divmod(index, MONTHS_PER_YEAR)
    if not 1 <= year <= 9999:
        return None
    last = _gregorian.monthrange(year, month0 + 1)[1]
    day = last if end_of_month and _is_month_end(anchor) else min(anchor.day, last)
    return date(year, month0 + 1, day)


def _needs(field_name: str, message: str) -> ScheduleError:
    return ScheduleError([ValidationIssue(field_name, message)])


def _eom_message(issue: date, maturity: date, what: str) -> str:
    return (
        f"the end-of-month rule changes {what} for {issue.isoformat()} to "
        f"{maturity.isoformat()}; pass end_of_month=True or False explicitly"
    )
