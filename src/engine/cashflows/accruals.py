"""Accrued interest at a settlement date.

Methodology (approved)
----------------------
For a coupon bond, find the coupon period whose **unadjusted contractual**
accrual period contains the settlement date (``accrual_start <= settlement <
accrual_end``). Then::

    accrued = principal x coupon_rate x day_count_fraction(accrual_start, settlement)

with the bond's day-count convention. ACT/ACT ICMA uses the period's reference
periods from the schedule, so a long stub accrues across its notional periods.
The same formula applies to regular and stub periods. For a stub it reaches the
stub coupon at the period end. For a regular period it equals
``coupon x elapsed / period length`` under ACT/ACT ICMA; under the other
conventions it follows the day count and need not reach the fixed coupon
exactly (for example 179/360 against 1/2 for a Bond Basis half-year ending
29 February). Payment-date adjustment never changes the accrual period.

A zero-coupon bond has no coupon and therefore zero accrued interest.

Settlement policy boundary
--------------------------
Settlement must satisfy ``issue_date <= settlement < maturity_date`` and, if a
valuation date is given, ``settlement >= valuation_date``.

No coupon-entitlement convention is defined yet (no ex-coupon or record dates,
and no rule for settlement on a payment date). Whether the buyer receives a
coupon is therefore undecided whenever settlement falls **on or between** a
coupon's contractual date and its adjusted payment date (both ends included).
That covers settlement on a coupon date, on a payment date, and in the gap a
business-day adjustment opens between them. Such a settlement raises
:class:`SettlementError` instead of choosing a side. Settlement on the issue
date is not affected (no coupon is paid there) and accrues zero.

Amounts keep the engine's full precision; nothing is rounded to currency units.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction

from engine.bonds.conventions import DayCountConvention
from engine.bonds.models import Bond, validate_bond_id, validate_currency
from engine.cashflows.generator import check_schedule_matches_bond, scaled_amount
from engine.cashflows.models import check_positive_int
from engine.common.exceptions import CashFlowError, SettlementError, ValidationIssue
from engine.common.precision import financial_context
from engine.common.validation import (
    IssueCollector,
    check_instance,
    check_plain_date,
    check_policy_decimal,
)
from engine.schedules.day_count import year_fraction_exact
from engine.schedules.generator import CouponSchedule, PeriodType, SchedulePeriod


@dataclass(frozen=True, slots=True, kw_only=True)
class AccruedInterest:
    """Accrued interest at ``settlement_date`` and how it was obtained.

    Two shapes are valid, and construction rejects anything else:

    * coupon bond: all period fields set, ``accrual_start <= settlement_date <
      accrual_end``, and ``amount`` and ``year_fraction`` both zero (settlement
      on the issue date) or both positive;
    * zero-coupon bond: all period fields ``None`` and both numbers zero.
    """

    bond_id: str
    currency: str
    settlement_date: date
    amount: Decimal
    year_fraction: Decimal
    period_number: int | None = None
    period_type: PeriodType | None = None
    accrual_start: date | None = None
    accrual_end: date | None = None
    day_count: DayCountConvention | None = None

    def __post_init__(self) -> None:
        issues = IssueCollector(CashFlowError)
        validate_bond_id(self.bond_id, issues)
        validate_currency(self.currency, issues)
        settlement_ok = check_plain_date(self.settlement_date, "settlement_date", issues)
        amount = _non_negative(self.amount, "amount", issues)
        fraction = _non_negative(self.year_fraction, "year_fraction", issues)
        if amount is not None and fraction is not None and (amount == 0) != (fraction == 0):
            issues.add("amount", "must be zero exactly when year_fraction is zero")
        period_values = [getattr(self, name) for name in _PERIOD_FIELDS]
        if all(value is None for value in period_values):
            if amount or fraction:
                issues.add("amount", "must be zero without an accrual period (zero-coupon bond)")
        else:
            self._check_period(issues, settlement_ok)
        issues.raise_if_any()

    def _check_period(self, issues: IssueCollector, settlement_ok: bool) -> None:
        check_positive_int(self.period_number, "period_number", issues)
        check_instance(self.period_type, PeriodType, "period_type", issues)
        check_instance(self.day_count, DayCountConvention, "day_count", issues)
        start_ok = check_plain_date(self.accrual_start, "accrual_start", issues)
        end_ok = check_plain_date(self.accrual_end, "accrual_end", issues)
        start, end, settlement = self.accrual_start, self.accrual_end, self.settlement_date
        if not (start_ok and end_ok and isinstance(start, date) and isinstance(end, date)):
            return
        if end <= start:
            issues.add("accrual_end", "must be after accrual_start")
        elif settlement_ok and not start <= settlement < end:
            issues.add(
                "settlement_date",
                f"{settlement.isoformat()} is not inside the accrual period "
                f"{start.isoformat()} to {end.isoformat()}",
            )


_PERIOD_FIELDS = ("period_number", "period_type", "accrual_start", "accrual_end", "day_count")


def _non_negative(value: object, field: str, issues: IssueCollector) -> Decimal | None:
    number = check_policy_decimal(value, field, issues)
    if number is not None and number < 0:
        issues.add(field, f"must not be negative, got {number}")
        return None
    return number


def accrued_interest(
    bond: Bond,
    schedule: CouponSchedule,
    settlement_date: date,
    *,
    valuation_date: date | None = None,
) -> AccruedInterest:
    """Accrued interest of ``bond`` at ``settlement_date`` (see module doc)."""
    check_schedule_matches_bond(bond, schedule, SettlementError)
    terms = bond.term_sheet
    _check_settlement(settlement_date, valuation_date, terms.issue_date, terms.maturity_date)
    if terms.coupon_rate is None:
        return AccruedInterest(
            bond_id=bond.bond_id,
            currency=terms.currency,
            settlement_date=settlement_date,
            amount=Decimal(0),
            year_fraction=Decimal(0),
        )
    _check_entitlement_is_defined(schedule.periods, settlement_date)
    period = _period_containing(schedule.periods, settlement_date)
    fraction = year_fraction_exact(
        terms.conventions.day_count,
        period.accrual_start,
        settlement_date,
        frequency=terms.coupon_frequency,
        reference_periods=period.reference_periods,
    )
    return AccruedInterest(
        bond_id=bond.bond_id,
        currency=terms.currency,
        settlement_date=settlement_date,
        amount=scaled_amount(terms.principal, terms.coupon_rate, fraction),
        year_fraction=_to_decimal(fraction),
        period_number=period.number,
        period_type=period.period_type,
        accrual_start=period.accrual_start,
        accrual_end=period.accrual_end,
        day_count=terms.conventions.day_count,
    )


def _check_settlement(settlement: object, valuation: object, issue: date, maturity: date) -> None:
    issues = IssueCollector(SettlementError)
    settlement_ok = check_plain_date(settlement, "settlement_date", issues)
    valuation_ok = valuation is None or check_plain_date(valuation, "valuation_date", issues)
    issues.raise_if_any()
    if not settlement_ok or not isinstance(settlement, date):  # pragma: no cover
        raise AssertionError("unreachable: raise_if_any() raised above")
    if settlement < issue:
        issues.add(
            "settlement_date",
            f"{settlement.isoformat()} is before the issue date {issue.isoformat()}",
        )
    if settlement >= maturity:
        issues.add(
            "settlement_date",
            f"{settlement.isoformat()} is on or after the contractual maturity "
            f"{maturity.isoformat()}; the bond has no remaining accrual period",
        )
    if valuation_ok and isinstance(valuation, date) and settlement < valuation:
        issues.add(
            "settlement_date",
            f"{settlement.isoformat()} is before the valuation date {valuation.isoformat()}",
        )
    issues.raise_if_any()


def _check_entitlement_is_defined(periods: tuple[SchedulePeriod, ...], settlement: date) -> None:
    for period in periods:
        low, high = sorted((period.accrual_end, period.payment_date))
        if low <= settlement <= high:
            raise SettlementError(
                [
                    ValidationIssue(
                        "settlement_date",
                        f"{settlement.isoformat()} is on or between coupon {period.number}'s "
                        f"contractual date {period.accrual_end.isoformat()} and its payment date "
                        f"{period.payment_date.isoformat()}. Whether the buyer receives that "
                        "coupon needs a coupon-entitlement (settlement) convention, which "
                        "is not defined",
                    )
                ]
            )


def _period_containing(periods: tuple[SchedulePeriod, ...], settlement: date) -> SchedulePeriod:
    for period in periods:
        if period.accrual_start <= settlement < period.accrual_end:
            return period
    raise AssertionError(  # pragma: no cover - periods tile [issue, maturity), checked above
        f"no accrual period contains {settlement.isoformat()}"
    )


def _to_decimal(fraction: Fraction) -> Decimal:
    with financial_context():
        return Decimal(fraction.numerator) / Decimal(fraction.denominator)
