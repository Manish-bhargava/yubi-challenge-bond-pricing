"""Evaluation results and their JSON: Decimal text, provenance, demand independence, determinism."""

from __future__ import annotations

import copy
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from application.evaluation_schema import parse_document
from application.pricing_service import evaluate
from application.result_json import (
    RESULT_SCHEMA_VERSION,
    dumps,
    evaluation_document,
    invalid_input_document,
    validation_document,
)
from engine.common.exceptions import ValidationIssue
from engine.common.precision import to_decimal
from engine.market_data.models import canonical_decimal

SAMPLE = json.loads(
    (Path(__file__).resolve().parents[2] / "data" / "sample" / "evaluation.json").read_text()
)


def run(raw: dict[str, Any], *, cash_flows: bool = True) -> dict[str, Any]:
    evaluation = evaluate(parse_document(raw))
    document = evaluation_document(
        evaluation, input_sha256="0" * 64, bonds=None, include_cash_flows=cash_flows
    )
    written: dict[str, Any] = json.loads(dumps(document))  # exactly what is written
    return written


def sample() -> dict[str, Any]:
    return copy.deepcopy(SAMPLE)


def walk(value: Any) -> list[Any]:
    """Every scalar in a decoded JSON value."""
    if isinstance(value, dict):
        return [s for v in value.values() for s in walk(v)]
    if isinstance(value, list):
        return [s for v in value for s in walk(v)]
    return [value]


# --------------------------------------------------------------------------- numbers


def test_no_json_float_anywhere_and_decimals_are_canonical_strings() -> None:
    result = run(sample())
    assert not [v for v in walk(result) if isinstance(v, float)]
    price = result["items"][2]["price"]
    for value in [*price["amounts"].values(), *price["per_100_face"].values()]:
        assert isinstance(value, str)
        assert canonical_decimal(Decimal(value)) == value  # already canonical
    assert price["per_100_face"]["accrued_interest"] == "1.647868852459016393442622950819672"


def test_written_decimals_parse_back_to_the_engine_values_exactly() -> None:
    raw = sample()
    document = parse_document(raw)
    evaluation = evaluate(document)
    result = run(raw)
    for outcome, item in zip(evaluation.items, result["items"], strict=True):
        price = outcome.price
        assert price is not None
        assert Decimal(item["price"]["amounts"]["dirty_price"]) == price.dirty_price
        assert Decimal(item["price"]["per_100_face"]["clean_price"]) == price.clean_price_per_100
        for valued, flow in zip(price.cash_flows, item["price"]["cash_flows"], strict=True):
            assert Decimal(flow["present_value"]) == valued.present_value
            assert Decimal(flow["discount_factor"]) == valued.discount_factor


@settings(max_examples=300, deadline=None)
@given(st.decimals(allow_nan=False, allow_infinity=False, places=None))
def test_property_canonical_text_round_trips_exactly(value: Decimal) -> None:
    try:
        number = to_decimal(value)
    except Exception:  # outside the precision policy: never produced by the engine
        return
    text = canonical_decimal(number)
    assert Decimal(text) == number
    assert canonical_decimal(Decimal(text)) == text


# --------------------------------------------------------------------------- demand and provenance


