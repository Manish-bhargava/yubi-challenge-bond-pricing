"""Midpoint (arc) price elasticity of demand from two supplied observations.

Formula (approved)::

    e = ((Q2 - Q1) / ((Q1 + Q2) / 2)) / ((P2 - P1) / ((P1 + P2) / 2))
      = ((Q2 - Q1) x (P1 + P2)) / ((P2 - P1) x (Q1 + Q2))

The second form is evaluated (fewer rounding steps). Swapping the two points
negates both factors of the numerator's difference and of the denominator's
difference exactly, and addition is commutative, so the result is identical in
either order.

The two observations must be for the same instrument, on the same price basis
and in the same quantity unit; equal prices are rejected because the
elasticity is undefined. The result is labelled ``OBSERVED`` only when both
inputs are observed, otherwise ``ASSUMED``: no assumed input can make an
observed result.
"""

from __future__ import annotations

from dataclasses import dataclass

from engine.common.exceptions import DemandError
from engine.common.precision import financial_context
from engine.common.validation import IssueCollector, check_instance
from engine.demand.models import (
    DemandObservation,
    Elasticity,
    PriceBasis,
    Provenance,
    QuantityUnit,
)


@dataclass(frozen=True, slots=True)
class ArcElasticity:
    """Midpoint elasticity between two observations, in the order they were given."""

    instrument_id: str
    price_basis: PriceBasis
    quantity_unit: QuantityUnit
    first: DemandObservation
    second: DemandObservation
    elasticity: Elasticity


def arc_elasticity(first: DemandObservation, second: DemandObservation) -> ArcElasticity:
    issues = IssueCollector(DemandError)
    check_instance(first, DemandObservation, "first", issues)
    check_instance(second, DemandObservation, "second", issues)
    issues.raise_if_any()
    if first.instrument_id != second.instrument_id:
        issues.add(
            "second.instrument_id",
            f"{second.instrument_id} differs from {first.instrument_id}; "
            "observations of different instruments are never combined",
        )
    if first.price_basis is not second.price_basis:
        issues.add(
            "second.price_basis",
            f"{second.price_basis.name} differs from {first.price_basis.name}; "
            "price bases are never mixed",
        )
    if first.quantity_unit is not second.quantity_unit:
        issues.add(
            "second.quantity_unit",
            f"{second.quantity_unit.name} differs from {first.quantity_unit.name}",
        )
    if first.price == second.price:
        issues.add(
            "second.price",
            f"equals the first price {first.price}; elasticity is undefined without a price change",
        )
    issues.raise_if_any()
    with financial_context():
        numerator = (second.quantity - first.quantity) * (first.price + second.price)
        denominator = (second.price - first.price) * (first.quantity + second.quantity)
        value = numerator / denominator
    observed = first.provenance is Provenance.OBSERVED and second.provenance is Provenance.OBSERVED
    provenance = Provenance.OBSERVED if observed else Provenance.ASSUMED
    return ArcElasticity(
        instrument_id=first.instrument_id,
        price_basis=first.price_basis,
        quantity_unit=first.quantity_unit,
        first=first,
        second=second,
        elasticity=Elasticity.of(value, provenance),
    )
