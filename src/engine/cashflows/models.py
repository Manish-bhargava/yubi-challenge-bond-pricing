"""Immutable cash-flow records, collections and currency-safe aggregation.

A :class:`CashFlow` is one contractual payment: a coupon or the principal
redemption. It keeps two kinds of dates apart:

* contractual (unadjusted) dates: ``contractual_date`` (the coupon date or the
  contractual maturity) and, for coupons, ``accrual_start`` / ``accrual_end``;
* ``payment_date``: the date cash moves, after business-day adjustment.

Amounts are positive ``Decimal`` values at the engine's full working precision
(34 significant digits). They are **not** rounded to currency units: no
rounding rule is defined for this project, so rounding is left to the
presentation boundary (``engine.common.precision.round_for_output``).

Aggregation never adds amounts in different currencies: there is no conversion
mechanism, so a mixed-currency collection is rejected.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum, unique

from engine.bonds.conventions import DayCountConvention
from engine.bonds.models import validate_bond_id, validate_currency
from engine.common.exceptions import CashFlowError
from engine.common.precision import financial_context
from engine.common.validation import (
    IssueCollector,
    check_instance,
    check_plain_date,
    check_positive_decimal,
)
from engine.schedules.generator import PeriodType


@unique
class CashFlowType(Enum):
    """What a payment is. On a shared payment date, coupons sort before redemption."""

    COUPON = "COUPON"
    REDEMPTION = "REDEMPTION"


_TYPE_ORDER = {CashFlowType.COUPON: 0, CashFlowType.REDEMPTION: 1}
_COUPON_ONLY = ("accrual_start", "accrual_end", "period_number", "period_type")
_COUPON_TERMS = ("coupon_rate", "day_count")


@dataclass(frozen=True, slots=True, kw_only=True)
class CashFlow:
    """One contractual payment.

    Coupon-only fields (``accrual_start``, ``accrual_end``, ``period_number``,
    ``period_type``, ``coupon_rate``, ``day_count``) are required for a coupon
    and must be ``None`` for a redemption.
    """

    sequence: int
    bond_id: str
    cash_flow_type: CashFlowType
    currency: str
    amount: Decimal
    contractual_date: date
    payment_date: date
    accrual_start: date | None = None
    accrual_end: date | None = None
    period_number: int | None = None
    period_type: PeriodType | None = None
    coupon_rate: Decimal | None = None
    day_count: DayCountConvention | None = None

    def __post_init__(self) -> None:
        issues = IssueCollector(CashFlowError)
        check_positive_int(self.sequence, "sequence", issues)
        validate_bond_id(self.bond_id, issues)
        validate_currency(self.currency, issues)
        check_positive_decimal(self.amount, "amount", issues)
        check_plain_date(self.contractual_date, "contractual_date", issues)
        check_plain_date(self.payment_date, "payment_date", issues)
        if check_instance(self.cash_flow_type, CashFlowType, "cash_flow_type", issues):
            if self.cash_flow_type is CashFlowType.COUPON:
                self._check_coupon(issues)
            else:
                for name in (*_COUPON_ONLY, *_COUPON_TERMS):
                    if getattr(self, name) is not None:
                        issues.add(name, "must be None for a redemption")
        issues.raise_if_any()

    def _check_coupon(self, issues: IssueCollector) -> None:
        start_ok = check_plain_date(self.accrual_start, "accrual_start", issues)
        end_ok = check_plain_date(self.accrual_end, "accrual_end", issues)
        start, end = self.accrual_start, self.accrual_end
        if start_ok and end_ok and isinstance(start, date) and isinstance(end, date):
            if end <= start:
                issues.add("accrual_end", "must be after accrual_start")
            if end != self.contractual_date:
                issues.add(
                    "contractual_date", "must equal accrual_end (the contractual coupon date)"
                )
        check_positive_int(self.period_number, "period_number", issues)
        check_instance(self.period_type, PeriodType, "period_type", issues)
        check_positive_decimal(self.coupon_rate, "coupon_rate", issues)
        check_instance(self.day_count, DayCountConvention, "day_count", issues)

    @property
    def sort_key(self) -> tuple[date, int, int]:
        """Payment date, then type (coupon before redemption), then sequence."""
        return (self.payment_date, _TYPE_ORDER[self.cash_flow_type], self.sequence)


@dataclass(frozen=True, slots=True)
class CashFlowTotals:
    """Totals of a single-currency collection. ``currency`` is None only when empty."""

    currency: str | None
    count: int
    coupons: Decimal
    redemption: Decimal

    @property
    def total(self) -> Decimal:
        with financial_context():
            return self.coupons + self.redemption


@dataclass(frozen=True, slots=True, kw_only=True)
class BondCashFlows:
    """All contractual cash flows of one bond, in payment order.

    Invariants (checked on construction):

    * every flow has this bond's id and currency;
    * ``sequence`` runs 1, 2, ... in order, and the order is by
      :attr:`CashFlow.sort_key`;
    * exactly one redemption, the last flow, on ``redemption_payment_date``
      with ``contractual_date == maturity_date``;
    * coupon payment dates strictly increase (Phase 4 rejects collisions; a
      coupon and the redemption may share the final payment date);
    * consecutive coupons are contiguous in accrual time.
    """

    bond_id: str
    currency: str
    maturity_date: date
    redemption_payment_date: date
    cash_flows: tuple[CashFlow, ...] = field(default=())

    def __post_init__(self) -> None:
        issues = IssueCollector(CashFlowError)
        validate_bond_id(self.bond_id, issues)
        validate_currency(self.currency, issues)
        check_plain_date(self.maturity_date, "maturity_date", issues)
        check_plain_date(self.redemption_payment_date, "redemption_payment_date", issues)
        if not isinstance(self.cash_flows, tuple) or not all(
            isinstance(flow, CashFlow) for flow in self.cash_flows
        ):
            issues.add("cash_flows", "must be a tuple of CashFlow")
        elif not self.cash_flows:
            issues.add("cash_flows", "must contain at least the redemption")
        issues.raise_if_any()
        self._check_flows(issues)
        issues.raise_if_any()

    def _check_flows(self, issues: IssueCollector) -> None:
        flows = self.cash_flows
        for i, flow in enumerate(flows):
            if flow.bond_id != self.bond_id:
                issues.add(f"cash_flows[{i}].bond_id", f"must be {self.bond_id}")
            if flow.currency != self.currency:
                issues.add(f"cash_flows[{i}].currency", f"must be {self.currency}")
            if flow.sequence != i + 1:
                issues.add(f"cash_flows[{i}].sequence", f"must be {i + 1}")
        if [flow.sort_key for flow in flows] != sorted(flow.sort_key for flow in flows):
            issues.add("cash_flows", "must be ordered by payment date, then type")
        redemptions = [
            i for i, f in enumerate(flows) if f.cash_flow_type is CashFlowType.REDEMPTION
        ]
        if redemptions != [len(flows) - 1]:
            issues.add("cash_flows", "must contain exactly one redemption, as the last flow")
        else:
            last = flows[-1]
            if last.payment_date != self.redemption_payment_date:
                issues.add("cash_flows[-1].payment_date", "must be redemption_payment_date")
            if last.contractual_date != self.maturity_date:
                issues.add("cash_flows[-1].contractual_date", "must be maturity_date")
        coupons = self.coupons
        for left, right in itertools.pairwise(coupons):
            if right.payment_date <= left.payment_date:
                issues.add(
                    f"cash_flows[{right.sequence - 1}].payment_date",
                    "coupon payment dates must strictly increase (collisions are not merged)",
                )
            if right.accrual_start != left.accrual_end:
                issues.add(
                    f"cash_flows[{right.sequence - 1}].accrual_start",
                    "must equal the previous coupon's accrual_end",
                )

    @property
    def coupons(self) -> tuple[CashFlow, ...]:
        return tuple(f for f in self.cash_flows if f.cash_flow_type is CashFlowType.COUPON)

    @property
    def redemption(self) -> CashFlow:
        return self.cash_flows[-1]

    def totals(self) -> CashFlowTotals:
        return aggregate(self.cash_flows)

    def amounts_by_payment_date(self) -> tuple[tuple[date, Decimal], ...]:
        return amounts_by_payment_date(self.cash_flows)


# --------------------------------------------------------------------------- aggregation


def aggregate(flows: Iterable[CashFlow]) -> CashFlowTotals:
    """Sum coupons and redemptions of a single-currency collection.

    Flows may come from several bonds. An empty collection gives zero totals
    and ``currency=None``. Mixed currencies raise :class:`CashFlowError`.
    """
    items = _single_currency(flows)
    with financial_context():
        coupons = sum(
            (f.amount for f in items if f.cash_flow_type is CashFlowType.COUPON), Decimal(0)
        )
        redemption = sum(
            (f.amount for f in items if f.cash_flow_type is CashFlowType.REDEMPTION), Decimal(0)
        )
    return CashFlowTotals(
        currency=items[0].currency if items else None,
        count=len(items),
        coupons=coupons,
        redemption=redemption,
    )


def amounts_by_payment_date(flows: Iterable[CashFlow]) -> tuple[tuple[date, Decimal], ...]:
    """Total amount per payment date, in date order (single currency only).

    The individual records are not changed or merged; this is a summary view.
    """
    items = _single_currency(flows)
    totals: dict[date, Decimal] = {}
    with financial_context():
        for flow in items:
            totals[flow.payment_date] = totals.get(flow.payment_date, Decimal(0)) + flow.amount
    return tuple(sorted(totals.items()))


def _single_currency(flows: Iterable[CashFlow]) -> tuple[CashFlow, ...]:
    issues = IssueCollector(CashFlowError)
    if isinstance(flows, (str, bytes)) or not isinstance(flows, Iterable):
        issues.add("cash_flows", "must be an iterable of CashFlow")
        issues.raise_if_any()
    items = tuple(flows)
    for i, flow in enumerate(items):
        check_instance(flow, CashFlow, f"cash_flows[{i}]", issues)
    issues.raise_if_any()
    currencies = sorted({flow.currency for flow in items})
    if len(currencies) > 1:
        issues.add(
            "currency",
            f"cannot aggregate different currencies {', '.join(currencies)} "
            "(no conversion is defined)",
        )
    issues.raise_if_any()
    return items


def check_positive_int(value: object, name: str, issues: IssueCollector) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        issues.add(name, f"must be a positive integer, got {value!r}")
