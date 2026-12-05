"""Optional demand analysis for one priced bond, using only the Phase 7 engine.

Demand is separate from pricing: it never changes a price, a bond without demand
inputs is simply not analysed, and a demand failure is reported next to the
price, never instead of it (see ``pricing_service``).

Input block (``items[i].demand``)::

    {"price_basis": "CLEAN_PRICE_PER_100", "quantity_unit": "FACE_AMOUNT",
     "observations": [<observation>, <observation>, ...],      # optional, at least 2
     "model": {"type": "LINEAR", "intercept": "...", "slope": "..."},  # optional
     "scenarios": {"price_changes": ["-0.02", "0.01"]}}         # optional, needs model

At least one of ``observations`` and ``model`` is required. The instrument is
the item's bond. What is computed, and where each provenance label comes from:

* arc elasticity for each consecutive pair of observations, in input order
  (:func:`~engine.demand.arc_elasticity`: ``OBSERVED`` only when both
  observations are ``OBSERVED``, otherwise ``ASSUMED``);
* the model evaluated at the engine's clean price per 100 face
  (:func:`~engine.demand.demand_price`, :func:`~engine.demand.evaluate`):
  parameters ``ASSUMED``, the evaluated point ``MODEL_ESTIMATED``;
* scenarios around that same price (:func:`~engine.demand.price_scenarios`):
  ``SCENARIO``.

No label is assigned here: every label in the output is the engine's.
Demand elasticity is not duration or convexity; neither is computed anywhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise
from typing import Final

from engine.common.exceptions import DemandError, DomainValidationError
from engine.common.validation import IssueCollector, check_mapping_keys, parse_enum, prefix_issues
from engine.demand import (
    ArcElasticity,
    ConstantElasticityDemand,
    DemandObservation,
    DemandPoint,
    LinearDemand,
    PriceBasis,
    QuantityUnit,
    ScenarioAnalysis,
    arc_elasticity,
    demand_price,
    evaluate,
    parse_demand_model,
    parse_demand_observation,
    parse_price_changes,
    price_scenarios,
)
from engine.pricing import BondPrice

_REQUIRED: Final = frozenset({"price_basis", "quantity_unit"})
_OPTIONAL: Final = frozenset({"observations", "model", "scenarios"})
_SCENARIO_FIELDS: Final = frozenset({"price_changes"})


@dataclass(frozen=True, slots=True)
class DemandRequest:
    """Validated demand inputs for one bond."""

    price_basis: PriceBasis
    quantity_unit: QuantityUnit
    observations: tuple[DemandObservation, ...]
    model: LinearDemand | ConstantElasticityDemand | None
    price_changes: tuple[Decimal, ...] | None


@dataclass(frozen=True, slots=True)
class DemandAnalysis:
    """What the engine computed for one request (``None`` where not requested)."""

    request: DemandRequest
    arc_elasticities: tuple[ArcElasticity, ...]
    model_point: DemandPoint | None
    scenarios: ScenarioAnalysis | None


def parse_demand_request(raw: object, bond_id: str) -> DemandRequest:
    """Validate one demand block for ``bond_id``; raises :class:`DemandError` with every issue."""
    issues = IssueCollector(DemandError)
    if not isinstance(raw, Mapping):
        issues.add("demand", "must be an object")
        issues.raise_if_any()
    data: Mapping[object, object] = raw  # type: ignore[assignment]
    check_mapping_keys(data, _REQUIRED, _OPTIONAL, issues)
    basis = parse_enum(PriceBasis, data, "price_basis", issues)
    unit = parse_enum(QuantityUnit, data, "quantity_unit", issues)
    if "observations" not in data and "model" not in data:
        issues.add("demand", "needs observations, a model, or both")
    if "scenarios" in data and "model" not in data:
        issues.add("scenarios", "need a model to evaluate")
    if basis is None or unit is None:
        issues.raise_if_any()
    context = {"instrument_id": bond_id, "price_basis": basis, "quantity_unit": unit}
    observations = _observations(data, context, issues)
    model = None
    if "model" in data:
        try:
            model = parse_demand_model(data["model"], **context)  # type: ignore[arg-type]
        except DomainValidationError as error:
            issues.extend(prefix_issues(error.issues, "model."))
    changes = _price_changes(data, issues)
    issues.raise_if_any()
    return DemandRequest(basis, unit, observations, model, changes)  # type: ignore[arg-type]


def run_demand(request: DemandRequest, price: BondPrice) -> DemandAnalysis:
    """Run one request against an engine price. Engine errors propagate to the caller."""
    arcs = []
    for index, (first, second) in enumerate(pairwise(request.observations)):
        try:
            arcs.append(arc_elasticity(first, second))
        except DomainValidationError as error:
            raise DemandError(prefix_issues(error.issues, f"arc_elasticities[{index}].")) from error
    point = scenarios = None
    if request.model is not None:
        base = demand_price(price, request.price_basis)
        point = evaluate(request.model, base)
        if request.price_changes is not None:
            scenarios = price_scenarios(request.model, base, request.price_changes)
    return DemandAnalysis(request, tuple(arcs), point, scenarios)


def _observations(
    data: Mapping[object, object], context: Mapping[str, object], issues: IssueCollector
) -> tuple[DemandObservation, ...]:
    if "observations" not in data:
        return ()
    raw = data["observations"]
    if not isinstance(raw, list) or len(raw) < 2:
        issues.add("observations", "must be a list of at least two observations")
        return ()
    parsed = []
    for index, item in enumerate(raw):
        try:
            parsed.append(parse_demand_observation(item, **context))  # type: ignore[arg-type]
        except DomainValidationError as error:
            issues.extend(prefix_issues(error.issues, f"observations[{index}]."))
    return tuple(parsed)


def _price_changes(
    data: Mapping[object, object], issues: IssueCollector
) -> tuple[Decimal, ...] | None:
    if "scenarios" not in data:
        return None
    raw = data["scenarios"]
    if not isinstance(raw, Mapping):
        issues.add("scenarios", "must be an object with price_changes")
        return None
    check_mapping_keys(raw, _SCENARIO_FIELDS, (), issues, prefix="scenarios.")
    if "price_changes" not in raw:
        return None
    try:
        return parse_price_changes(raw["price_changes"])
    except DomainValidationError as error:
        issues.extend(prefix_issues(error.issues, "scenarios."))
        return None
