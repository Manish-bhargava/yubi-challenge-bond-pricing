"""Link a Phase 6 bond price to the demand-price basis.

Demand analysis never computes prices: it takes the clean price per 100 face
from a :class:`~engine.pricing.BondPrice` that the pricing engine produced.
This is the only module in ``engine.demand`` that imports from pricing, and
pricing never imports from demand.
"""

from __future__ import annotations

from decimal import Decimal

from engine.common.exceptions import DemandError, ValidationIssue
from engine.demand.models import PriceBasis
from engine.pricing.valuation import BondPrice


def demand_price(price: BondPrice, basis: PriceBasis) -> Decimal:
    """The price of ``price`` on ``basis`` (only clean per 100 face is supported)."""
    if not isinstance(price, BondPrice):
        raise DemandError([ValidationIssue("price", "must be a BondPrice")])
    if basis is not PriceBasis.CLEAN_PRICE_PER_100:
        raise DemandError([ValidationIssue("basis", f"unsupported price basis {basis!r}")])
    if price.clean_price_per_100 <= 0:
        raise DemandError(
            [
                ValidationIssue(
                    "price.clean_price_per_100",
                    f"{price.clean_price_per_100} is not positive; demand elasticity needs "
                    "a positive price",
                )
            ]
        )
    return price.clean_price_per_100
