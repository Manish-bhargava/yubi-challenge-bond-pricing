"""Midpoint arc elasticity, observations, provenance and classification.

Expected values are exact fractions worked by hand from the midpoint formula
``((Q2 - Q1) / mean(Q)) / ((P2 - P1) / mean(P))``, converted to 34 digits.
All data here is synthetic and labelled ASSUMED unless a test is specifically
about the OBSERVED label.
"""

from __future__ import annotations

import dataclasses
import enum
from datetime import date
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from engine.common.exceptions import DemandError, NumericPolicyError
from engine.demand import (
    DemandObservation,
    Elasticity,
    ElasticityClass,
    PriceBasis,
    Provenance,
    QuantityUnit,
    arc_elasticity,
    classify,
)

_CTX = Context(prec=34, rounding=ROUND_HALF_EVEN)


def exact(value: Fraction) -> Decimal:
    return _CTX.divide(Decimal(value.numerator), Decimal(value.denominator))


def obs(
    price: str,
    quantity: str,
    *,
    provenance: Provenance = Provenance.ASSUMED,
    **overrides: object,
) -> DemandObservation:
    fields: dict[str, object] = {
        "instrument_id": "BOND-1",
        "price": Decimal(price),
        "price_basis": PriceBasis.CLEAN_PRICE_PER_100,
        "quantity": Decimal(quantity),
        "quantity_unit": QuantityUnit.FACE_AMOUNT,
        "observation_date": date(2024, 1, 15),
        "source": "synthetic",
        "provenance": provenance,
    } | overrides
    return DemandObservation(**fields)  # type: ignore[arg-type]


def midpoint(p1: int, q1: int, p2: int, q2: int) -> Fraction:
    return (Fraction(q2 - q1) / Fraction(q1 + q2, 2)) / (Fraction(p2 - p1) / Fraction(p1 + p2, 2))


# --------------------------------------------------------------------------- formula


@pytest.mark.parametrize(
    ("p1", "q1", "p2", "q2"),
    [
        (100, 1000, 102, 900),  # -100/950 over 2/101 = -5.3157...
        (98, 5000, 99, 4990),  # small move, inelastic
        (100, 1000, 110, 1100),  # upward sloping
        (100, 1000, 101, 1000),  # no quantity response: 0
        (90, 2000, 110, 1600),  # -400/1800 over 20/100 = -10/9
    ],
)
def test_midpoint_arc_elasticity_matches_hand_values(p1: int, q1: int, p2: int, q2: int) -> None:
    result = arc_elasticity(obs(str(p1), str(q1)), obs(str(p2), str(q2)))
    assert result.elasticity.value == exact(midpoint(p1, q1, p2, q2))


def test_unit_elastic_example_is_exactly_one() -> None:
    # Q1 = 1200, Q2 = 800 (mean 1000, change -0.4); P1 = 80, P2 = 120 (mean 100, change 0.4).
    result = arc_elasticity(obs("80", "1200"), obs("120", "800"))
    assert result.elasticity.value == Decimal(-1)
    assert result.elasticity.classification is ElasticityClass.UNIT_ELASTIC


def test_decimal_prices_and_quantities() -> None:
    result = arc_elasticity(obs("99.75", "1500000"), obs("100.25", "1490000"))
    expected = (Fraction(-10000) / Fraction(2990000, 2)) / (Fraction(1, 2) / Fraction(200, 2))
    assert result.elasticity.value == exact(expected)


def test_reversing_the_observations_gives_the_same_value() -> None:
    a, b = obs("100", "1000"), obs("103", "940")
    assert arc_elasticity(a, b).elasticity == arc_elasticity(b, a).elasticity


_PRICE = st.decimals("0.01", "1000", places=4)
_QUANTITY = st.decimals("1", "1E12", places=2)


@settings(max_examples=300, deadline=None)
@given(_PRICE, _QUANTITY, _PRICE, _QUANTITY)
def test_property_symmetry_and_sign(p1: Decimal, q1: Decimal, p2: Decimal, q2: Decimal) -> None:
    if p1 == p2:
        return
    a, b = obs(str(p1), str(q1)), obs(str(p2), str(q2))
    forward, backward = arc_elasticity(a, b).elasticity, arc_elasticity(b, a).elasticity
    assert forward == backward  # exact, not approximate
    # Sign: negative exactly when price and quantity move in opposite directions.
    assert (forward.value < 0) == ((p2 > p1) != (q2 > q1) and q1 != q2)
    assert forward.upward_sloping == (forward.value > 0)


# --------------------------------------------------------------------------- rejected pairs


def test_equal_prices_are_rejected() -> None:
    with pytest.raises(DemandError, match="elasticity is undefined") as excinfo:
        arc_elasticity(obs("100", "1000"), obs("100", "900"))
    assert "second.price" in excinfo.value.fields


def test_different_instruments_are_rejected() -> None:
    with pytest.raises(DemandError, match="never combined"):
        arc_elasticity(obs("100", "1000"), obs("101", "990", instrument_id="BOND-2"))


def test_different_quantity_units_are_rejected() -> None:
    with pytest.raises(DemandError) as excinfo:
        arc_elasticity(obs("100", "1000"), obs("101", "990", quantity_unit=QuantityUnit.UNITS))
    assert "second.quantity_unit" in excinfo.value.fields


class _FutureBasis(enum.Enum):
    DIRTY_PRICE_PER_100 = "DIRTY_PRICE_PER_100"


