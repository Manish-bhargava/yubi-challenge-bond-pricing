"""One evaluation: price every valid item with the batch engine, then run optional demand.

* Pricing goes only through :func:`~engine.batch.price_batch`, so every price is
  exactly what :func:`~engine.pricing.price_bond` gives for that item. Items are
  reported in input order with their input index.
* Demand runs only for priced items that asked for it, after pricing, and can
  never change or remove a price. Its outcome is one of:

  ``not_run``  ``not_requested`` (no demand block) or ``pricing_failed`` (no price
               to analyse);
  ``failed``   the demand inputs are invalid (stage ``demand_input``) or the
               engine rejected the analysis (stage ``demand``);
  ``ok``       the analysis, with the engine's provenance labels.

* Status: ``ok`` when every item is priced and no requested demand analysis
  failed; ``partial`` otherwise (results are still complete for every item).

Only engine errors (:class:`~engine.common.exceptions.BondForgeError`) become
recorded failures; anything else is a programming error and propagates.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from application.demand_service import DemandAnalysis, DemandRequest, run_demand
from application.evaluation_schema import EvaluationInput, InputItem, StageFailure
from engine.batch import BatchItemResult, price_batch
from engine.common.exceptions import BondForgeError
from engine.market_data import MarketDataSnapshot
from engine.pricing import BondPrice

NOT_REQUESTED: Final = "not_requested"
PRICING_FAILED: Final = "pricing_failed"


@dataclass(frozen=True, slots=True)
class DemandOutcome:
    status: str  # "ok" | "failed" | "not_run"
    reason: str | None = None
    failure: StageFailure | None = None
    analysis: DemandAnalysis | None = None


@dataclass(frozen=True, slots=True)
class ItemOutcome:
    index: int
    bond_id: str | None
    price: BondPrice | None
    failure: StageFailure | None
    demand: DemandOutcome


@dataclass(frozen=True, slots=True)
class Evaluation:
    snapshot: MarketDataSnapshot
    items: tuple[ItemOutcome, ...]

    @property
    def status(self) -> str:
        complete = all(item.price is not None for item in self.items)
        return "ok" if complete and not self.count_demand("failed") else "partial"

    @property
    def priced(self) -> int:
        return sum(1 for item in self.items if item.price is not None)

    def count_demand(self, status: str, reason: str | None = None) -> int:
        return sum(
            1
            for item in self.items
            if item.demand.status == status and (reason is None or item.demand.reason == reason)
        )


def evaluate(document: EvaluationInput) -> Evaluation:
    """Price and analyse every item of a validated document."""
    priceable = [item for item in document.items if item.batch_item is not None]
    priced: Mapping[int, BatchItemResult] = {}
    if priceable:
        batch = price_batch(
            [item.batch_item for item in priceable],  # type: ignore[misc]
            document.snapshot,
            document.calendars,
        )
        priced = {item.index: result for item, result in zip(priceable, batch.items, strict=True)}
    outcomes = tuple(_outcome(item, priced.get(item.index)) for item in document.items)
    return Evaluation(document.snapshot, outcomes)


def _outcome(item: InputItem, result: BatchItemResult | None) -> ItemOutcome:
    failure = item.failure
    if result is not None and result.failure is not None:
        failure = StageFailure("pricing", result.failure)
    price = result.price if result is not None else None
    return ItemOutcome(item.index, item.bond_id, price, failure, _demand(item, price))


def _demand(item: InputItem, price: BondPrice | None) -> DemandOutcome:
    if not item.demand_requested:
        return DemandOutcome("not_run", reason=NOT_REQUESTED)
    if isinstance(item.demand, StageFailure):
        return DemandOutcome("failed", failure=item.demand)
    if price is None or not isinstance(item.demand, DemandRequest):
        return DemandOutcome("not_run", reason=PRICING_FAILED)
    try:
        analysis = run_demand(item.demand, price)
    except BondForgeError as error:
        return DemandOutcome("failed", failure=StageFailure.of("demand", error))
    return DemandOutcome("ok", analysis=analysis)
