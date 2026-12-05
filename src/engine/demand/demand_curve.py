"""Parametric demand curves with explicitly supplied (assumed) parameters.

Both models implement :class:`DemandCurve`. Their parameters are never
estimated from data; they are supplied by the caller and labelled ``ASSUMED``.
Evaluating a model at a price gives a ``MODEL_ESTIMATED`` :class:`DemandPoint`.

===========================  =====================  ==========================
Model                        Quantity ``Q(P)``      Point elasticity
===========================  =====================  ==========================
:class:`LinearDemand`        ``a - b P``            ``-b P / Q(P)``
:class:`ConstantElasticity`  ``A P ^ e``            ``e`` (at every price)
===========================  =====================  ==========================

* ``P`` must be strictly positive.
* Linear: ``a`` and ``b`` may have either sign (``b < 0`` is upward sloping),
  but ``Q(P)`` must be strictly positive at every price evaluated. A zero or
  negative quantity raises :class:`DemandError`; it is never clamped.
* Constant elasticity: scale ``A > 0``; ``e`` may have either sign.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, runtime_checkable

from engine.bonds.models import validate_bond_id
from engine.common.exceptions import DemandError, ValidationIssue
from engine.common.precision import financial_context
from engine.common.validation import (
    IssueCollector,
    check_instance,
    check_policy_decimal,
    check_positive_decimal,
)
from engine.demand.models import Elasticity, PriceBasis, Provenance, QuantityUnit


@runtime_checkable
class DemandCurve(Protocol):
    """A demand model: quantity and point elasticity as functions of price."""

    @property
    def instrument_id(self) -> str: ...

    @property
    def price_basis(self) -> PriceBasis: ...

    @property
    def quantity_unit(self) -> QuantityUnit: ...

    @property
    def parameter_provenance(self) -> Provenance: ...

    def quantity(self, price: Decimal) -> Decimal: ...

    def elasticity(self, price: Decimal) -> Decimal: ...


@dataclass(frozen=True, slots=True)
class DemandPoint:
    """A demand model evaluated at one price."""

    price: Decimal
    quantity: Decimal
    elasticity: Elasticity


def _check_price(price: object) -> Decimal:
    issues = IssueCollector(DemandError)
    value = check_positive_decimal(price, "price", issues)
    issues.raise_if_any()
    if value is None:  # pragma: no cover - raise_if_any raised already
        raise AssertionError("unreachable: an invalid price was not reported")
    return value


def _check_common(
    instrument_id: object, basis: object, unit: object, issues: IssueCollector
) -> None:
    validate_bond_id(instrument_id, issues, field="instrument_id")
    check_instance(basis, PriceBasis, "price_basis", issues)
    check_instance(unit, QuantityUnit, "quantity_unit", issues)


@dataclass(frozen=True, slots=True, kw_only=True)
class LinearDemand:
    """``Q(P) = intercept - slope x P``. Parameters are assumed, never estimated."""

    instrument_id: str
    intercept: Decimal
    slope: Decimal
    price_basis: PriceBasis
    quantity_unit: QuantityUnit

    def __post_init__(self) -> None:
        issues = IssueCollector(DemandError)
        _check_common(self.instrument_id, self.price_basis, self.quantity_unit, issues)
        check_policy_decimal(self.intercept, "intercept", issues)
        check_policy_decimal(self.slope, "slope", issues)
        issues.raise_if_any()

    @property
    def parameter_provenance(self) -> Provenance:
        return Provenance.ASSUMED

    def quantity(self, price: Decimal) -> Decimal:
        value = _check_price(price)
        with financial_context():
            result = self.intercept - self.slope * value
        if result <= 0:
            raise DemandError(
                [
                    ValidationIssue(
                        "price",
                        f"linear demand gives quantity {result} at price {value}; "
                        "quantity must be strictly positive and is never clamped",
                    )
                ]
            )
        return result

    def elasticity(self, price: Decimal) -> Decimal:
        quantity = self.quantity(price)
        with financial_context():
            return -self.slope * price / quantity


@dataclass(frozen=True, slots=True, kw_only=True)
class ConstantElasticityDemand:
    """``Q(P) = scale x P ^ elasticity_parameter``. Parameters are assumed."""

    instrument_id: str
    scale: Decimal
    elasticity_parameter: Decimal
    price_basis: PriceBasis
    quantity_unit: QuantityUnit

    def __post_init__(self) -> None:
        issues = IssueCollector(DemandError)
        _check_common(self.instrument_id, self.price_basis, self.quantity_unit, issues)
        check_positive_decimal(self.scale, "scale", issues)
        check_policy_decimal(self.elasticity_parameter, "elasticity_parameter", issues)
        issues.raise_if_any()

    @property
    def parameter_provenance(self) -> Provenance:
        return Provenance.ASSUMED

    def quantity(self, price: Decimal) -> Decimal:
        value = _check_price(price)
        with financial_context():
            return self.scale * value**self.elasticity_parameter

    def elasticity(self, price: Decimal) -> Decimal:
        _check_price(price)
        return self.elasticity_parameter


def evaluate(curve: DemandCurve, price: Decimal) -> DemandPoint:
    """Quantity and point elasticity of ``curve`` at ``price``, labelled MODEL_ESTIMATED."""
    if not isinstance(curve, DemandCurve):
        raise DemandError([ValidationIssue("curve", "must implement DemandCurve")])
    quantity = curve.quantity(price)
    value = curve.elasticity(price)
    return DemandPoint(price, quantity, Elasticity.of(value, Provenance.MODEL_ESTIMATED))
