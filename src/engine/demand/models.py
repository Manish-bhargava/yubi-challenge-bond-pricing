"""Demand inputs, provenance labels and elasticity classification.

Price elasticity of demand measures how the quantity of a bond that investors
demand responds to the bond's price: ``(dQ/Q) / (dP/P)``. It is an economic
quantity about demand. It is **not** duration or convexity, which measure how
the bond's price responds to its yield; nothing in this package computes or
uses those.

Approved conventions
--------------------
* **Price basis.** Demand prices are clean prices per 100 face value
  (:attr:`PriceBasis.CLEAN_PRICE_PER_100`). The basis is stated on every input,
  and inputs on different bases are never combined.
* **Sign.** Elasticity keeps its sign. Ordinary (downward-sloping) demand has a
  negative elasticity; a positive value is accepted and flagged as an
  upward-sloping relationship.
* **Classification** uses the absolute value, compared exactly with 1:
  ``|e| > 1`` elastic, ``|e| = 1`` unit elastic, ``|e| < 1`` inelastic.
* **Provenance.** Every value says where it comes from:

  ===================  ==================================================
  ``OBSERVED``         supplied demand observations from the market
  ``ASSUMED``          supplied assumptions (synthetic data, model parameters)
  ``MODEL_ESTIMATED``  a demand model evaluated at a price
  ``SCENARIO``         a model evaluated over hypothetical price scenarios
  ===================  ==================================================

  The engine never estimates parameters from data and never turns an
  assumption into an observation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Final

from engine.bonds.models import validate_bond_id
from engine.common.exceptions import DemandError
from engine.common.validation import (
    IssueCollector,
    check_instance,
    check_plain_date,
    check_positive_decimal,
)
from engine.market_data.models import check_reference_id

_ONE: Final[Decimal] = Decimal(1)


class Provenance(Enum):
    """Where a demand value comes from."""

    OBSERVED = "OBSERVED"
    ASSUMED = "ASSUMED"
    MODEL_ESTIMATED = "MODEL_ESTIMATED"
    SCENARIO = "SCENARIO"


#: Provenance labels a supplied observation may carry.
INPUT_PROVENANCE: Final[frozenset[Provenance]] = frozenset(
    {Provenance.OBSERVED, Provenance.ASSUMED}
)


class PriceBasis(Enum):
    """The price that demand responds to. Only clean price per 100 face is supported."""

    CLEAN_PRICE_PER_100 = "CLEAN_PRICE_PER_100"


class QuantityUnit(Enum):
    """What a demand quantity counts."""

    FACE_AMOUNT = "FACE_AMOUNT"  # total face value demanded, in the bond's currency
    UNITS = "UNITS"  # number of bonds demanded


class ElasticityClass(Enum):
    ELASTIC = "ELASTIC"
    UNIT_ELASTIC = "UNIT_ELASTIC"
    INELASTIC = "INELASTIC"


def classify(elasticity: Decimal) -> ElasticityClass:
    """Classify by absolute value, compared exactly with 1 (no tolerance).

    ``copy_abs`` is exact; the built-in ``abs`` would round to the ambient
    context (28 digits by default) and could turn 1.000...01 into 1.
    """
    magnitude = elasticity.copy_abs()
    if magnitude > _ONE:
        return ElasticityClass.ELASTIC
    if magnitude == _ONE:
        return ElasticityClass.UNIT_ELASTIC
    return ElasticityClass.INELASTIC


@dataclass(frozen=True, slots=True)
class Elasticity:
    """A signed elasticity, its classification and its provenance.

    ``classification`` and ``upward_sloping`` are derived from ``value`` and
    checked on construction, so they can never disagree with it.
    """

    value: Decimal
    provenance: Provenance
    classification: ElasticityClass
    upward_sloping: bool

    @classmethod
    def of(cls, value: Decimal, provenance: Provenance) -> Elasticity:
        return cls(value, provenance, classify(value), value > 0)

    def __post_init__(self) -> None:
        issues = IssueCollector(DemandError)
        check_instance(self.provenance, Provenance, "provenance", issues)
        if not isinstance(self.value, Decimal) or not self.value.is_finite():
            issues.add("value", "must be a finite Decimal")
            issues.raise_if_any()
        if self.classification is not classify(self.value):
            issues.add("classification", f"must be {classify(self.value).name} for {self.value}")
        if self.upward_sloping is not (self.value > 0):
            issues.add("upward_sloping", "must be True exactly when the elasticity is positive")
        issues.raise_if_any()


@dataclass(frozen=True, slots=True, kw_only=True)
class DemandObservation:
    """One supplied (price, quantity) demand point for one instrument.

    ``provenance`` must be ``OBSERVED`` (real market demand) or ``ASSUMED``
    (for example synthetic or illustrative data). Price and quantity must be
    strictly positive: elasticity is a ratio of relative changes and is
    undefined at zero.
    """

    instrument_id: str
    price: Decimal
    price_basis: PriceBasis
    quantity: Decimal
    quantity_unit: QuantityUnit
    observation_date: date
    source: str
    provenance: Provenance

    def __post_init__(self) -> None:
        issues = IssueCollector(DemandError)
        validate_bond_id(self.instrument_id, issues, field="instrument_id")
        check_positive_decimal(self.price, "price", issues)
        check_instance(self.price_basis, PriceBasis, "price_basis", issues)
        check_positive_decimal(self.quantity, "quantity", issues)
        check_instance(self.quantity_unit, QuantityUnit, "quantity_unit", issues)
        check_plain_date(self.observation_date, "observation_date", issues)
        check_reference_id(self.source, "source", issues)
        if not isinstance(self.provenance, Provenance) or self.provenance not in INPUT_PROVENANCE:
            issues.add(
                "provenance",
                f"a supplied observation must be OBSERVED or ASSUMED, got {self.provenance!r}",
            )
        issues.raise_if_any()
