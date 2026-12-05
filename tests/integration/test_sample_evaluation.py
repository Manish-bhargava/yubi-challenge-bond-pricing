"""The sample evaluation, verified independently of the CLI and of the new parsers.

Every expected value here comes either from the existing Phase 2-8 public APIs
(``parse_bond``, ``parse_snapshot``, ``BusinessCalendar``, ``generate_schedule``,
``price_bond``, ``price_batch`` and the Phase 7 demand functions), called directly
on the sample's raw values, or from a hand calculation with exact fractions.
The CLI output must match them exactly (same canonical text), with no tolerance.
This is what makes the committed regression output trustworthy: it is accepted
only because these checks pass, not because the CLI produced it.
"""

from __future__ import annotations

import contextlib
import io
import json
from datetime import date
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from cli.main import main
from engine.batch import BatchItem, price_batch
from engine.bonds import parse_bond
from engine.demand import (
    ConstantElasticityDemand,
    DemandObservation,
    LinearDemand,
    PriceBasis,
    Provenance,
    QuantityUnit,
    arc_elasticity,
    evaluate,
    price_scenarios,
)
from engine.market_data import parse_snapshot
from engine.market_data.models import canonical_decimal
from engine.pricing import BondPrice, price_bond
from engine.schedules import BusinessCalendar, StubConvention, Weekday, generate_schedule

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_PATH = ROOT / "data" / "sample" / "evaluation.json"
RAW: dict[str, Any] = json.loads(SAMPLE_PATH.read_text())
CTX = Context(prec=34, rounding=ROUND_HALF_EVEN)

SNAPSHOT = parse_snapshot(
    RAW["market_data"]["snapshot"],
    max_observation_age_days=RAW["market_data"]["max_observation_age_days"],
)
CALENDARS = {
    raw["calendar_id"]: BusinessCalendar(
        calendar_id=raw["calendar_id"],
        weekend_days=frozenset(Weekday[d] for d in raw["weekend_days"]),
        holidays=frozenset(date.fromisoformat(d) for d in raw["holidays"]),
        valid_from=date.fromisoformat(raw["valid_from"]),
        valid_until=date.fromisoformat(raw["valid_until"]),
    )
    for raw in RAW["calendars"]
}


def exact(value: Fraction) -> str:
    return canonical_decimal(CTX.divide(Decimal(value.numerator), Decimal(value.denominator)))


def batch_item(raw: dict[str, Any]) -> BatchItem:
    pricing = raw["pricing"]
    stub = pricing.get("stub")
    return BatchItem(
        bond=parse_bond(raw["term_sheet"]),
        curve_id=pricing["curve_id"],
        settlement_date=date.fromisoformat(pricing["settlement_date"]),
        stub=None if stub is None else StubConvention[stub],
        end_of_month=pricing.get("end_of_month"),
    )


def standalone(item: BatchItem) -> BondPrice:
    calendar = CALENDARS[item.bond.term_sheet.conventions.calendar]
    schedule = generate_schedule(
        item.bond, calendar, stub=item.stub, end_of_month=item.end_of_month
    )
    return price_bond(
        item.bond, schedule, SNAPSHOT, curve_id=item.curve_id, settlement_date=item.settlement_date
    )


