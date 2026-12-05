"""Demand input parsers: raw JSON values -> Phase 7 models, every rule reused from the models."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from engine.common.exceptions import DemandError
from engine.demand import (
    ConstantElasticityDemand,
    DemandObservation,
    LinearDemand,
    PriceBasis,
    Provenance,
    QuantityUnit,
    parse_demand_model,
    parse_demand_observation,
    parse_price_changes,
)

CONTEXT = {
    "instrument_id": "BOND-1",
    "price_basis": PriceBasis.CLEAN_PRICE_PER_100,
    "quantity_unit": QuantityUnit.FACE_AMOUNT,
}
OBSERVATION: dict[str, object] = {
    "price": "99.50",
    "quantity": "5000000",
    "observation_date": "2024-01-10",
    "source": "SYNTHETIC",
    "provenance": "OBSERVED",
}


def test_observation_equals_the_directly_constructed_one() -> None:
    assert parse_demand_observation(OBSERVATION, **CONTEXT) == DemandObservation(  # type: ignore[arg-type]
        instrument_id="BOND-1",
        price=Decimal("99.50"),
        price_basis=PriceBasis.CLEAN_PRICE_PER_100,
        quantity=Decimal(5000000),
        quantity_unit=QuantityUnit.FACE_AMOUNT,
        observation_date=date(2024, 1, 10),
        source="SYNTHETIC",
        provenance=Provenance.OBSERVED,
    )


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"price": 99.5}, "price"),  # floats never enter
        ({"price": "0"}, "price"),
        ({"quantity": "-1"}, "quantity"),
        ({"quantity": "NaN"}, "quantity"),
        ({"observation_date": "2024-13-01"}, "observation_date"),
        ({"source": ""}, "source"),
        ({"provenance": "SCENARIO"}, "provenance"),  # a supplied value is never a scenario
        ({"provenance": "MODEL_ESTIMATED"}, "provenance"),
        ({"provenance": "observed"}, "provenance"),
        ({"instrument_id": "BOND-1"}, "instrument_id"),  # stated by the caller, not per record
    ],
)
def test_invalid_observations_are_rejected(overrides: dict[str, object], field: str) -> None:
    with pytest.raises(DemandError) as excinfo:
        parse_demand_observation(OBSERVATION | overrides, **CONTEXT)  # type: ignore[arg-type]
    assert field in excinfo.value.fields


def test_missing_observation_keys_are_reported_once_each() -> None:
    with pytest.raises(DemandError) as excinfo:
        parse_demand_observation({}, **CONTEXT)  # type: ignore[arg-type]
    assert excinfo.value.fields == set(OBSERVATION)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            {"type": "LINEAR", "intercept": "5000", "slope": "40"},
            LinearDemand(
                instrument_id="BOND-1",
                intercept=Decimal(5000),
                slope=Decimal(40),
                price_basis=PriceBasis.CLEAN_PRICE_PER_100,
                quantity_unit=QuantityUnit.FACE_AMOUNT,
            ),
        ),
        (
            {"type": "CONSTANT_ELASTICITY", "scale": "1000000", "elasticity_parameter": "-1.5"},
            ConstantElasticityDemand(
                instrument_id="BOND-1",
                scale=Decimal(1000000),
                elasticity_parameter=Decimal("-1.5"),
                price_basis=PriceBasis.CLEAN_PRICE_PER_100,
                quantity_unit=QuantityUnit.FACE_AMOUNT,
            ),
        ),
    ],
)
def test_models_equal_the_directly_constructed_ones_and_are_assumed(
    raw: dict[str, object], expected: object
) -> None:
    model = parse_demand_model(raw, **CONTEXT)  # type: ignore[arg-type]
    assert model == expected
    assert model.parameter_provenance is Provenance.ASSUMED


@pytest.mark.parametrize(
    ("raw", "field"),
    [
        ({"type": "QUADRATIC"}, "type"),
        ({}, "type"),
        ({"type": "LINEAR", "intercept": "5000"}, "slope"),
        ({"type": "LINEAR", "intercept": "5000", "slope": "40", "scale": "1"}, "scale"),
        ({"type": "LINEAR", "intercept": 5000.0, "slope": "40"}, "intercept"),
        ({"type": "CONSTANT_ELASTICITY", "scale": "0", "elasticity_parameter": "-1"}, "scale"),
        (
            {"type": "CONSTANT_ELASTICITY", "scale": "1", "elasticity_parameter": "x"},
            "elasticity_parameter",
        ),
    ],
)
def test_invalid_models_are_rejected(raw: dict[str, object], field: str) -> None:
    with pytest.raises(DemandError) as excinfo:
        parse_demand_model(raw, **CONTEXT)  # type: ignore[arg-type]
    assert field in excinfo.value.fields


def test_non_mappings_are_rejected() -> None:
    with pytest.raises(DemandError, match="observation"):
        parse_demand_observation([], **CONTEXT)  # type: ignore[arg-type]
    with pytest.raises(DemandError, match="model"):
        parse_demand_model("LINEAR", **CONTEXT)  # type: ignore[arg-type]


def test_price_changes_keep_their_order_and_exact_values() -> None:
    assert parse_price_changes(["0.01", "-0.02", "0"]) == (
        Decimal("0.01"),
        Decimal("-0.02"),
        Decimal(0),
    )


def test_price_changes_reject_floats_and_non_lists() -> None:
    with pytest.raises(DemandError) as excinfo:
        parse_price_changes(["0.01", 0.02, "bad"])
    assert excinfo.value.fields == {"price_changes[1]", "price_changes[2]"}
    with pytest.raises(DemandError):
        parse_price_changes("0.01")
