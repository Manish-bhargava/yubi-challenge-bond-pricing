"""Linear and constant-elasticity demand curves with assumed parameters.

Expected values are computed by hand: linear values are exact fractions;
constant-elasticity values use integer or half-integer exponents, so they
reduce to exact divisions or square roots. All parameters are synthetic and
the models label them ASSUMED.
"""

from __future__ import annotations

import dataclasses
from datetime import date
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from engine.common.exceptions import DemandError, NumericPolicyError
from engine.demand import (
    ConstantElasticityDemand,
    DemandCurve,
    DemandObservation,
    ElasticityClass,
    LinearDemand,
    PriceBasis,
    Provenance,
    QuantityUnit,
    arc_elasticity,
    evaluate,
)

_CTX = Context(prec=34, rounding=ROUND_HALF_EVEN)
BASIS = PriceBasis.CLEAN_PRICE_PER_100
UNIT = QuantityUnit.FACE_AMOUNT


def exact(value: Fraction) -> Decimal:
    return _CTX.divide(Decimal(value.numerator), Decimal(value.denominator))


def linear(intercept: str, slope: str) -> LinearDemand:
    return LinearDemand(
        instrument_id="BOND-1",
        intercept=Decimal(intercept),
        slope=Decimal(slope),
        price_basis=BASIS,
        quantity_unit=UNIT,
    )


def constant(scale: str, elasticity: str) -> ConstantElasticityDemand:
    return ConstantElasticityDemand(
        instrument_id="BOND-1",
        scale=Decimal(scale),
        elasticity_parameter=Decimal(elasticity),
        price_basis=BASIS,
        quantity_unit=UNIT,
    )


# --------------------------------------------------------------------------- linear


@pytest.mark.parametrize(
    ("intercept", "slope", "price", "quantity", "elasticity"),
    [
        (5000, 40, 100, 1000, Fraction(-4)),  # -40 x 100 / 1000
        (5000, 10, 100, 4000, Fraction(-1, 4)),
        (3000, 10, 150, 1500, Fraction(-1)),  # unit elastic midpoint of a linear curve
        (200, -8, 100, 1000, Fraction(4, 5)),  # upward sloping: +8 x 100 / 1000
        (1000, 0, 100, 1000, Fraction(0)),  # flat demand: perfectly inelastic
        (-500, -15, 100, 1000, Fraction(3, 2)),  # negative intercept, still Q > 0 here
    ],
)
def test_linear_quantity_and_point_elasticity(
    intercept: int, slope: int, price: int, quantity: int, elasticity: Fraction
) -> None:
    curve = linear(str(intercept), str(slope))
    assert curve.quantity(Decimal(price)) == quantity
    assert curve.elasticity(Decimal(price)) == exact(elasticity)


def test_linear_decimal_parameters() -> None:
    curve = linear("1250000.5", "2500.25")
    price = Decimal("99.875")
    quantity = Fraction("1250000.5") - Fraction("2500.25") * Fraction("99.875")
    assert curve.quantity(price) == exact(quantity)
    assert curve.elasticity(price) == exact(-Fraction("2500.25") * Fraction("99.875") / quantity)


@pytest.mark.parametrize(
    ("intercept", "slope", "price"), [("4000", "40", "100"), ("4000", "40", "150")]
)
def test_linear_never_clamps_zero_or_negative_quantity(
    intercept: str, slope: str, price: str
) -> None:
    curve = linear(intercept, slope)
    with pytest.raises(DemandError, match="never clamped"):
        curve.quantity(Decimal(price))
    with pytest.raises(DemandError, match="never clamped"):
        curve.elasticity(Decimal(price))


def test_linear_point_elasticity_is_the_limit_of_arc_elasticity() -> None:
    # For linear demand, the midpoint arc elasticity between two points on the curve is
    # -b (P1 + P2) / (Q1 + Q2): the point elasticity at the midpoints. Checked exactly.
    curve = linear("5000", "40")
    points = []
    for price in ("95", "105"):
        points.append(
            DemandObservation(
                instrument_id="BOND-1",
                price=Decimal(price),
                price_basis=BASIS,
                quantity=curve.quantity(Decimal(price)),
                quantity_unit=UNIT,
                observation_date=date(2024, 1, 15),
                source="synthetic",
                provenance=Provenance.ASSUMED,
            )
        )
    arc = arc_elasticity(points[0], points[1]).elasticity.value
    assert arc == exact(Fraction(-40 * 200, 1200 + 800))
    # The midpoint is P = 100, Q = 1000, where the point elasticity is -40 x 100 / 1000 = -4.
    assert arc == curve.elasticity(Decimal(100)) == Decimal(-4)


# --------------------------------------------------------------------------- constant elasticity


@pytest.mark.parametrize(
    ("elasticity", "price", "quantity"),
    [
        ("-1", "100", exact(Fraction(1_000_000, 100))),
        ("-2", "100", exact(Fraction(1_000_000, 100**2))),
        ("-2", "80", exact(Fraction(1_000_000, 80**2))),
        ("1", "100", Decimal(100_000_000)),
        ("0", "100", Decimal(1_000_000)),
    ],
)
def test_constant_elasticity_quantity_with_integer_exponents(
    elasticity: str, price: str, quantity: Decimal
) -> None:
    assert constant("1000000", elasticity).quantity(Decimal(price)) == quantity


