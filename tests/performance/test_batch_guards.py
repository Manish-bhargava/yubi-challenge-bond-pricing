"""Deterministic guards for the batch optimisation (no timing, so never flaky).

If curve reuse were lost, these fail regardless of machine speed: a batch must
convert each curve it uses exactly once, while the reference converts it once
per item that reaches the discounting step, as standalone ``price_bond`` does.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
import workloads

from engine.batch import price_batch, price_batch_reference
from engine.bonds import DayCountConvention
from engine.market_data import CurveNode, CurveValueType, MarketDataSnapshot, YieldCurve
from engine.pricing import DiscountCurve
from engine.schedules import generate_schedule

SNAPSHOT = workloads.snapshot()


def _count_calls(monkeypatch: pytest.MonkeyPatch, target: str, real: object) -> list[object]:
    calls: list[object] = []

    def spy(*args: object, **kwargs: object) -> object:
        calls.append(args[0] if args else None)
        return real(*args, **kwargs)  # type: ignore[operator]

    monkeypatch.setattr(target, spy)
    return calls


def test_batch_converts_each_curve_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _count_calls(
        monkeypatch,
        "engine.pricing.discounting.DiscountCurve.from_yield_curve",
        DiscountCurve.from_yield_curve,
    )
    result = price_batch(workloads.items(200, invalid_every=10), SNAPSHOT, workloads.CALENDARS)
    assert result.succeeded == 180
    converted = sorted(curve.curve_id for curve in calls)  # type: ignore[attr-defined]
    assert converted == sorted([workloads.LARGE_CURVE, workloads.SMALL_CURVE])


def test_reference_converts_the_curve_for_every_priced_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _count_calls(
        monkeypatch,
        "engine.pricing.discounting.DiscountCurve.from_yield_curve",
        DiscountCurve.from_yield_curve,
    )
    items = workloads.items(200, invalid_every=10)
    result = price_batch_reference(items, SNAPSHOT, workloads.CALENDARS)
    # Items with a missing curve or an invalid settlement fail before discounting.
    assert len(calls) == result.succeeded == 180


def test_each_item_generates_its_schedule_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _count_calls(monkeypatch, "engine.batch.pricing.generate_schedule", generate_schedule)
    items = workloads.items(50)
    price_batch(items, SNAPSHOT, workloads.CALENDARS)
    assert calls == [item.bond for item in items]


def test_a_curve_that_fails_to_convert_is_tried_once(monkeypatch: pytest.MonkeyPatch) -> None:
    icma = YieldCurve(
        curve_id="ICMA-CURVE",
        currency="INR",
        valuation_date=workloads.VALUATION,
        value_type=CurveValueType.DISCOUNT_FACTOR,
        day_count=DayCountConvention.ACT_ACT_ICMA,
        source="synthetic",
        nodes=(CurveNode(date(2060, 1, 1), Decimal("0.1")),),
    )
    snapshot = MarketDataSnapshot(
        snapshot_id="SNAP-ICMA",
        valuation_date=workloads.VALUATION,
        created_at=SNAPSHOT.created_at,
        max_observation_age_days=None,
        curves=(*SNAPSHOT.curves, icma),
    )
    calls = _count_calls(
        monkeypatch,
        "engine.pricing.discounting.DiscountCurve.from_yield_curve",
        DiscountCurve.from_yield_curve,
    )
    items = [workloads.item(i, curve_id="ICMA-CURVE") for i in range(12)]
    result = price_batch(items, snapshot, workloads.CALENDARS)
    assert result.failed == 12
    assert len(calls) == 1
