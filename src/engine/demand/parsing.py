"""Parse untrusted demand inputs (for example decoded JSON) into Phase 7 models.

Parsing only converts raw values; every demand rule lives in the models and is
reused, never restated. Numbers go through the central precision policy, so
floats, NaN and malformed numerals are rejected. Unknown keys are rejected.

The instrument, the price basis and the quantity unit are passed in by the
caller rather than read from each record: one demand input describes one
instrument on one basis and in one unit, so they are stated once by the caller
and can never differ between records.

Observation (all keys required)::

    {"price": "99.50", "quantity": "5000000", "observation_date": "2024-01-10",
     "source": "SYNTHETIC", "provenance": "ASSUMED"}

``provenance`` is ``OBSERVED`` or ``ASSUMED`` (the model rejects anything else).

Model (``type`` plus that model's parameters, all required)::

    {"type": "LINEAR", "intercept": "5000000", "slope": "40000"}
    {"type": "CONSTANT_ELASTICITY", "scale": "1000000000", "elasticity_parameter": "-1.5"}

Model parameters are labelled ``ASSUMED`` by the models themselves.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Final

from engine.common.exceptions import DemandError, NumericPolicyError, ValidationIssue
from engine.common.precision import to_decimal
from engine.common.validation import (
    IssueCollector,
    attempt,
    check_mapping_keys,
    parse_date,
    parse_decimal,
    parse_enum,
)
from engine.demand.demand_curve import ConstantElasticityDemand, LinearDemand
from engine.demand.models import DemandObservation, PriceBasis, Provenance, QuantityUnit

_OBSERVATION_FIELDS: Final = frozenset(
    {"price", "quantity", "observation_date", "source", "provenance"}
)
_MODEL_FIELDS: Final[Mapping[str, frozenset[str]]] = {
    "LINEAR": frozenset({"type", "intercept", "slope"}),
    "CONSTANT_ELASTICITY": frozenset({"type", "scale", "elasticity_parameter"}),
}


def parse_demand_observation(
    raw: object, *, instrument_id: str, price_basis: PriceBasis, quantity_unit: QuantityUnit
) -> DemandObservation:
    """One supplied demand observation for ``instrument_id``."""
    data = _require_mapping(raw, "observation")
    issues = IssueCollector(DemandError)
    check_mapping_keys(data, _OBSERVATION_FIELDS, (), issues)
    price = parse_decimal(data, "price", issues)
    quantity = parse_decimal(data, "quantity", issues)
    observation_date = parse_date(data, "observation_date", issues)
    provenance = parse_enum(Provenance, data, "provenance", issues)
    observation = attempt(
        lambda: DemandObservation(
            instrument_id=instrument_id,
            price=price,  # type: ignore[arg-type]
            price_basis=price_basis,
            quantity=quantity,  # type: ignore[arg-type]
            quantity_unit=quantity_unit,
            observation_date=observation_date,  # type: ignore[arg-type]
            source=data.get("source"),  # type: ignore[arg-type]
            provenance=provenance,  # type: ignore[arg-type]
        ),
        issues,
        skip=issues.fields,
    )
    issues.raise_if_any()
    if observation is None:  # pragma: no cover - raise_if_any() raises whenever it is None
        raise AssertionError("unreachable")
    return observation


def parse_demand_model(
    raw: object, *, instrument_id: str, price_basis: PriceBasis, quantity_unit: QuantityUnit
) -> LinearDemand | ConstantElasticityDemand:
    """A demand model with supplied (assumed) parameters for ``instrument_id``."""
    data = _require_mapping(raw, "model")
    issues = IssueCollector(DemandError)
    kind = data.get("type")
    if not isinstance(kind, str) or kind not in _MODEL_FIELDS:
        issues.add("type", f"must be one of {', '.join(_MODEL_FIELDS)}, got {kind!r}")
        issues.raise_if_any()
    fields = _MODEL_FIELDS[str(kind)]
    check_mapping_keys(data, fields, (), issues)
    values = {name: parse_decimal(data, name, issues) for name in sorted(fields - {"type"})}
    common = {
        "instrument_id": instrument_id,
        "price_basis": price_basis,
        "quantity_unit": quantity_unit,
    }
    model = attempt(
        lambda: (
            LinearDemand(**common, **values)  # type: ignore[arg-type]
            if kind == "LINEAR"
            else ConstantElasticityDemand(**common, **values)  # type: ignore[arg-type]
        ),
        issues,
        skip=issues.fields,
    )
    issues.raise_if_any()
    if model is None:  # pragma: no cover - raise_if_any() raises whenever it is None
        raise AssertionError("unreachable")
    return model


def parse_price_changes(raw: object) -> tuple[Decimal, ...]:
    """Relative scenario price changes, e.g. ``["-0.02", "0.01"]`` (in the given order).

    Only the numbers are converted here; :func:`~engine.demand.price_scenarios`
    applies the scenario rules (non-empty, distinct, greater than -1).
    """
    if not isinstance(raw, list):
        raise DemandError([ValidationIssue("price_changes", "must be a list of decimal strings")])
    issues = IssueCollector(DemandError)
    changes: list[Decimal] = []
    for i, value in enumerate(raw):
        try:
            changes.append(to_decimal(value, field=f"price_changes[{i}]"))
        except NumericPolicyError as exc:
            issues.add(f"price_changes[{i}]", exc.reason)
    issues.raise_if_any()
    return tuple(changes)


def _require_mapping(raw: object, field: str) -> Mapping[object, object]:
    if not isinstance(raw, Mapping):
        raise DemandError([ValidationIssue(field, f"must be a mapping, got {type(raw).__name__}")])
    return raw
