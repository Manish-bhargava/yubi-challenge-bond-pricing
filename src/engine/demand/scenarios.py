"""Price-scenario analysis over a demand curve.

Given a curve, a base price and relative price changes ``c_i``, each scenario
price is ``P_i = P_0 x (1 + c_i)`` and each scenario reports

* ``quantity``            ``Q(P_i)``,
* ``quantity_change``     ``(Q(P_i) - Q(P_0)) / Q(P_0)``,
* ``elasticity``          the curve's point elasticity at ``P_i``.

Every scenario value is labelled ``SCENARIO``: it is a hypothetical model
output, never an observation. Changes must be greater than -1 (positive
prices) and distinct; results keep the order the changes were given in. If any
scenario price gives a non-positive quantity (possible with linear demand),
the whole analysis is rejected with every offending change listed; no
quantity is clamped.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from engine.common.exceptions import DemandError
from engine.common.precision import financial_context
from engine.common.validation import (
    IssueCollector,
    check_policy_decimal,
    check_positive_decimal,
    prefix_issues,
)
from engine.demand.demand_curve import DemandCurve
from engine.demand.models import Elasticity, PriceBasis, Provenance, QuantityUnit

_ONE: Final[Decimal] = Decimal(1)


@dataclass(frozen=True, slots=True)
class ScenarioPoint:
    price_change: Decimal
    price: Decimal
    quantity: Decimal
    quantity_change: Decimal
    elasticity: Elasticity

    def __post_init__(self) -> None:
        issues = IssueCollector(DemandError)
        if not isinstance(self.elasticity, Elasticity) or (
            self.elasticity.provenance is not Provenance.SCENARIO
        ):
            issues.add("elasticity", "must be an Elasticity labelled SCENARIO")
        issues.raise_if_any()

    @property
    def provenance(self) -> Provenance:
        """Always SCENARIO: a scenario value is never an observation."""
        return Provenance.SCENARIO


@dataclass(frozen=True, slots=True)
class ScenarioAnalysis:
    instrument_id: str
    price_basis: PriceBasis
    quantity_unit: QuantityUnit
    base_price: Decimal
    base_quantity: Decimal
    points: tuple[ScenarioPoint, ...]

    def __post_init__(self) -> None:
        issues = IssueCollector(DemandError)
        if not isinstance(self.points, tuple) or not all(
            isinstance(point, ScenarioPoint) for point in self.points
        ):
            issues.add("points", "must be a tuple of ScenarioPoint")
        issues.raise_if_any()

    @property
    def provenance(self) -> Provenance:
        """Always SCENARIO."""
        return Provenance.SCENARIO


def price_scenarios(
    curve: DemandCurve, base_price: Decimal, price_changes: tuple[Decimal, ...]
) -> ScenarioAnalysis:
    issues = IssueCollector(DemandError)
    if not isinstance(curve, DemandCurve):
        issues.add("curve", "must implement DemandCurve")
    base = check_positive_decimal(base_price, "base_price", issues)
    if not isinstance(price_changes, tuple) or not price_changes:
        issues.add("price_changes", "must be a non-empty tuple of Decimal")
        issues.raise_if_any()
    changes: list[Decimal] = []
    for i, raw in enumerate(price_changes):
        change = check_policy_decimal(raw, f"price_changes[{i}]", issues)
        if change is None:
            continue
        if change <= -_ONE:
            issues.add(f"price_changes[{i}]", f"{change} gives a non-positive price")
        elif change in changes:
            issues.add(f"price_changes[{i}]", f"{change} is repeated")
        changes.append(change)
    issues.raise_if_any()
    if base is None:  # pragma: no cover - raise_if_any raised already
        raise AssertionError("unreachable: an invalid base price was not reported")
    try:
        base_quantity = curve.quantity(base)
    except DemandError as error:
        issues.extend(prefix_issues(error.issues, "base_"))
        issues.raise_if_any()
        raise  # pragma: no cover - raise_if_any raised already
    points: list[ScenarioPoint] = []
    for i, change in enumerate(changes):
        with financial_context():
            price = base * (_ONE + change)
        try:
            quantity = curve.quantity(price)
        except DemandError as error:
            issues.extend(prefix_issues(error.issues, f"price_changes[{i}]."))
            continue
        with financial_context():
            quantity_change = (quantity - base_quantity) / base_quantity
        elasticity = Elasticity.of(curve.elasticity(price), Provenance.SCENARIO)
        points.append(ScenarioPoint(change, price, quantity, quantity_change, elasticity))
    issues.raise_if_any()
    return ScenarioAnalysis(
        instrument_id=curve.instrument_id,
        price_basis=curve.price_basis,
        quantity_unit=curve.quantity_unit,
        base_price=base,
        base_quantity=base_quantity,
        points=tuple(points),
    )
