"""Day-count year fractions for the conventions named in ``engine.bonds.conventions``.

Every convention is a separate function; :func:`year_fraction` dispatches on
an explicit :class:`DayCountConvention`. Nothing falls back to a default
convention.

Notation: a period runs from ``start`` (inclusive) to ``end`` (exclusive), with
``start <= end``. A same-day period has fraction 0. ``end < start`` is rejected.
``Y``, ``M`` and ``D`` are the year, month and day of a date.

ACT_365_FIXED (ACT/365F, ISDA 2006 s4.16(d))
    fraction = actual days / 365
    Numerator: actual calendar days. Denominator: always 365, leap year or not,
    so a full leap year (366 days) gives 366/365.

ACT_360 (ISDA 2006 s4.16(e))
    fraction = actual days / 360
    Numerator: actual calendar days. Denominator: always 360.

THIRTY_360_BOND_BASIS (30/360 Bond Basis, ISDA 2006 s4.16(f))
    fraction = [360 (Y2 - Y1) + 30 (M2 - M1) + (D2 - D1)] / 360
    D1: if D1 is 31, set D1 = 30.
    D2: if D2 is 31 and D1 (as given) is 30 or 31, set D2 = 30.
    There is NO February end-of-month rule: 28 or 29 February is used as is
    (the US "30/360 SIA" variant, which has one, is a different convention).

THIRTY_E_360 (30E/360 Eurobond Basis, ISDA 2006 s4.16(g))
    Same formula. D1: if 31, set to 30. D2: if 31, set to 30.
    No February rule either.

ACT_ACT_ICMA (ICMA Rule 251)
    For a period inside one regular reference (coupon) period:
        fraction = actual days in the period / (F x actual days in the reference period)
    where F is the coupon frequency (periods per year). A period that spans
    several reference periods (a long stub) is split at the reference-period
    boundaries and the parts are summed:
        fraction = sum_i  days(part_i) / (F x days(reference_period_i))
    Reference periods must be supplied explicitly, because they depend on the
    coupon schedule (see ``engine.schedules.generator``). There is no ACT/365
    or ACT/366 approximation.

Precision
---------
Each fraction is computed exactly as a rational number (``fractions.Fraction``,
integers only, no float) and converted to ``Decimal`` once, by a single
division in the project's financial context: 34 significant digits,
ROUND_HALF_EVEN. Terminating fractions (180/360 = 0.5) are exact; others
(182/365) are rounded once, at the 34th significant digit. ICMA sums are added
exactly before that single conversion, so a long stub is not rounded twice.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Never, NoReturn

from engine.bonds.conventions import CouponFrequency, DayCountConvention
from engine.common.exceptions import DayCountError, ValidationIssue
from engine.common.precision import financial_context
from engine.common.validation import IssueCollector, check_instance, check_plain_date


def _unhandled_convention(convention: Never) -> NoReturn:
    raise DayCountError(
        [ValidationIssue("convention", f"{convention!r} has no day-count implementation")]
    )


@dataclass(frozen=True, slots=True)
class ReferencePeriod:
    """One regular (notional) coupon period, used by ACT/ACT ICMA. Unadjusted dates."""

    start: date
    end: date

    def __post_init__(self) -> None:
        issues = IssueCollector(DayCountError)
        start_ok = check_plain_date(self.start, "start", issues)
        end_ok = check_plain_date(self.end, "end", issues)
        if start_ok and end_ok and self.end <= self.start:
            issues.add(
                "end",
                f"a reference period must end after it starts: "
                f"{self.start.isoformat()} to {self.end.isoformat()}",
            )
        issues.raise_if_any()

    @property
    def days(self) -> int:
        return (self.end - self.start).days


# --------------------------------------------------------------------------- public API


def year_fraction(
    convention: DayCountConvention,
    start: date,
    end: date,
    *,
    frequency: CouponFrequency | None = None,
    reference_periods: Sequence[ReferencePeriod] = (),
) -> Decimal:
    """Year fraction of ``[start, end)`` under ``convention``.

    ``frequency`` and ``reference_periods`` are required for ACT_ACT_ICMA and
    ignored by every other convention, whose fraction depends only on the dates.
    """
    return _to_decimal(
        year_fraction_exact(
            convention, start, end, frequency=frequency, reference_periods=reference_periods
        )
    )


def year_fraction_exact(
    convention: DayCountConvention,
    start: date,
    end: date,
    *,
    frequency: CouponFrequency | None = None,
    reference_periods: Sequence[ReferencePeriod] = (),
) -> Fraction:
    """The same fraction as :func:`year_fraction`, as an exact rational number."""
    issues = IssueCollector(DayCountError)
    convention_ok = check_instance(convention, DayCountConvention, "convention", issues)
    _check_dates(start, end, issues)
    issues.raise_if_any()
    if not convention_ok:  # pragma: no cover - raise_if_any() raised above
        raise AssertionError("unreachable")
    match convention:
        case DayCountConvention.ACT_365_FIXED:
            return Fraction((end - start).days, 365)
        case DayCountConvention.ACT_360:
            return Fraction((end - start).days, 360)
        case DayCountConvention.THIRTY_360_BOND_BASIS:
            return Fraction(_thirty_360_days(start, end, eurobond=False), 360)
        case DayCountConvention.THIRTY_E_360:
            return Fraction(_thirty_360_days(start, end, eurobond=True), 360)
        case DayCountConvention.ACT_ACT_ICMA:
            return _act_act_icma(start, end, frequency, reference_periods)
        case unhandled:
            _unhandled_convention(unhandled)


# --------------------------------------------------------------------------- conventions


def _thirty_360_days(start: date, end: date, *, eurobond: bool) -> int:
    d1, d2 = start.day, end.day
    if eurobond:
        d1 = min(d1, 30)
        d2 = min(d2, 30)
    else:
        if d2 == 31 and d1 >= 30:
            d2 = 30
        d1 = min(d1, 30)
    return 360 * (end.year - start.year) + 30 * (end.month - start.month) + (d2 - d1)


def _act_act_icma(
    start: date,
    end: date,
    frequency: CouponFrequency | None,
    reference_periods: Sequence[ReferencePeriod],
) -> Fraction:
    issues = IssueCollector(DayCountError)
    if frequency is None:
        issues.add("frequency", "is required for ACT_ACT_ICMA (never assumed)")
    else:
        check_instance(frequency, CouponFrequency, "frequency", issues)
    periods = _check_reference_periods(start, end, reference_periods, issues)
    issues.raise_if_any()
    if frequency is None:  # pragma: no cover - raise_if_any() raised above
        raise AssertionError("unreachable")
    total = Fraction(0)
    for period in periods:
        overlap = (min(end, period.end) - max(start, period.start)).days
        if overlap > 0:
            total += Fraction(overlap, int(frequency) * period.days)
    return total


def _check_reference_periods(
    start: date, end: date, periods: Sequence[ReferencePeriod], issues: IssueCollector
) -> tuple[ReferencePeriod, ...]:
    if not isinstance(periods, (tuple, list)) or not periods:
        issues.add(
            "reference_periods",
            "ACT_ACT_ICMA needs at least one reference period covering the accrual period",
        )
        return ()
    bad = [i for i, p in enumerate(periods) if not isinstance(p, ReferencePeriod)]
    for i in bad:
        issues.add(f"reference_periods[{i}]", "must be a ReferencePeriod")
    if bad:
        return ()
    for i, (left, right) in enumerate(itertools.pairwise(periods)):
        if left.end != right.start:
            issues.add(
                f"reference_periods[{i + 1}]",
                f"must start where the previous one ends ({left.end.isoformat()}), "
                f"got {right.start.isoformat()}",
            )
    if periods[0].start > start or periods[-1].end < end:
        issues.add(
            "reference_periods",
            f"must cover the accrual period {start.isoformat()} to {end.isoformat()}, "
            f"they cover {periods[0].start.isoformat()} to {periods[-1].end.isoformat()}",
        )
    return tuple(periods)


# --------------------------------------------------------------------------- helpers


def _check_dates(start: object, end: object, issues: IssueCollector) -> None:
    start_ok = check_plain_date(start, "start", issues)
    end_ok = check_plain_date(end, "end", issues)
    if start_ok and end_ok and end < start:  # type: ignore[operator]
        issues.add(
            "end",
            f"must not be before start ({start.isoformat()}), "  # type: ignore[attr-defined]
            f"got {end.isoformat()}",  # type: ignore[attr-defined]
        )


def _to_decimal(value: Fraction) -> Decimal:
    with financial_context():
        return Decimal(value.numerator) / Decimal(value.denominator)
