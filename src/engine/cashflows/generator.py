"""Contractual cash flows from a bond and its Phase 4 coupon schedule.

Coupon amounts (approved rules)
-------------------------------
* Regular period::

      coupon = principal x coupon_rate / frequency

  The day-count fraction of the period is not used: a regular coupon does not
  change because, for example, a 30/360 Bond Basis half-year counts 179 days.
* Stub period (short or long, initial or final)::

      coupon = principal x coupon_rate x day_count_fraction(accrual_start, accrual_end)

  using the bond's day-count convention; ACT/ACT ICMA uses the period's
  reference periods from the schedule (never an ACT/365 approximation).

Redemption
----------
``principal x redemption_percent / 100`` (``redemption_percent`` 100 means par),
paid on the schedule's adjusted ``redemption_payment_date``. Its contractual
date stays the contractual maturity, which may be earlier or later than the
payment date because of business-day adjustment.

Zero-coupon bonds get only the redemption; no zero-valued coupons are created.

Precision
---------
Each amount is computed from exact inputs with a single division in the
engine's decimal context (34 significant digits, ROUND_HALF_EVEN). Day-count
fractions are used in exact rational form, so a stub is not rounded twice.
Amounts are not rounded to currency units (no such rule is defined). A result
outside the decimal range raises ``NumericPolicyError`` from the shared
decimal context; nothing is clamped.

The schedule is passed in, not regenerated, so a schedule built once can be
reused for cash flows and for accrued interest.
"""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

from engine.bonds.models import Bond
from engine.cashflows.models import BondCashFlows, CashFlow, CashFlowType
from engine.common.exceptions import CashFlowError, DomainValidationError, ValidationIssue
from engine.common.precision import financial_context
from engine.common.validation import IssueCollector, check_instance
from engine.schedules.day_count import year_fraction_exact
from engine.schedules.generator import CouponSchedule, PeriodType, SchedulePeriod


def generate_cash_flows(bond: Bond, schedule: CouponSchedule) -> BondCashFlows:
    """All contractual cash flows of ``bond``, using its already generated ``schedule``."""
    check_schedule_matches_bond(bond, schedule, CashFlowError)
    terms = bond.term_sheet
    flows: list[CashFlow] = []
    for period in schedule.periods:
        flows.append(
            CashFlow(
                sequence=len(flows) + 1,
                bond_id=bond.bond_id,
                cash_flow_type=CashFlowType.COUPON,
                currency=terms.currency,
                amount=coupon_amount(bond, period),
                contractual_date=period.accrual_end,
                payment_date=period.payment_date,
                accrual_start=period.accrual_start,
                accrual_end=period.accrual_end,
                period_number=period.number,
                period_type=period.period_type,
                coupon_rate=terms.coupon_rate,
                day_count=terms.conventions.day_count,
            )
        )
    flows.append(
        CashFlow(
            sequence=len(flows) + 1,
            bond_id=bond.bond_id,
            cash_flow_type=CashFlowType.REDEMPTION,
            currency=terms.currency,
            amount=redemption_amount(bond),
            contractual_date=terms.maturity_date,
            payment_date=schedule.redemption_payment_date,
        )
    )
    return BondCashFlows(
        bond_id=bond.bond_id,
        currency=terms.currency,
        maturity_date=terms.maturity_date,
        redemption_payment_date=schedule.redemption_payment_date,
        cash_flows=tuple(flows),
    )


def coupon_amount(bond: Bond, period: SchedulePeriod) -> Decimal:
    """Contractual coupon of one schedule period (regular or stub rule, see module doc)."""
    issues = IssueCollector(CashFlowError)
    check_instance(bond, Bond, "bond", issues)
    check_instance(period, SchedulePeriod, "period", issues)
    issues.raise_if_any()
    terms = bond.term_sheet
    rate, frequency = terms.coupon_rate, terms.coupon_frequency
    if rate is None or frequency is None:
        raise CashFlowError(
            [ValidationIssue("bond", f"{bond.bond_id} is a zero-coupon bond; it has no coupons")]
        )
    if period.period_type is PeriodType.REGULAR:
        fraction = Fraction(1, int(frequency))
    else:
        fraction = year_fraction_exact(
            terms.conventions.day_count,
            period.accrual_start,
            period.accrual_end,
            frequency=frequency,
            reference_periods=period.reference_periods,
        )
    return scaled_amount(terms.principal, rate, fraction)


def redemption_amount(bond: Bond) -> Decimal:
    """``principal x redemption_percent / 100``."""
    issues = IssueCollector(CashFlowError)
    check_instance(bond, Bond, "bond", issues)
    issues.raise_if_any()
    terms = bond.term_sheet
    return scaled_amount(terms.principal, terms.redemption_percent, Fraction(1, 100))


def scaled_amount(principal: Decimal, rate: Decimal, fraction: Fraction) -> Decimal:
    """``principal x rate x fraction`` with one division (exact until then)."""
    with financial_context():
        return principal * rate * Decimal(fraction.numerator) / Decimal(fraction.denominator)


def check_schedule_matches_bond(
    bond: Bond, schedule: CouponSchedule, error_type: type[DomainValidationError]
) -> None:
    """Reject a schedule that was not generated for ``bond``'s terms."""
    issues = IssueCollector(error_type)
    bond_ok = check_instance(bond, Bond, "bond", issues)
    schedule_ok = check_instance(schedule, CouponSchedule, "schedule", issues)
    issues.raise_if_any()
    if not (bond_ok and schedule_ok):  # pragma: no cover - raise_if_any() raised above
        raise AssertionError("unreachable")
    terms = bond.term_sheet
    expected: dict[str, object] = {
        "bond_id": bond.bond_id,
        "issue_date": terms.issue_date,
        "maturity_date": terms.maturity_date,
        "frequency": terms.coupon_frequency,
        "business_day_convention": terms.conventions.business_day_convention,
        "calendar_id": terms.conventions.calendar,
    }
    for name, value in expected.items():
        actual = getattr(schedule, name)
        if actual != value:
            issues.add(
                f"schedule.{name}",
                f"is {actual!r} but the bond has {value!r}; the schedule was not generated "
                "for this bond",
            )
    issues.raise_if_any()