@pytest.fixture(scope="module")
def result() -> dict[str, Any]:
    """The CLI's stdout for the sample (capsys is function-scoped, so stdout is redirected)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        assert main(["evaluate", str(SAMPLE_PATH)]) == 0
    return json.loads(out.getvalue())  # type: ignore[no-any-return]


# --------------------------------------------------------------------------- pricing parity


def test_snapshot_identity_matches_the_phase_3_parser(result: dict[str, Any]) -> None:
    assert result["snapshot"] == {
        "snapshot_id": SNAPSHOT.snapshot_id,
        "fingerprint": SNAPSHOT.fingerprint,
        "valuation_date": SNAPSHOT.valuation_date.isoformat(),
    }


def test_every_price_equals_standalone_price_bond_exactly(result: dict[str, Any]) -> None:
    items = [batch_item(raw) for raw in RAW["items"]]
    batch = price_batch(items, SNAPSHOT, CALENDARS)
    for item, outcome, written in zip(items, batch.items, result["items"], strict=True):
        expected = standalone(item)
        assert outcome.price == expected  # Phase 8 batch == Phase 6 single-bond
        price = written["price"]
        assert written["bond_id"] == expected.bond_id
        assert price["currency"] == expected.currency
        assert price["curve_id"] == expected.curve_id
        assert price["settlement_date"] == expected.settlement_date.isoformat()
        assert price["settlement_discount_factor"] == canonical_decimal(
            expected.settlement_discount_factor
        )
        assert price["amounts"] == {
            "dirty_price": canonical_decimal(expected.dirty_price),
            "accrued_interest": canonical_decimal(expected.accrued_interest),
            "clean_price": canonical_decimal(expected.clean_price),
        }
        assert price["per_100_face"] == {
            "dirty_price": canonical_decimal(expected.dirty_price_per_100),
            "accrued_interest": canonical_decimal(expected.accrued_interest_per_100),
            "clean_price": canonical_decimal(expected.clean_price_per_100),
        }
        assert len(price["cash_flows"]) == len(expected.cash_flows)
        for flow, valued in zip(price["cash_flows"], expected.cash_flows, strict=True):
            assert flow["sequence"] == valued.cash_flow.sequence
            assert flow["payment_date"] == valued.cash_flow.payment_date.isoformat()
            assert flow["amount"] == canonical_decimal(valued.cash_flow.amount)
            assert flow["discount_factor"] == canonical_decimal(valued.discount_factor)
            assert flow["present_value"] == canonical_decimal(valued.present_value)


# --------------------------------------------------------------------------- hand calculations


def per_100(result: dict[str, Any], bond_id: str) -> dict[str, str]:
    item = next(i for i in result["items"] if i["bond_id"] == bond_id)
    return item["price"]["per_100_face"]  # type: ignore[no-any-return]


def test_zero_coupon_on_a_curve_node_is_the_discount_factor(result: dict[str, Any]) -> None:
    # Settles on the valuation date (DF = 1) and matures on the 2026-01-15 node (DF 0.874).
    assert per_100(result, "SYN-ZC-2026") == {
        "dirty_price": "87.4",
        "accrued_interest": "0",
        "clean_price": "87.4",
    }


def test_annual_bond_with_every_flow_on_a_node(result: dict[str, Any]) -> None:
    # 30/360 annual coupons of 7 on 2025, 2026 and 2027-01-15, all curve nodes.
    dirty = (
        Fraction("7") * Fraction("0.935")
        + Fraction(7) * Fraction("0.874")
        + Fraction(107) * Fraction("0.816")
    )
    assert dirty == Fraction("99.975")
    assert per_100(result, "SYN-FX-2027-ANN")["dirty_price"] == exact(dirty)


def test_short_initial_stub_accrued_interest(result: dict[str, Any]) -> None:
    # ACT/360, 6.9%: 2024-01-10 to settlement 2024-01-16 is 6 days.
    accrued = Fraction("0.069") * Fraction(6, 360) * 100
    assert per_100(result, "SYN-FX-2031-STUB")["accrued_interest"] == exact(accrued)


def test_holiday_moves_a_coupon_payment(result: dict[str, Any]) -> None:
    # 2024-04-24 is a synthetic holiday in SYNTH_HOLIDAYS; FOLLOWING pays on 2024-04-25.
    item = next(i for i in result["items"] if i["bond_id"] == "SYN-FX-2034-SA")
    first = item["price"]["cash_flows"][0]
    assert (first["contractual_date"], first["payment_date"]) == ("2024-04-24", "2024-04-25")


def test_linear_demand_at_the_engine_price(result: dict[str, Any]) -> None:
    demand = result["items"][0]["demand"]
    point = demand["model"]["point"]
    price = Fraction("87.4")
    quantity = Fraction(60_000_000) - Fraction(400_000) * price
    assert quantity == 25_040_000
    assert point["price"] == "87.4"
    assert point["quantity"] == exact(quantity)
    assert point["elasticity"]["value"] == exact(-Fraction(400_000) * price / quantity)
    assert point["elasticity"]["classification"] == "ELASTIC"
    scenario = demand["scenarios"]["points"][0]  # change -0.02
    scenario_price = price * Fraction("0.98")
    scenario_quantity = Fraction(60_000_000) - Fraction(400_000) * scenario_price
    assert scenario["price"] == exact(scenario_price)
    assert scenario["quantity"] == exact(scenario_quantity)
    assert scenario["quantity_change"] == exact((scenario_quantity - quantity) / quantity)


def test_arc_elasticity_by_hand(result: dict[str, Any]) -> None:
    # Midpoint formula: ((Q2 - Q1)(P1 + P2)) / ((P2 - P1)(Q1 + Q2)).
    arc = result["items"][0]["demand"]["arc_elasticities"][0]
    p1, q1 = Fraction("86.50"), Fraction(26_000_000)
    p2, q2 = Fraction("87.50"), Fraction(24_500_000)
    assert arc["elasticity"]["value"] == exact(((q2 - q1) * (p1 + p2)) / ((p2 - p1) * (q1 + q2)))
    assert arc["elasticity"]["provenance"] == "ASSUMED"


def test_constant_elasticity_is_its_parameter(result: dict[str, Any]) -> None:
    demand = result["items"][1]["demand"]
    assert demand["model"]["point"]["elasticity"]["value"] == "-1.2"
    assert {p["elasticity"]["value"] for p in demand["scenarios"]["points"]} == {"-1.2"}


# --------------------------------------------------------------------------- demand parity


def observation(raw: dict[str, Any], bond_id: str, unit: QuantityUnit) -> DemandObservation:
    return DemandObservation(
        instrument_id=bond_id,
        price=Decimal(raw["price"]),
        price_basis=PriceBasis.CLEAN_PRICE_PER_100,
        quantity=Decimal(raw["quantity"]),
        quantity_unit=unit,
        observation_date=date.fromisoformat(raw["observation_date"]),
        source=raw["source"],
        provenance=Provenance[raw["provenance"]],
    )


def test_demand_results_equal_the_phase_7_functions(result: dict[str, Any]) -> None:
    for raw, written in zip(RAW["items"], result["items"], strict=True):
        if "demand" not in raw:
            assert written["demand"] == {"status": "not_run", "reason": "not_requested"}
            continue
        spec, bond_id = raw["demand"], raw["term_sheet"]["bond_id"]
        unit = QuantityUnit[spec["quantity_unit"]]
        demand = written["demand"]
        assert demand["status"] == "ok"
        observations = [observation(o, bond_id, unit) for o in spec.get("observations", [])]
        expected_arcs = [arc_elasticity(a, b).elasticity for a, b in pairwise(observations)]
        assert [a["elasticity"]["value"] for a in demand["arc_elasticities"]] == [
            canonical_decimal(e.value) for e in expected_arcs
        ]
        if "model" not in spec:
            assert demand["model"] is None
            continue
        model_spec = spec["model"]
        common = {
            "instrument_id": bond_id,
            "price_basis": PriceBasis.CLEAN_PRICE_PER_100,
            "quantity_unit": unit,
        }
        model = (
            LinearDemand(
                intercept=Decimal(model_spec["intercept"]),
                slope=Decimal(model_spec["slope"]),
                **common,
            )
            if model_spec["type"] == "LINEAR"
            else ConstantElasticityDemand(
                scale=Decimal(model_spec["scale"]),
                elasticity_parameter=Decimal(model_spec["elasticity_parameter"]),
                **common,
            )
        )
        base = standalone(batch_item(raw)).clean_price_per_100
        point = evaluate(model, base)
        assert demand["model"]["point"]["quantity"] == canonical_decimal(point.quantity)
        assert demand["model"]["point"]["elasticity"]["value"] == canonical_decimal(
            point.elasticity.value
        )
        changes = tuple(Decimal(c) for c in spec["scenarios"]["price_changes"])
        scenarios = price_scenarios(model, base, changes)
        assert [p["quantity"] for p in demand["scenarios"]["points"]] == [
            canonical_decimal(p.quantity) for p in scenarios.points
        ]
        assert [p["quantity_change"] for p in demand["scenarios"]["points"]] == [
            canonical_decimal(p.quantity_change) for p in scenarios.points
        ]
