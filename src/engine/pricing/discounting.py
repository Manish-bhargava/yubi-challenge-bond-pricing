"""Discount factors from a validated snapshot curve.

Approved conventions
--------------------
* **Time axis.** ``t(d)`` is the curve's own day-count year fraction from the
  curve valuation date to ``d``. ACT/ACT ICMA is rejected as a curve time
  measure: it needs coupon reference periods, which a curve does not have.
* **Node discount factors.** A discount-factor curve is used as given. A
  zero-rate node with rate ``r`` (converted exactly from its unit to a decimal
  fraction) becomes, by its declared compounding:

  ===================  ==========================
  SIMPLE               ``1 / (1 + r t)``
  ANNUAL ... MONTHLY   ``(1 + r/m) ^ (-m t)``, m = 1, 2, 4, 12
  CONTINUOUS           ``exp(-r t)``
  ===================  ==========================

* **Interpolation: log-linear on discount factors.** Between neighbouring
  nodes ``ln DF`` is linear in ``t`` (a constant forward rate per segment).
  The curve starts at ``DF = 1`` at ``t = 0`` (the valuation date), which is
  the left end of the first segment. On a node date the node's own discount
  factor is returned unchanged.
* **No extrapolation.** A date after the last node raises
  :class:`MissingMarketDataError`. A date before the valuation date raises
  :class:`PricingError`.

Rejected curves: node times that are not strictly increasing and positive
(possible under 30/360, which counts some consecutive days as the same time),
and a SIMPLE rate with ``1 + r t <= 0``.

Precision: the interpolation weight is an exact fraction of day counts;
``ln``, ``exp`` and fractional powers run in the engine's decimal context
(34 significant digits, ROUND_HALF_EVEN), so results are deterministic.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Final, Never, NoReturn

from engine.bonds.conventions import DayCountConvention
from engine.bonds.models import validate_currency
from engine.common.exceptions import MissingMarketDataError, PricingError, ValidationIssue
from engine.common.precision import financial_context
from engine.common.validation import (
    IssueCollector,
    check_instance,
    check_plain_date,
    check_policy_decimal,
)
from engine.market_data.curves import CurveValueType, YieldCurve
from engine.market_data.models import Compounding, check_reference_id, to_decimal_fraction
from engine.schedules.day_count import year_fraction_exact

_PERIODS_PER_YEAR: Final[dict[Compounding, int]] = {
    Compounding.ANNUAL: 1,
    Compounding.SEMI_ANNUAL: 2,
    Compounding.QUARTERLY: 4,
    Compounding.MONTHLY: 12,
}
_ONE: Final[Decimal] = Decimal(1)


def _unhandled_compounding(compounding: Never) -> NoReturn:
    raise PricingError([ValidationIssue("compounding", f"{compounding!r} is not supported")])


@dataclass(frozen=True, slots=True)
class DiscountNode:
    maturity: date
    time: Fraction
    discount_factor: Decimal
    log_discount_factor: Decimal


@dataclass(frozen=True, slots=True)
class DiscountCurve:
    """Discount factors from one snapshot curve. Build it with :meth:`from_yield_curve`."""

    curve_id: str
    currency: str
    valuation_date: date
    day_count: DayCountConvention
    nodes: tuple[DiscountNode, ...]

    def __post_init__(self) -> None:
        """Direct construction must meet the same rules as :meth:`from_yield_curve`."""
        issues = IssueCollector(PricingError)
        check_reference_id(self.curve_id, "curve_id", issues)
        validate_currency(self.currency, issues)
        check_plain_date(self.valuation_date, "valuation_date", issues)
        if check_instance(self.day_count, DayCountConvention, "day_count", issues) and (
            self.day_count is DayCountConvention.ACT_ACT_ICMA
        ):
            issues.add("day_count", "ACT_ACT_ICMA cannot be a curve time measure")
        if (
            not isinstance(self.nodes, tuple)
            or not self.nodes
            or not all(isinstance(node, DiscountNode) for node in self.nodes)
        ):
            issues.add("nodes", "must be a non-empty tuple of DiscountNode")
            issues.raise_if_any()
        previous_time, previous_day = Fraction(0), self.valuation_date
        for i, node in enumerate(self.nodes):
            if not isinstance(node.maturity, date) or not isinstance(node.time, Fraction):
                issues.add(f"nodes[{i}]", "maturity must be a date and time a Fraction")
                continue
            if isinstance(previous_day, date) and node.maturity <= previous_day:
                issues.add(f"nodes[{i}].maturity", "must be after the previous node (or valuation)")
            if node.time <= previous_time:
                issues.add(f"nodes[{i}].time", "must be positive and strictly increasing")
            factor = check_policy_decimal(
                node.discount_factor, f"nodes[{i}].discount_factor", issues
            )
            if factor is not None and factor <= 0:
                issues.add(f"nodes[{i}].discount_factor", "must be positive")
            elif factor is not None:
                with financial_context():
                    if node.log_discount_factor != factor.ln():
                        issues.add(
                            f"nodes[{i}].log_discount_factor", "must equal ln(discount_factor)"
                        )
            previous_time, previous_day = node.time, node.maturity
        issues.raise_if_any()

    @classmethod
    def from_yield_curve(cls, curve: YieldCurve) -> DiscountCurve:
        issues = IssueCollector(PricingError)
        check_instance(curve, YieldCurve, "curve", issues)
        issues.raise_if_any()
        if curve.day_count is DayCountConvention.ACT_ACT_ICMA:
            issues.add(
                "curve.day_count",
                "ACT_ACT_ICMA needs coupon reference periods and cannot be a curve time measure",
            )
            issues.raise_if_any()
        nodes: list[DiscountNode] = []
        previous = Fraction(0)
        for i, node in enumerate(curve.nodes):
            time = year_fraction_exact(curve.day_count, curve.valuation_date, node.maturity)
            if time <= previous:
                issues.add(
                    f"curve.nodes[{i}].maturity",
                    f"{node.maturity.isoformat()} is not later in {curve.day_count.name} time "
                    "than the previous node or the valuation date; log-linear interpolation "
                    "is undefined",
                )
                continue
            previous = time
            factor = _node_discount_factor(
                curve, node.value, time, f"curve.nodes[{i}].value", issues
            )
            if factor is not None:
                with financial_context():
                    nodes.append(DiscountNode(node.maturity, time, factor, factor.ln()))
        issues.raise_if_any()
        return cls(
            curve_id=curve.curve_id,
            currency=curve.currency,
            valuation_date=curve.valuation_date,
            day_count=curve.day_count,
            nodes=tuple(nodes),
        )

    def discount_factor(self, day: date) -> Decimal:
        """Discount factor from the valuation date to ``day``."""
        issues = IssueCollector(PricingError)
        check_plain_date(day, "date", issues)
        issues.raise_if_any()
        if day < self.valuation_date:
            raise PricingError(
                [
                    ValidationIssue(
                        "date",
                        f"{day.isoformat()} is before the curve valuation date "
                        f"{self.valuation_date.isoformat()}",
                    )
                ]
            )
        if day == self.valuation_date:
            return _ONE
        last = self.nodes[-1]
        if day > last.maturity:
            raise MissingMarketDataError(
                "curve point",
                f"{self.curve_id} on {day.isoformat()}: after the last node "
                f"{last.maturity.isoformat()}, and extrapolation is not allowed",
            )
        index = bisect.bisect_left([n.maturity for n in self.nodes], day)
        right = self.nodes[index]
        if right.maturity == day:
            return right.discount_factor
        left_time, left_log = (
            (Fraction(0), Decimal(0))
            if index == 0
            else (self.nodes[index - 1].time, self.nodes[index - 1].log_discount_factor)
        )
        time = year_fraction_exact(self.day_count, self.valuation_date, day)
        weight = (time - left_time) / (right.time - left_time)
        with financial_context():
            log_factor = left_log + (right.log_discount_factor - left_log) * Decimal(
                weight.numerator
            ) / Decimal(weight.denominator)
            return log_factor.exp()


def _node_discount_factor(
    curve: YieldCurve, value: Decimal, time: Fraction, field: str, issues: IssueCollector
) -> Decimal | None:
    if curve.value_type is CurveValueType.DISCOUNT_FACTOR:
        return value
    if curve.unit is None or curve.compounding is None:  # pragma: no cover - curve validation
        raise AssertionError("unreachable: zero-rate curves always have a unit and compounding")
    rate = to_decimal_fraction(value, curve.unit)
    t_num, t_den = Decimal(time.numerator), Decimal(time.denominator)
    with financial_context():
        match curve.compounding:
            case Compounding.SIMPLE:
                denominator = t_den + rate * t_num
                if denominator <= 0:
                    issues.add(field, f"SIMPLE rate {value} gives 1 + r t <= 0 at {time}")
                    return None
                return t_den / denominator
            case (
                Compounding.ANNUAL
                | Compounding.SEMI_ANNUAL
                | Compounding.QUARTERLY
                | (Compounding.MONTHLY)
            ):
                periods = _PERIODS_PER_YEAR[curve.compounding]
                base = _ONE + rate / periods
                return base ** (-(Decimal(periods) * t_num) / t_den)
            case Compounding.CONTINUOUS:
                return (-(rate * t_num) / t_den).exp()
            case unhandled:
                _unhandled_compounding(unhandled)
