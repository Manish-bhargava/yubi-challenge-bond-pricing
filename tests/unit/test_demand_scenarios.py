"""Price scenarios over demand curves, and the link from a Phase 6 bond price.

Scenario expectations use an elasticity of -2 (``Q = A / P^2``), so every
quantity and quantity change is an exact fraction worked by hand.
"""

from __future__ import annotations

import ast
import dataclasses
import pathlib
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction

import pytest

from engine.bonds import DayCountConvention, parse_bond
from engine.common.exceptions import DemandError
from engine.demand import (
    ConstantElasticityDemand,
    Elasticity,
    LinearDemand,
    PriceBasis,
    Provenance,
    QuantityUnit,
    ScenarioAnalysis,
    ScenarioPoint,
    demand_price,
    price_scenarios,
)
from engine.market_data import CurveNode, CurveValueType, MarketDataSnapshot, YieldCurve
from engine.pricing import BondPrice, price_bond
from engine.schedules import BusinessCalendar, Weekday, generate_schedule

_CTX = Context(prec=34, rounding=ROUND_HALF_EVEN)
BASIS = PriceBasis.CLEAN_PRICE_PER_100
UNIT = QuantityUnit.FACE_AMOUNT
CURVE = ConstantElasticityDemand(
    instrument_id="BOND-1",
    scale=Decimal(1_000_000),
    elasticity_parameter=Decimal(-2),
    price_basis=BASIS,
    quantity_unit=UNIT,
)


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


# --------------------------------------------------------------------------- scenarios


def test_constant_elasticity_scenarios_match_hand_values() -> None:
    changes = (Decimal("-0.2"), Decimal(0), Decimal("0.25"))
    analysis = price_scenarios(CURVE, Decimal(100), changes)
    assert analysis.base_quantity == 100  # 1e6 / 100^2
    expected = [
        (80, Fraction(1_000_000, 6400)),
        (100, Fraction(100)),
        (125, Fraction(1_000_000, 15625)),
    ]
    for point, change, (price, quantity) in zip(analysis.points, changes, expected, strict=True):
        assert point.price_change == change
        assert point.price == price
        assert point.quantity == exact(quantity)
        assert point.quantity_change == exact((quantity - 100) / 100)
        assert point.elasticity.value == -2
    assert analysis.points[1].quantity_change == 0


def test_linear_scenarios_report_point_elasticity_at_each_price() -> None:
    analysis = price_scenarios(
        linear("5000", "40"), Decimal(100), (Decimal("-0.1"), Decimal("0.1"))
    )
    # P = 90: Q = 1400, e = -40 x 90 / 1400; P = 110: Q = 600, e = -40 x 110 / 600.
    assert [p.quantity for p in analysis.points] == [1400, 600]
    assert [p.elasticity.value for p in analysis.points] == [
        exact(Fraction(-3600, 1400)),
        exact(Fraction(-4400, 600)),
    ]
    assert [p.quantity_change for p in analysis.points] == [Decimal("0.4"), Decimal("-0.4")]


def test_every_scenario_value_is_labelled_scenario() -> None:
    analysis = price_scenarios(CURVE, Decimal(100), (Decimal("-0.05"), Decimal("0.05")))
    assert analysis.provenance is Provenance.SCENARIO
    for point in analysis.points:
        assert point.provenance is Provenance.SCENARIO
        assert point.elasticity.provenance is Provenance.SCENARIO
    assert (analysis.instrument_id, analysis.price_basis, analysis.quantity_unit) == (
        "BOND-1",
        BASIS,
        UNIT,
    )


@pytest.mark.parametrize(
    "label", [Provenance.OBSERVED, Provenance.ASSUMED, Provenance.MODEL_ESTIMATED]
)
def test_a_scenario_point_cannot_carry_another_label(label: Provenance) -> None:
    with pytest.raises(DemandError) as excinfo:
        ScenarioPoint(
            Decimal(0), Decimal(100), Decimal(1), Decimal(0), Elasticity.of(Decimal(-1), label)
        )
    assert "elasticity" in excinfo.value.fields


def test_scenario_analysis_validates_its_points() -> None:
    with pytest.raises(DemandError) as excinfo:
        ScenarioAnalysis("BOND-1", BASIS, UNIT, Decimal(100), Decimal(1), [])  # type: ignore[arg-type]
    assert "points" in excinfo.value.fields


def test_scenarios_keep_the_given_order() -> None:
    changes = (Decimal("0.1"), Decimal("-0.3"), Decimal("0.02"))
    analysis = price_scenarios(CURVE, Decimal(100), changes)
    assert tuple(p.price_change for p in analysis.points) == changes


def test_upward_sloping_scenarios_are_flagged() -> None:
    upward = linear("200", "-8")
    analysis = price_scenarios(upward, Decimal(100), (Decimal(0),))
    assert analysis.points[0].elasticity.upward_sloping is True
    assert analysis.points[0].elasticity.value == Decimal("0.8")


def test_scenarios_that_drive_linear_quantity_non_positive_are_all_reported() -> None:
    # Q = 5000 - 40P is zero at P = 125 and negative above.
    curve = linear("5000", "40")
    changes = (Decimal("0.1"), Decimal("0.25"), Decimal("0.5"))
    with pytest.raises(DemandError, match="never clamped") as excinfo:
        price_scenarios(curve, Decimal(100), changes)
    assert excinfo.value.fields == {"price_changes[1].price", "price_changes[2].price"}