def test_mixed_price_bases_are_rejected() -> None:
    # Only one basis exists today, so a second basis is simulated by bypassing the frozen
    # dataclass; this checks the guard that keeps a future basis from being mixed in.
    other = obs("101", "990")
    object.__setattr__(other, "price_basis", _FutureBasis.DIRTY_PRICE_PER_100)
    with pytest.raises(DemandError, match="price bases are never mixed") as excinfo:
        arc_elasticity(obs("100", "1000"), other)
    assert "second.price_basis" in excinfo.value.fields


@pytest.mark.parametrize("bad", ["first", "second"])
def test_arc_elasticity_needs_observations(bad: str) -> None:
    pair: dict[str, object] = {"first": obs("100", "1000"), "second": obs("101", "990")}
    pair[bad] = (Decimal(100), Decimal(1000))
    with pytest.raises(DemandError) as excinfo:
        arc_elasticity(**pair)  # type: ignore[arg-type]
    assert bad in excinfo.value.fields


# --------------------------------------------------------------------------- provenance


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        (Provenance.OBSERVED, Provenance.OBSERVED, Provenance.OBSERVED),
        (Provenance.OBSERVED, Provenance.ASSUMED, Provenance.ASSUMED),
        (Provenance.ASSUMED, Provenance.OBSERVED, Provenance.ASSUMED),
        (Provenance.ASSUMED, Provenance.ASSUMED, Provenance.ASSUMED),
    ],
)
def test_result_is_observed_only_when_both_inputs_are(
    first: Provenance, second: Provenance, expected: Provenance
) -> None:
    result = arc_elasticity(
        obs("100", "1000", provenance=first), obs("101", "990", provenance=second)
    )
    assert result.elasticity.provenance is expected


@pytest.mark.parametrize("label", [Provenance.MODEL_ESTIMATED, Provenance.SCENARIO, "OBSERVED"])
def test_supplied_observations_cannot_claim_model_or_scenario_provenance(label: object) -> None:
    with pytest.raises(DemandError) as excinfo:
        obs("100", "1000", provenance=label)  # type: ignore[arg-type]
    assert "provenance" in excinfo.value.fields


# --------------------------------------------------------------------------- observation validation


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"price": Decimal(0)}, "price"),
        ({"price": Decimal(-1)}, "price"),
        ({"price": 100.0}, "price"),
        ({"price": Decimal("NaN")}, "price"),
        ({"quantity": Decimal(0)}, "quantity"),
        ({"quantity": Decimal("-5")}, "quantity"),
        ({"quantity": Decimal("Infinity")}, "quantity"),
        ({"quantity": "1000"}, "quantity"),
        ({"price_basis": "CLEAN_PRICE_PER_100"}, "price_basis"),
        ({"quantity_unit": "UNITS"}, "quantity_unit"),
        ({"instrument_id": ""}, "instrument_id"),
        ({"observation_date": "2024-01-15"}, "observation_date"),
        ({"source": ""}, "source"),
    ],
)
def test_observation_validation(overrides: dict[str, object], field: str) -> None:
    valid = obs("100", "1000")
    fields = {f.name: getattr(valid, f.name) for f in dataclasses.fields(valid)} | overrides
    with pytest.raises(DemandError) as excinfo:
        DemandObservation(**fields)
    assert field in excinfo.value.fields


def test_observation_is_immutable() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        obs("100", "1000").price = Decimal(1)  # type: ignore[misc]


def test_values_outside_the_decimal_range_raise() -> None:
    with pytest.raises(NumericPolicyError, match="Overflow"):
        arc_elasticity(obs("1E-999990", "1E+999990"), obs("1E+999990", "1E+999990"))


# --------------------------------------------------------------------------- classification


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("-1.000000000000000000000000000000001", ElasticityClass.ELASTIC),
        ("-1", ElasticityClass.UNIT_ELASTIC),
        ("-1.000", ElasticityClass.UNIT_ELASTIC),
        ("-0.9999999999999999999999999999999999", ElasticityClass.INELASTIC),
        ("0", ElasticityClass.INELASTIC),
        ("0.5", ElasticityClass.INELASTIC),
        ("1", ElasticityClass.UNIT_ELASTIC),
        ("2.5", ElasticityClass.ELASTIC),
        ("-7", ElasticityClass.ELASTIC),
    ],
)
def test_classification_uses_the_exact_absolute_value(
    value: str, expected: ElasticityClass
) -> None:
    assert classify(Decimal(value)) is expected
    measure = Elasticity.of(Decimal(value), Provenance.ASSUMED)
    assert measure.classification is expected
    assert measure.upward_sloping is (Decimal(value) > 0)


@pytest.mark.parametrize(
    ("arguments", "field"),
    [
        ((Decimal(-2), Provenance.ASSUMED, ElasticityClass.INELASTIC, False), "classification"),
        ((Decimal(2), Provenance.ASSUMED, ElasticityClass.ELASTIC, False), "upward_sloping"),
        ((Decimal(-2), "ASSUMED", ElasticityClass.ELASTIC, False), "provenance"),
        ((Decimal("NaN"), Provenance.ASSUMED, ElasticityClass.ELASTIC, False), "value"),
        ((2.0, Provenance.ASSUMED, ElasticityClass.ELASTIC, True), "value"),
    ],
)
def test_elasticity_labels_cannot_disagree_with_the_value(
    arguments: tuple[object, ...], field: str
) -> None:
    with pytest.raises(DemandError) as excinfo:
        Elasticity(*arguments)  # type: ignore[arg-type]
    assert field in excinfo.value.fields
