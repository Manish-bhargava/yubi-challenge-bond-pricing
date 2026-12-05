"""Curve-based bond valuation: dirty price, accrued interest and clean price.

Method (approved)
-----------------
Given a bond, its schedule, a market-data snapshot, an explicitly named curve
in that snapshot and a settlement date:

1. Accrued interest comes from :func:`engine.cashflows.accrued_interest` with
   the snapshot's valuation date. That enforces every Phase 5 settlement rule
   unchanged (issue <= settlement < maturity, settlement >= valuation date,
   and no settlement on or between a coupon's contractual and payment dates).
2. Cash flows come from :func:`engine.cashflows.generate_cash_flows`. A flow
   is included when its adjusted payment date is after the settlement date.
3. Each included flow is discounted from its payment date to the settlement
   date::

       discount_factor_i = DF(payment_i) / DF(settlement)
       present_value_i   = amount_i x discount_factor_i

   where ``DF`` comes from the curve (see ``engine.pricing.discounting``).
   ``DF(settlement)`` is 1 when settlement is the valuation date.
4. ``dirty = sum(present_value_i)``, ``clean = dirty - accrued``.

Prices are given in currency units and per 100 of face value
(``x_per_100 = x * 100 / principal`` for dirty and accrued; the clean price
per 100 is ``dirty_per_100 - accrued_per_100``), so ``clean = dirty -
accrued`` holds exactly in both units. Nothing is rounded to currency units.

The curve must be in the bond's currency. Its valuation date always equals the
snapshot's (the snapshot enforces this). The result records the snapshot id and
fingerprint, so a price can be traced to the exact market data used.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from engine.bonds.models import Bond
from engine.cashflows.accruals import accrued_interest
from engine.cashflows.generator import generate_cash_flows
from engine.cashflows.models import CashFlow
from engine.common.exceptions import PricingError
from engine.common.precision import financial_context
from engine.common.validation import (
    IssueCollector,
    check_instance,
    check_policy_decimal,
    check_positive_decimal,
)
from engine.market_data.curves import YieldCurve
from engine.market_data.snapshots import MarketDataSnapshot
from engine.pricing.discounting import DiscountCurve
from engine.schedules.generator import CouponSchedule

_HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class CashFlowValuation:
    """One future cash flow, its discount factor to settlement and its present value."""

    cash_flow: CashFlow
    discount_factor: Decimal
    present_value: Decimal

    def __post_init__(self) -> None:
        issues = IssueCollector(PricingError)
        flow_ok = check_instance(self.cash_flow, CashFlow, "cash_flow", issues)
        factor = check_positive_decimal(self.discount_factor, "discount_factor", issues)
        value = check_policy_decimal(self.present_value, "present_value", issues)
        if flow_ok and factor is not None and value is not None:
            with financial_context():
                if value != self.cash_flow.amount * factor:
                    issues.add("present_value", "must equal cash_flow.amount x discount_factor")
        issues.raise_if_any()


@dataclass(frozen=True, slots=True, kw_only=True)
class BondPrice:
    """Result of :func:`price_bond`. Amounts are in ``currency``; ``*_per_100`` per 100 face.

    Invariants checked on construction: ``dirty_price`` is the sum of the
    present values, and ``clean = dirty - accrued`` in both units.
    """

    bond_id: str
    currency: str
    snapshot_id: str
    snapshot_fingerprint: str
    curve_id: str
    valuation_date: date
    settlement_date: date
    settlement_discount_factor: Decimal
    dirty_price: Decimal
    accrued_interest: Decimal
    clean_price: Decimal
    dirty_price_per_100: Decimal
    accrued_interest_per_100: Decimal
    clean_price_per_100: Decimal
    cash_flows: tuple[CashFlowValuation, ...]

    def __post_init__(self) -> None:
        issues = IssueCollector(PricingError)
        if not isinstance(self.cash_flows, tuple) or not all(
            isinstance(item, CashFlowValuation) for item in self.cash_flows
        ):
            issues.add("cash_flows", "must be a tuple of CashFlowValuation")
            issues.raise_if_any()
        with financial_context():
            total = sum((item.present_value for item in self.cash_flows), Decimal(0))
            if total != self.dirty_price:
                issues.add("dirty_price", "must equal the sum of the cash-flow present values")
            if self.clean_price != self.dirty_price - self.accrued_interest:
                issues.add("clean_price", "must equal dirty_price - accrued_interest")
            if self.clean_price_per_100 != self.dirty_price_per_100 - self.accrued_interest_per_100:
                issues.add(
                    "clean_price_per_100",
                    "must equal dirty_price_per_100 - accrued_interest_per_100",
                )
        issues.raise_if_any()


def price_bond(
    bond: Bond,
    schedule: CouponSchedule,
    snapshot: MarketDataSnapshot,
    *,
    curve_id: str,
    settlement_date: date,
) -> BondPrice:
    """Dirty, accrued and clean price of ``bond`` at ``settlement_date`` (see module doc)."""
    return price_bond_using(
        bond,
        schedule,
        snapshot,
        curve_id=curve_id,
        settlement_date=settlement_date,
        discount_curve=DiscountCurve.from_yield_curve,
    )


def price_bond_using(
    bond: Bond,
    schedule: CouponSchedule,
    snapshot: MarketDataSnapshot,
    *,
    curve_id: str,
    settlement_date: date,
    discount_curve: Callable[[YieldCurve], DiscountCurve],
) -> BondPrice:
    """The single pricing path, with the discount-curve construction supplied.

    ``discount_curve`` is called once, at the same step as in :func:`price_bond`
    (after the settlement and currency checks), with the snapshot's curve. It
    must return what :meth:`DiscountCurve.from_yield_curve` returns for that
    curve (or raise what it raises). The batch engine passes a builder that
    builds each curve once per batch; every formula stays here, in one place.
    """
    issues = IssueCollector(PricingError)
    check_instance(snapshot, MarketDataSnapshot, "snapshot", issues)
    check_instance(curve_id, str, "curve_id", issues)
    issues.raise_if_any()
    accrued = accrued_interest(
        bond, schedule, settlement_date, valuation_date=snapshot.valuation_date
    )
    curve = snapshot.curve(curve_id)
    if curve.currency != bond.term_sheet.currency:
        issues.add(
            "curve.currency",
            f"curve {curve_id} is in {curve.currency} but bond {bond.bond_id} is in "
            f"{bond.term_sheet.currency}; currencies are never mixed",
        )
        issues.raise_if_any()
    discount = discount_curve(curve)
    settlement_factor = discount.discount_factor(settlement_date)
    valuations: list[CashFlowValuation] = []
    for flow in generate_cash_flows(bond, schedule).cash_flows:
        if flow.payment_date <= settlement_date:
            continue
        payment_factor = discount.discount_factor(flow.payment_date)
        with financial_context():
            factor = payment_factor / settlement_factor
            valuations.append(CashFlowValuation(flow, factor, flow.amount * factor))
    principal = bond.term_sheet.principal
    with financial_context():
        dirty = sum((item.present_value for item in valuations), Decimal(0))
        dirty_per_100 = dirty * _HUNDRED / principal
        accrued_per_100 = accrued.amount * _HUNDRED / principal
        return BondPrice(
            bond_id=bond.bond_id,
            currency=bond.term_sheet.currency,
            snapshot_id=snapshot.snapshot_id,
            snapshot_fingerprint=snapshot.fingerprint,
            curve_id=curve_id,
            valuation_date=snapshot.valuation_date,
            settlement_date=settlement_date,
            settlement_discount_factor=settlement_factor,
            dirty_price=dirty,
            accrued_interest=accrued.amount,
            clean_price=dirty - accrued.amount,
            dirty_price_per_100=dirty_per_100,
            accrued_interest_per_100=accrued_per_100,
            clean_price_per_100=dirty_per_100 - accrued_per_100,
            cash_flows=tuple(valuations),
        )