def test_base_price_with_non_positive_quantity_is_rejected() -> None:
    with pytest.raises(DemandError) as excinfo:
        price_scenarios(linear("5000", "40"), Decimal(130), (Decimal(0),))
    assert "base_price" in excinfo.value.fields


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ((), "price_changes"),
        ([Decimal("0.1")], "price_changes"),
        ((Decimal(-1),), "price_changes[0]"),
        ((Decimal("-1.5"),), "price_changes[0]"),
        ((Decimal("0.1"), Decimal("0.10")), "price_changes[1]"),
        ((0.1,), "price_changes[0]"),
        ((Decimal("NaN"),), "price_changes[0]"),
    ],
)
def test_price_changes_are_validated(changes: object, field: str) -> None:
    with pytest.raises(DemandError) as excinfo:
        price_scenarios(CURVE, Decimal(100), changes)  # type: ignore[arg-type]
    assert field in excinfo.value.fields


@pytest.mark.parametrize(
    ("curve", "base", "field"),
    [
        ("CURVE", Decimal(100), "curve"),
        (CURVE, Decimal(0), "base_price"),
        (CURVE, 100, "base_price"),
    ],
)
def test_curve_and_base_price_are_validated(curve: object, base: object, field: str) -> None:
    with pytest.raises(DemandError) as excinfo:
        price_scenarios(curve, base, (Decimal(0),))  # type: ignore[arg-type]
    assert field in excinfo.value.fields


def test_scenarios_are_deterministic_and_immutable() -> None:
    changes = (Decimal("-0.07"), Decimal("0.13"))
    first, second = (
        price_scenarios(CURVE, Decimal("98.6"), changes),
        price_scenarios(CURVE, Decimal("98.6"), changes),
    )
    assert first == second
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.base_price = Decimal(1)  # type: ignore[misc]


# --------------------------------------------------------------------------- link to pricing


def _bond_price(settlement: date = date(2024, 1, 15)) -> BondPrice:
    bond = parse_bond(
        {
            "bond_id": "BOND-1",
            "instrument_type": "FIXED_RATE_BULLET",
            "currency": "INR",
            "principal": "1000",
            "issue_date": "2024-01-15",
            "maturity_date": "2026-01-15",
            "coupon_rate": "0.05",
            "coupon_frequency": "ANNUAL",
            "day_count": "ACT_365_FIXED",
            "business_day_convention": "UNADJUSTED",
            "calendar": "WEEKENDS_ONLY",
        }
    )
    calendar = BusinessCalendar(
        calendar_id="WEEKENDS_ONLY",
        weekend_days=frozenset({Weekday.SATURDAY, Weekday.SUNDAY}),
        holidays=frozenset(),
        valid_from=date(1900, 1, 1),
        valid_until=date(2200, 12, 31),
    )
    snapshot = MarketDataSnapshot(
        snapshot_id="SNAP-DEMAND",
        valuation_date=date(2024, 1, 15),
        created_at=datetime(2024, 1, 15, 18, tzinfo=UTC),
        max_observation_age_days=None,
        curves=(
            YieldCurve(
                curve_id="CURVE",
                currency="INR",
                valuation_date=date(2024, 1, 15),
                value_type=CurveValueType.DISCOUNT_FACTOR,
                day_count=DayCountConvention.ACT_365_FIXED,
                source="synthetic",
                nodes=(
                    CurveNode(date(2025, 1, 15), Decimal("0.95")),
                    CurveNode(date(2026, 1, 15), Decimal("0.90")),
                ),
            ),
        ),
    )
    schedule = generate_schedule(bond, calendar)
    return price_bond(bond, schedule, snapshot, curve_id="CURVE", settlement_date=settlement)


def test_demand_price_is_the_clean_price_per_100_from_pricing() -> None:
    price = _bond_price()
    assert demand_price(price, BASIS) == price.clean_price_per_100 == Decimal("99.25")
    analysis = price_scenarios(CURVE, demand_price(price, BASIS), (Decimal(0),))
    assert analysis.base_price == Decimal("99.25")


def test_demand_price_is_clean_not_dirty_when_interest_has_accrued() -> None:
    price = _bond_price(settlement=date(2024, 7, 15))
    assert price.accrued_interest_per_100 > 0
    assert demand_price(price, BASIS) == price.clean_price_per_100
    assert demand_price(price, BASIS) != price.dirty_price_per_100


def test_demand_price_rejects_bad_inputs() -> None:
    price = _bond_price()
    with pytest.raises(DemandError, match="BondPrice"):
        demand_price("99.25", BASIS)  # type: ignore[arg-type]
    with pytest.raises(DemandError, match="unsupported price basis"):
        demand_price(price, "DIRTY_PRICE_PER_100")  # type: ignore[arg-type]
    negative = dataclasses.replace(
        price,
        accrued_interest_per_100=Decimal(200),
        clean_price_per_100=_CTX.subtract(price.dirty_price_per_100, Decimal(200)),
    )
    with pytest.raises(DemandError, match="not positive"):
        demand_price(negative, BASIS)


def test_demand_is_independent_of_pricing_except_the_link() -> None:
    root = pathlib.Path(__file__).resolve().parents[2] / "src" / "engine"

    def imports(path: pathlib.Path) -> set[str]:
        tree = ast.parse(path.read_text())
        return {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        }

    for module in (root / "demand").glob("*.py"):
        pricing = {m for m in imports(module) if m.startswith("engine.pricing")}
        assert not pricing or module.name in {"linking.py"}, module.name
    for module in (root / "pricing").glob("*.py"):
        assert not {m for m in imports(module) if m.startswith("engine.demand")}, module.name