def test_constant_elasticity_half_integer_exponent() -> None:
    # 1e6 x 90^-1.5 = 1e6 / (90 x sqrt(90))
    expected = _CTX.divide(Decimal(1_000_000), _CTX.multiply(Decimal(90), _CTX.sqrt(Decimal(90))))
    actual = constant("1000000", "-1.5").quantity(Decimal(90))
    assert abs(_CTX.subtract(actual, expected)) <= Decimal("1E-30")


@settings(max_examples=200, deadline=None)
@given(
    st.decimals("-5", "5", places=3),
    st.decimals("0.5", "500", places=4),
)
def test_property_constant_elasticity_is_its_parameter_at_every_price(
    parameter: Decimal, price: Decimal
) -> None:
    curve = constant("2500000", str(parameter))
    assert curve.elasticity(price) == parameter
    point = evaluate(curve, price)
    assert point.elasticity.value == parameter
    assert point.elasticity.upward_sloping is (parameter > 0)
    assert point.quantity > 0


@pytest.mark.parametrize(
    ("parameter", "expected"),
    [
        ("-1.5", ElasticityClass.ELASTIC),
        ("-1", ElasticityClass.UNIT_ELASTIC),
        ("-0.4", ElasticityClass.INELASTIC),
        ("0.7", ElasticityClass.INELASTIC),
        ("2", ElasticityClass.ELASTIC),
    ],
)
def test_constant_elasticity_classification(parameter: str, expected: ElasticityClass) -> None:
    point = evaluate(constant("1000", parameter), Decimal(100))
    assert point.elasticity.classification is expected


# --------------------------------------------------------------------------- interface and labels


@pytest.mark.parametrize("curve", [linear("5000", "40"), constant("1000000", "-1.5")])
def test_models_share_the_interface_and_label_parameters_assumed(curve: DemandCurve) -> None:
    assert isinstance(curve, DemandCurve)
    assert curve.parameter_provenance is Provenance.ASSUMED
    assert curve.price_basis is PriceBasis.CLEAN_PRICE_PER_100
    point = evaluate(curve, Decimal(100))
    assert point.elasticity.provenance is Provenance.MODEL_ESTIMATED
    assert point.quantity == curve.quantity(Decimal(100))
    assert point.elasticity.value == curve.elasticity(Decimal(100))


def test_evaluate_rejects_non_curves() -> None:
    with pytest.raises(DemandError) as excinfo:
        evaluate("linear", Decimal(100))  # type: ignore[arg-type]
    assert "curve" in excinfo.value.fields


@pytest.mark.parametrize("price", [Decimal(0), Decimal(-1), Decimal("NaN"), 100.0, "100", None])
@pytest.mark.parametrize("curve", [linear("5000", "40"), constant("1000000", "-1.5")])
def test_price_must_be_a_positive_decimal(curve: DemandCurve, price: object) -> None:
    with pytest.raises(DemandError) as excinfo:
        curve.quantity(price)  # type: ignore[arg-type]
    assert "price" in excinfo.value.fields
    with pytest.raises(DemandError):
        curve.elasticity(price)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("factory", "overrides", "field"),
    [
        (LinearDemand, {"intercept": 5000.0}, "intercept"),
        (LinearDemand, {"slope": Decimal("Infinity")}, "slope"),
        (LinearDemand, {"instrument_id": ""}, "instrument_id"),
        (LinearDemand, {"price_basis": "CLEAN_PRICE_PER_100"}, "price_basis"),
        (LinearDemand, {"quantity_unit": None}, "quantity_unit"),
        (ConstantElasticityDemand, {"scale": Decimal(0)}, "scale"),
        (ConstantElasticityDemand, {"scale": Decimal(-1)}, "scale"),
        (ConstantElasticityDemand, {"elasticity_parameter": "-1"}, "elasticity_parameter"),
        (ConstantElasticityDemand, {"price_basis": None}, "price_basis"),
    ],
)
def test_model_parameters_are_validated(
    factory: type, overrides: dict[str, object], field: str
) -> None:
    base: dict[str, object] = {
        "instrument_id": "BOND-1",
        "price_basis": BASIS,
        "quantity_unit": UNIT,
    }
    if factory is LinearDemand:
        base |= {"intercept": Decimal(5000), "slope": Decimal(40)}
    else:
        base |= {"scale": Decimal(1000), "elasticity_parameter": Decimal(-1)}
    with pytest.raises(DemandError) as excinfo:
        factory(**(base | overrides))
    assert field in excinfo.value.fields


@pytest.mark.parametrize("factory", [LinearDemand, ConstantElasticityDemand])
def test_price_basis_and_quantity_unit_must_be_stated(factory: type) -> None:
    with pytest.raises(TypeError):
        factory(instrument_id="BOND-1", intercept=Decimal(1), slope=Decimal(1), scale=Decimal(1))


def test_quantity_outside_the_decimal_range_raises() -> None:
    with pytest.raises(NumericPolicyError, match="Overflow"):
        constant("1E+999990", "1000").quantity(Decimal(1000))


def test_models_are_immutable_and_deterministic() -> None:
    a, b = constant("1000000", "-1.5"), constant("1000000", "-1.5")
    assert a == b
    assert evaluate(a, Decimal("97.5")) == evaluate(b, Decimal("97.5"))
    with pytest.raises(dataclasses.FrozenInstanceError):
        a.scale = Decimal(1)  # type: ignore[misc]


def test_demand_package_has_no_duration_or_convexity() -> None:
    import engine.demand as demand

    names = {name.lower() for name in dir(demand)}
    assert not {n for n in names if "duration" in n or "convexity" in n}