def with_demand(observations: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    raw = sample()
    demand: dict[str, Any] = {"price_basis": "CLEAN_PRICE_PER_100", "quantity_unit": "UNITS"}
    if observations:
        demand["observations"] = [
            {
                "price": str(99 + i),
                "quantity": str(1000 - 50 * i),
                "observation_date": f"2024-01-1{i}",
                "source": "SYNTHETIC",
                "provenance": provenance,
            }
            for i, provenance in enumerate(observations)
        ]
    demand.update(extra)
    raw["items"][1]["demand"] = demand
    return raw


def test_arc_provenance_reflects_both_observations() -> None:
    result = run(with_demand(["OBSERVED", "OBSERVED", "ASSUMED", "ASSUMED"]))
    arcs = result["items"][1]["demand"]["arc_elasticities"]
    assert [arc["elasticity"]["provenance"] for arc in arcs] == ["OBSERVED", "ASSUMED", "ASSUMED"]
    assert [(arc["first"]["provenance"], arc["second"]["provenance"]) for arc in arcs] == [
        ("OBSERVED", "OBSERVED"),
        ("OBSERVED", "ASSUMED"),
        ("ASSUMED", "ASSUMED"),
    ]


def test_model_parameters_assumed_point_estimated_scenarios_scenario() -> None:
    model = {"type": "CONSTANT_ELASTICITY", "scale": "5000000000", "elasticity_parameter": "-1.2"}
    result = run(with_demand(model=model, scenarios={"price_changes": ["0.01"]}))
    demand = result["items"][1]["demand"]
    assert demand["status"] == "ok"
    assert demand["arc_elasticities"] == []
    assert demand["model"]["parameter_provenance"] == "ASSUMED"
    assert demand["model"]["point"]["provenance"] == "MODEL_ESTIMATED"
    assert demand["model"]["point"]["elasticity"]["provenance"] == "MODEL_ESTIMATED"
    assert demand["model"]["point"]["elasticity"]["value"] == "-1.2"
    assert demand["scenarios"]["provenance"] == "SCENARIO"
    assert {p["provenance"] for p in demand["scenarios"]["points"]} == {"SCENARIO"}
    assert {p["elasticity"]["provenance"] for p in demand["scenarios"]["points"]} == {"SCENARIO"}
    # The model is evaluated at the engine's clean price per 100 face, nothing else.
    clean = result["items"][1]["price"]["per_100_face"]["clean_price"]
    assert demand["model"]["point"]["price"] == clean == demand["scenarios"]["base_price"]


def test_no_demand_inputs_means_not_run_and_the_bond_is_priced() -> None:
    result = run(sample())
    item = result["items"][3]
    assert item["status"] == "priced"
    assert item["demand"] == {"status": "not_run", "reason": "not_requested"}
    assert result["status"] == "ok"


def test_demand_failure_keeps_the_price_identical() -> None:
    priced = run(sample())["items"][1]
    raw = with_demand(model={"type": "LINEAR", "intercept": "100", "slope": "20"})  # Q < 0
    result = run(raw)
    item = result["items"][1]
    assert item["status"] == "priced"
    assert item["price"] == priced["price"]
    assert item["failure"] is None
    assert item["demand"]["status"] == "failed"
    assert item["demand"]["failure"]["stage"] == "demand"
    assert "never clamped" in item["demand"]["failure"]["message"]
    assert result["status"] == "partial"
    assert result["summary"]["demand_failed"] == 1


def test_equal_observation_prices_fail_the_demand_stage_with_the_pair_named() -> None:
    raw = with_demand(["ASSUMED", "ASSUMED"])
    raw["items"][1]["demand"]["observations"][1]["price"] = "99"
    demand = run(raw)["items"][1]["demand"]
    assert demand["failure"]["stage"] == "demand"
    assert {i["field"] for i in demand["failure"]["issues"]} == {"arc_elasticities[0].second.price"}


def test_pricing_failure_means_demand_not_run() -> None:
    raw = sample()
    raw["items"][0]["pricing"]["curve_id"] = "NO-SUCH-CURVE"
    item = run(raw)["items"][0]
    assert item["status"] == "failed"
    assert item["price"] is None
    assert item["failure"]["stage"] == "pricing"
    assert item["failure"]["error_type"] == "MissingMarketDataError"
    assert item["demand"] == {"status": "not_run", "reason": "pricing_failed"}


def test_demand_output_never_mentions_duration_or_convexity() -> None:
    text = dumps(run(sample())).lower()
    assert "duration" not in text
    assert "convexity" not in text


# --------------------------------------------------------------------------- documents


def test_evaluation_document_header_and_summary() -> None:
    result = run(sample(), cash_flows=False)
    assert list(result)[:5] == [
        "schema_version",
        "command",
        "input_schema_version",
        "input_sha256",
        "status",
    ]
    assert result["schema_version"] == RESULT_SCHEMA_VERSION
    assert result["options"] == {"bonds": None, "cash_flows": False}
    assert "cash_flows" not in result["items"][0]["price"]
    assert result["summary"] == {
        "items": 8,
        "priced": 8,
        "failed": 0,
        "demand_requested": 3,
        "demand_succeeded": 3,
        "demand_failed": 0,
        "demand_not_run_pricing_failed": 0,
    }
    assert result["snapshot"]["fingerprint"].startswith("sha256:")


def test_same_input_gives_byte_identical_text() -> None:
    first = dumps(
        evaluation_document(
            evaluate(parse_document(sample())),
            input_sha256="a",
            bonds=None,
            include_cash_flows=True,
        )
    )
    second = dumps(
        evaluation_document(
            evaluate(parse_document(sample())),
            input_sha256="a",
            bonds=None,
            include_cash_flows=True,
        )
    )
    assert first == second
    assert first.endswith("\n")
    assert first.isascii()


def test_validation_document_reports_items_and_demand_separately() -> None:
    raw = sample()
    raw["items"][1]["term_sheet"]["principal"] = "-5"
    raw["items"][2]["demand"]["quantity_unit"] = "LOTS"
    result = validation_document(parse_document(raw), input_sha256="b", bonds=["X"])
    assert result["status"] == "invalid_items"
    assert result["options"] == {"bonds": ["X"]}
    assert result["summary"] == {
        "items": 8,
        "valid": 7,
        "invalid": 1,
        "demand_requested": 3,
        "demand_valid": 1,
        "demand_invalid": 1,
    }
    assert result["items"][1]["demand"] == {"status": "not_checked", "reason": "term_sheet_invalid"}
    assert result["items"][2]["demand"]["failure"]["stage"] == "demand_input"
    assert result["items"][3]["demand"] == {"status": "not_requested"}
    valid = validation_document(parse_document(sample()), input_sha256="b", bonds=None)
    assert valid["status"] == "valid"


def test_invalid_input_document() -> None:
    document = invalid_input_document(
        "evaluate", (ValidationIssue("input", "is not valid JSON"),), input_sha256=None
    )
    assert document["status"] == "invalid_input"
    assert document["input_sha256"] is None
    assert document["errors"] == [{"field": "input", "message": "is not valid JSON"}]


def test_a_document_where_no_item_can_be_priced() -> None:
    raw = sample()
    for item in raw["items"]:
        item["pricing"]["settlement_date"] = "not a date"
    result = run(raw)
    assert result["status"] == "partial"
    assert result["summary"]["priced"] == 0
    assert {i["failure"]["stage"] for i in result["items"]} == {"pricing_input"}
    assert result["summary"]["demand_not_run_pricing_failed"] == 3


def test_model_without_scenarios_gives_a_point_and_no_scenarios() -> None:
    raw = sample()
    del raw["items"][1]["demand"]["scenarios"]
    demand = run(raw)["items"][1]["demand"]
    assert demand["status"] == "ok"
    assert demand["model"]["point"]["provenance"] == "MODEL_ESTIMATED"
    assert demand["scenarios"] is None
