"""The versioned output documents (``bondforge-result/1``), as deterministic JSON text.

* Every Decimal is written as a JSON string with
  :func:`~engine.market_data.models.canonical_decimal` (the project's canonical
  text: full precision, no rounding, no trailing zeros, ``"0"`` for zero). No
  value is ever a JSON number with a fraction, so nothing passes through binary
  floating point. Integers (indices, counts) are plain JSON integers.
* Nothing depends on the run: no timestamps, host names or file paths. Keys are
  in a fixed order, so the same input always gives byte-identical output.
* Provenance labels are copied from the engine's results, never assigned here.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from datetime import date
from decimal import Decimal
from typing import Any, Final

from application.demand_service import DemandAnalysis
from application.evaluation_schema import (
    INPUT_SCHEMA_VERSION,
    EvaluationInput,
    InputItem,
    StageFailure,
)
from application.pricing_service import DemandOutcome, Evaluation, ItemOutcome
from engine.common.exceptions import ValidationIssue
from engine.common.precision import policy_summary
from engine.demand import (
    ArcElasticity,
    DemandObservation,
    Elasticity,
    LinearDemand,
    ScenarioAnalysis,
)
from engine.market_data import MarketDataSnapshot
from engine.market_data.models import canonical_decimal
from engine.pricing import BondPrice, CashFlowValuation

RESULT_SCHEMA_VERSION: Final = "bondforge-result/1"

Json = dict[str, Any]


def dumps(document: Json) -> str:
    """The document as JSON text (ASCII, two-space indent, trailing newline)."""
    return json.dumps(document, indent=2, ensure_ascii=True, allow_nan=False) + "\n"


def evaluation_document(
    evaluation: Evaluation,
    *,
    input_sha256: str,
    bonds: Collection[str] | None,
    include_cash_flows: bool,
) -> Json:
    items = evaluation.items
    return {
        **_header("evaluate", input_sha256, evaluation.status),
        "options": _options(bonds, include_cash_flows),
        "decimal_policy": policy_summary(),
        "snapshot": _snapshot(evaluation.snapshot),
        "summary": {
            "items": len(items),
            "priced": evaluation.priced,
            "failed": len(items) - evaluation.priced,
            "demand_requested": len(items) - evaluation.count_demand("not_run", "not_requested"),
            "demand_succeeded": evaluation.count_demand("ok"),
            "demand_failed": evaluation.count_demand("failed"),
            "demand_not_run_pricing_failed": evaluation.count_demand("not_run", "pricing_failed"),
        },
        "items": [_item(item, include_cash_flows) for item in items],
    }


def validation_document(
    document: EvaluationInput, *, input_sha256: str, bonds: Collection[str] | None
) -> Json:
    items = [_validated_item(item) for item in document.items]
    invalid = sum(1 for item in items if item["status"] == "invalid")
    demand_invalid = sum(1 for item in items if item["demand"]["status"] == "invalid")
    return {
        **_header(
            "validate",
            input_sha256,
            "valid" if not invalid and not demand_invalid else "invalid_items",
        ),
        "options": {"bonds": None if bonds is None else sorted(bonds)},
        "snapshot": _snapshot(document.snapshot),
        "summary": {
            "items": len(items),
            "valid": len(items) - invalid,
            "invalid": invalid,
            "demand_requested": sum(1 for item in document.items if item.demand_requested),
            "demand_valid": sum(1 for item in items if item["demand"]["status"] == "valid"),
            "demand_invalid": demand_invalid,
        },
        "items": items,
    }


def invalid_input_document(
    command: str, issues: tuple[ValidationIssue, ...], *, input_sha256: str | None
) -> Json:
    return {
        **_header(command, input_sha256, "invalid_input"),
        "errors": [_issue(issue) for issue in issues],
    }


# --------------------------------------------------------------------------- sections


def _header(command: str, input_sha256: str | None, status: str) -> Json:
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "command": command,
        "input_schema_version": INPUT_SCHEMA_VERSION,
        "input_sha256": input_sha256,
        "status": status,
    }


def _options(bonds: Collection[str] | None, include_cash_flows: bool) -> Json:
    return {"bonds": None if bonds is None else sorted(bonds), "cash_flows": include_cash_flows}


def _snapshot(snapshot: MarketDataSnapshot) -> Json:
    return {
        "snapshot_id": snapshot.snapshot_id,
        "fingerprint": snapshot.fingerprint,
        "valuation_date": snapshot.valuation_date.isoformat(),
    }


def _item(item: ItemOutcome, include_cash_flows: bool) -> Json:
    return {
        "index": item.index,
        "bond_id": item.bond_id,
        "status": "priced" if item.price is not None else "failed",
        "price": None if item.price is None else _price(item.price, include_cash_flows),
        "failure": None if item.failure is None else _failure(item.failure),
        "demand": _demand(item.demand),
    }


def _validated_item(item: InputItem) -> Json:
    if not item.demand_requested:
        demand: Json = {"status": "not_requested"}
    elif isinstance(item.demand, StageFailure):
        demand = {"status": "invalid", "failure": _failure(item.demand)}
    elif item.demand is None:
        demand = {"status": "not_checked", "reason": "term_sheet_invalid"}
    else:
        demand = {"status": "valid"}
    return {
        "index": item.index,
        "bond_id": item.bond_id,
        "status": "valid" if item.failure is None else "invalid",
        "failure": None if item.failure is None else _failure(item.failure),
        "demand": demand,
    }


def _price(price: BondPrice, include_cash_flows: bool) -> Json:
    data: Json = {
        "currency": price.currency,
        "curve_id": price.curve_id,
        "valuation_date": price.valuation_date.isoformat(),
        "settlement_date": price.settlement_date.isoformat(),
        "settlement_discount_factor": _dec(price.settlement_discount_factor),
        "amounts": {
            "dirty_price": _dec(price.dirty_price),
            "accrued_interest": _dec(price.accrued_interest),
            "clean_price": _dec(price.clean_price),
        },
        "per_100_face": {
            "dirty_price": _dec(price.dirty_price_per_100),
            "accrued_interest": _dec(price.accrued_interest_per_100),
            "clean_price": _dec(price.clean_price_per_100),
        },
    }
    if include_cash_flows:
        data["cash_flows"] = [_cash_flow(flow) for flow in price.cash_flows]
    return data


def _cash_flow(valued: CashFlowValuation) -> Json:
    flow = valued.cash_flow
    return {
        "sequence": flow.sequence,
        "type": flow.cash_flow_type.name,
        "contractual_date": flow.contractual_date.isoformat(),
        "payment_date": flow.payment_date.isoformat(),
        "accrual_start": _date(flow.accrual_start),
        "accrual_end": _date(flow.accrual_end),
        "period_number": flow.period_number,
        "period_type": None if flow.period_type is None else flow.period_type.name,
        "coupon_rate": None if flow.coupon_rate is None else _dec(flow.coupon_rate),
        "amount": _dec(flow.amount),
        "discount_factor": _dec(valued.discount_factor),
        "present_value": _dec(valued.present_value),
    }


def _failure(failure: StageFailure) -> Json:
    return {
        "stage": failure.stage,
        "error_type": failure.failure.error_type,
        "message": failure.failure.message,
        "issues": [_issue(issue) for issue in failure.failure.issues],
    }


def _issue(issue: ValidationIssue) -> Json:
    return {"field": issue.field, "message": issue.message}


# --------------------------------------------------------------------------- demand


def _demand(outcome: DemandOutcome) -> Json:
    if outcome.status == "not_run":
        return {"status": "not_run", "reason": outcome.reason}
    if outcome.failure is not None:
        return {"status": "failed", "failure": _failure(outcome.failure)}
    analysis: DemandAnalysis = outcome.analysis  # type: ignore[assignment]
    request = analysis.request
    return {
        "status": "ok",
        "price_basis": request.price_basis.name,
        "quantity_unit": request.quantity_unit.name,
        "arc_elasticities": [_arc(arc) for arc in analysis.arc_elasticities],
        "model": None if request.model is None else _model(analysis),
        "scenarios": None if analysis.scenarios is None else _scenarios(analysis.scenarios),
    }


def _arc(arc: ArcElasticity) -> Json:
    return {
        "first": _observation(arc.first),
        "second": _observation(arc.second),
        "elasticity": _elasticity(arc.elasticity),
    }


def _observation(observation: DemandObservation) -> Json:
    return {
        "price": _dec(observation.price),
        "quantity": _dec(observation.quantity),
        "observation_date": observation.observation_date.isoformat(),
        "source": observation.source,
        "provenance": observation.provenance.name,
    }


def _model(analysis: DemandAnalysis) -> Json:
    model = analysis.request.model
    point = analysis.model_point
    if isinstance(model, LinearDemand):
        kind, parameters = "LINEAR", {"intercept": model.intercept, "slope": model.slope}
    else:
        kind = "CONSTANT_ELASTICITY"
        parameters = {
            "scale": model.scale,  # type: ignore[union-attr]
            "elasticity_parameter": model.elasticity_parameter,  # type: ignore[union-attr]
        }
    return {
        "type": kind,
        "parameters": {name: _dec(value) for name, value in parameters.items()},
        "parameter_provenance": model.parameter_provenance.name,  # type: ignore[union-attr]
        "point": {
            "price": _dec(point.price),  # type: ignore[union-attr]
            "price_source": "engine clean price per 100 face",
            "quantity": _dec(point.quantity),  # type: ignore[union-attr]
            "elasticity": _elasticity(point.elasticity),  # type: ignore[union-attr]
            "provenance": point.elasticity.provenance.name,  # type: ignore[union-attr]
        },
    }


def _scenarios(analysis: ScenarioAnalysis) -> Json:
    return {
        "provenance": analysis.provenance.name,
        "base_price": _dec(analysis.base_price),
        "base_quantity": _dec(analysis.base_quantity),
        "points": [
            {
                "price_change": _dec(point.price_change),
                "price": _dec(point.price),
                "quantity": _dec(point.quantity),
                "quantity_change": _dec(point.quantity_change),
                "elasticity": _elasticity(point.elasticity),
                "provenance": point.provenance.name,
            }
            for point in analysis.points
        ],
    }


def _elasticity(elasticity: Elasticity) -> Json:
    return {
        "value": _dec(elasticity.value),
        "classification": elasticity.classification.name,
        "upward_sloping": elasticity.upward_sloping,
        "provenance": elasticity.provenance.name,
    }


def _dec(value: Decimal) -> str:
    return canonical_decimal(value)


def _date(value: date | None) -> str | None:
    return None if value is None else value.isoformat()
