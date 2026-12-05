"""Batch pricing: contract, error isolation, ordering and exact parity with price_bond.

Parity is exact: a successful batch result must equal (and ``repr`` identically
to) the standalone :func:`price_bond` result, and a failed item must carry the
exact error ``price_bond`` raises for that item. No tolerance is used anywhere.
Workloads come from ``tests/performance/workloads.py`` (deterministic, synthetic).
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import subprocess
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import workloads
from hypothesis import given, settings
from hypothesis import strategies as st

from engine.batch import (
    BatchItem,
    BatchItemResult,
    BatchResult,
    ItemFailure,
    price_batch,
    price_batch_reference,
)
from engine.bonds import DayCountConvention, parse_bond
from engine.common.exceptions import (
    BondForgeError,
    MissingMarketDataError,
    PricingError,
    ValidationIssue,
)
from engine.market_data import CurveNode, CurveValueType, MarketDataSnapshot, YieldCurve
from engine.pricing import BondPrice, price_bond
from engine.schedules import StubConvention, generate_schedule

SNAPSHOT = workloads.snapshot()
CALENDARS = workloads.CALENDARS


def standalone(item: BatchItem, snapshot: MarketDataSnapshot = SNAPSHOT) -> BondPrice:
    """What a caller pricing this one item by hand would get (or the error it raises)."""
    calendar = CALENDARS[item.bond.term_sheet.conventions.calendar]
    schedule = generate_schedule(
        item.bond, calendar, stub=item.stub, end_of_month=item.end_of_month
    )
    return price_bond(
        item.bond,
        schedule,
        snapshot,
        curve_id=item.curve_id,
        settlement_date=item.settlement_date,
    )


def assert_matches_standalone(result: BatchItemResult, item: BatchItem) -> None:
    expected: BondPrice | BondForgeError
    try:
        expected = standalone(item)
    except BondForgeError as error:
        expected = error
    if isinstance(expected, BondForgeError):
        assert result.price is None
        assert result.failure == ItemFailure.from_error(expected)
        return
    assert result.failure is None
    assert result.price == expected
    assert repr(result.price) == repr(expected)  # same digits, not just equal values


# --------------------------------------------------------------------------- parity


def test_every_result_matches_standalone_pricing_exactly() -> None:
    items = workloads.items(120, invalid_every=20)
    result = price_batch(items, SNAPSHOT, CALENDARS)
    assert (result.succeeded, result.failed) == (114, 6)
    for item, outcome in zip(items, result.items, strict=True):
        assert_matches_standalone(outcome, item)


def test_reference_and_optimised_batches_are_identical() -> None:
    items = workloads.items(150, invalid_every=25)
    optimised = price_batch(items, SNAPSHOT, CALENDARS)
    reference = price_batch_reference(items, SNAPSHOT, CALENDARS)
    assert optimised == reference
    assert repr(optimised) == repr(reference)


@settings(max_examples=60, deadline=None)
@given(
    st.integers(0, 5000),
    st.sampled_from([workloads.LARGE_CURVE, workloads.SMALL_CURVE]),
    st.integers(-3, 400),
)
def test_property_parity_for_any_item_curve_and_settlement(
    index: int, curve_id: str, offset: int
) -> None:
    item = dataclasses.replace(
        workloads.item(index, curve_id=curve_id),
        settlement_date=workloads.VALUATION + timedelta(days=offset),
    )
    result = price_batch([item], SNAPSHOT, CALENDARS)
    assert_matches_standalone(result.items[0], item)


# --------------------------------------------------------------------------- order and counts


def test_results_keep_input_order_and_identity() -> None:
    items = list(reversed(workloads.items(40, invalid_every=7)))
    result = price_batch(items, SNAPSHOT, CALENDARS)
    assert [r.index for r in result.items] == list(range(40))
    assert [r.bond_id for r in result.items] == [i.bond.bond_id for i in items]
    assert result.succeeded + result.failed == len(items)
    assert result.failed == sum(1 for r in result.items if r.failure is not None)
    assert (result.snapshot_id, result.snapshot_fingerprint) == (
        SNAPSHOT.snapshot_id,
        SNAPSHOT.fingerprint,
    )


def test_batch_is_deterministic_and_leaves_the_snapshot_unchanged() -> None:
    before = SNAPSHOT.fingerprint
    items = workloads.items(60, invalid_every=9)
    first, second = price_batch(items, SNAPSHOT, CALENDARS), price_batch(items, SNAPSHOT, CALENDARS)
    assert first == second
    assert repr(first) == repr(second)
    assert SNAPSHOT.fingerprint == before
    assert workloads.snapshot().fingerprint == before


_DIGEST_SCRIPT = """
import hashlib, sys
sys.path[:0] = sys.argv[1:3]
import workloads
from engine.batch import price_batch
items = workloads.items(80, invalid_every=11)
result = price_batch(items, workloads.snapshot(), workloads.CALENDARS)
print(hashlib.sha256(repr(result).encode()).hexdigest())
"""


def test_results_are_identical_across_processes_and_hash_seeds() -> None:
    # The child imports exactly the engine and workload code this process imported.
    import engine

    paths = [str(Path(engine.__file__).resolve().parents[1]), str(Path(workloads.__file__).parent)]
    root = Path(__file__).resolve().parents[2]
    digests = set()
    for seed in ("0", "1", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        run = subprocess.run(
            [sys.executable, "-I", "-c", _DIGEST_SCRIPT, *paths],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        digests.add(run.stdout.strip())
    local = price_batch(workloads.items(80, invalid_every=11), SNAPSHOT, CALENDARS)
    assert digests == {hashlib.sha256(repr(local).encode()).hexdigest()}


# --------------------------------------------------------------------------- per-item failures


def test_failures_are_isolated_and_reported_with_their_engine_error() -> None:
    items = workloads.items(10)
    items[3] = dataclasses.replace(items[3], curve_id="NO-SUCH-CURVE")
    items[6] = dataclasses.replace(items[6], settlement_date=date(2024, 1, 10))
    result = price_batch(items, SNAPSHOT, CALENDARS)
    assert [r.index for r in result.items if r.failure] == [3, 6]
    missing = result.items[3].failure
    assert missing == ItemFailure("MissingMarketDataError", "missing curve: NO-SUCH-CURVE", ())
    settlement = result.items[6].failure
    assert settlement is not None
    assert settlement.error_type == "SettlementError"
    assert {i.field for i in settlement.issues} == {"settlement_date"}
    assert all(r.price is not None for r in result.items if r.index not in {3, 6})


def test_missing_calendar_fails_only_that_item() -> None:
    items = workloads.items(4)
    bond = parse_bond(
        {
            "bond_id": "OTHER-CAL",
            "instrument_type": "ZERO_COUPON",
            "currency": "INR",
            "principal": "100",
            "issue_date": "2023-05-02",
            "maturity_date": "2026-05-02",
            "day_count": "ACT_365_FIXED",
            "business_day_convention": "FOLLOWING",
            "calendar": "IN_NSE",
        }
    )
    items.append(
        BatchItem(bond=bond, curve_id=workloads.SMALL_CURVE, settlement_date=workloads.SETTLEMENT)
    )
    result = price_batch(items, SNAPSHOT, CALENDARS)
    failure = result.items[4].failure
    assert failure is not None
    assert failure.error_type == "ScheduleError"
    assert "'IN_NSE' was not supplied" in failure.message
    assert result.succeeded == 4


def test_schedule_options_are_passed_through() -> None:
    # Irregular first period: fails without a stub convention, prices with one.
    bond = parse_bond(
        {
            "bond_id": "STUB-1",
            "instrument_type": "FIXED_RATE_BULLET",
            "currency": "INR",
            "principal": "1000",
            "issue_date": "2023-03-01",
            "maturity_date": "2027-07-15",
            "coupon_rate": "0.06",
            "coupon_frequency": "SEMI_ANNUAL",
            "day_count": "ACT_ACT_ICMA",
            "business_day_convention": "UNADJUSTED",
            "calendar": "WEEKENDS_ONLY",
        }
    )
    plain = BatchItem(
        bond=bond, curve_id=workloads.SMALL_CURVE, settlement_date=workloads.SETTLEMENT
    )
    stubbed = dataclasses.replace(plain, stub=StubConvention.SHORT_INITIAL)
    without, with_stub = (
        price_batch([plain], SNAPSHOT, CALENDARS),
        price_batch([stubbed], SNAPSHOT, CALENDARS),
    )
    assert without.items[0].failure is not None
    assert without.items[0].failure.error_type == "ScheduleError"
    assert_matches_standalone(with_stub.items[0], stubbed)
    assert with_stub.items[0].price is not None


@pytest.mark.parametrize(
    ("end_of_month", "next_coupon"), [(True, date(2024, 2, 29)), (False, date(2024, 2, 28))]
)
def test_end_of_month_choice_is_passed_through(end_of_month: bool, next_coupon: date) -> None:
    # 2023-02-28 -> 2027-02-28 needs an explicit end-of-month decision: the batch fails
    # without one and follows each choice exactly as a standalone call does.
    bond = parse_bond(
        {
            "bond_id": "EOM-1",
            "instrument_type": "FIXED_RATE_BULLET",
            "currency": "INR",
            "principal": "1000",
            "issue_date": "2023-02-28",
            "maturity_date": "2027-02-28",
            "coupon_rate": "0.06",
            "coupon_frequency": "SEMI_ANNUAL",
            "day_count": "ACT_365_FIXED",
            "business_day_convention": "MODIFIED_FOLLOWING",
            "calendar": "WEEKENDS_ONLY",
        }
    )
    plain = BatchItem(
        bond=bond, curve_id=workloads.SMALL_CURVE, settlement_date=workloads.SETTLEMENT
    )
    undecided = price_batch([plain], SNAPSHOT, CALENDARS).items[0].failure
    assert undecided is not None
    assert {i.field for i in undecided.issues} == {"end_of_month"}
    chosen = dataclasses.replace(plain, end_of_month=end_of_month)
    result = price_batch([chosen], SNAPSHOT, CALENDARS).items[0]
    assert_matches_standalone(result, chosen)
    assert result.price is not None
    assert result.price.cash_flows[0].cash_flow.accrual_end == next_coupon


def test_an_unusable_curve_fails_every_item_on_it_and_no_other() -> None:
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
    items = [
        workloads.item(i, curve_id="ICMA-CURVE" if i % 3 == 0 else workloads.SMALL_CURVE)
        for i in range(9)
    ]
    result = price_batch(items, snapshot, CALENDARS)
    failed = {r.index for r in result.items if r.failure}
    assert failed == {0, 3, 6}
    messages = {r.failure.message for r in result.items if r.failure}
    assert len(messages) == 1
    assert "cannot be a curve time measure" in messages.pop()
    assert result == price_batch_reference(items, snapshot, CALENDARS)


def test_programming_errors_propagate(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise ZeroDivisionError("a bug, not an engine error")

    monkeypatch.setattr("engine.batch.pricing.generate_schedule", broken)
    with pytest.raises(ZeroDivisionError):
        price_batch(workloads.items(3), SNAPSHOT, CALENDARS)


def test_calendars_are_frozen_when_the_batch_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    calendars = dict(CALENDARS)
    real = generate_schedule

    def mutate_then_generate(*args: object, **kwargs: object) -> object:
        calendars.clear()  # the caller's dict changes mid-batch
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("engine.batch.pricing.generate_schedule", mutate_then_generate)
    result = price_batch(workloads.items(5), SNAPSHOT, calendars)
    assert result.failed == 0


# --------------------------------------------------------------------------- batch-level errors


def test_duplicate_bond_ids_reject_the_batch() -> None:
    items = workloads.items(5)
    items.append(items[1])
    items.append(items[3])
    with pytest.raises(PricingError, match="bond ids must be unique") as excinfo:
        price_batch(items, SNAPSHOT, CALENDARS)
    assert excinfo.value.fields == {"items[5].bond.bond_id", "items[6].bond.bond_id"}


@pytest.mark.parametrize(
    ("items", "field"),
    [
        ([], "items"),
        ((), "items"),
        ("items", "items"),
        (None, "items"),
        ([workloads.item(0), "not an item"], "items[1]"),
    ],
)
def test_invalid_item_lists_reject_the_batch(items: object, field: str) -> None:
    with pytest.raises(PricingError) as excinfo:
        price_batch(items, SNAPSHOT, CALENDARS)  # type: ignore[arg-type]
    assert field in excinfo.value.fields


@pytest.mark.parametrize(
    ("snapshot", "calendars", "field"),
    [
        ("SNAP", CALENDARS, "snapshot"),
        (SNAPSHOT, [CALENDARS["WEEKENDS_ONLY"]], "calendars"),
        (SNAPSHOT, {"OTHER": CALENDARS["WEEKENDS_ONLY"]}, "calendars['OTHER']"),
        (SNAPSHOT, {"WEEKENDS_ONLY": "calendar"}, "calendars['WEEKENDS_ONLY']"),
    ],
)
def test_invalid_snapshot_or_calendars_reject_the_batch(
    snapshot: object, calendars: object, field: str
) -> None:
    with pytest.raises(PricingError) as excinfo:
        price_batch(workloads.items(2), snapshot, calendars)  # type: ignore[arg-type]
    assert field in excinfo.value.fields


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"bond": "SYN-000001"}, "bond"),
        ({"curve_id": 7}, "curve_id"),
        ({"settlement_date": "2024-01-16"}, "settlement_date"),
        ({"stub": "SHORT_INITIAL"}, "stub"),
        ({"end_of_month": "yes"}, "end_of_month"),
    ],
)
def test_batch_item_fields_are_validated(overrides: dict[str, object], field: str) -> None:
    valid = workloads.item(1)
    fields = {f.name: getattr(valid, f.name) for f in dataclasses.fields(valid)} | overrides
    with pytest.raises(PricingError) as excinfo:
        BatchItem(**fields)
    assert field in excinfo.value.fields


# --------------------------------------------------------------------------- result models


def test_item_result_needs_exactly_one_of_price_and_failure() -> None:
    price = standalone(workloads.item(0))
    failure = ItemFailure("SettlementError", "x", ())
    with pytest.raises(PricingError):
        BatchItemResult(0, "SYN-000000", price, failure)
    with pytest.raises(PricingError):
        BatchItemResult(0, "SYN-000000", None, None)


def test_batch_result_validates_its_items() -> None:
    ok = BatchItemResult(0, "A", None, ItemFailure("E", "m", ()))
    later = BatchItemResult(1, "B", None, ItemFailure("E", "m", ()))
    with pytest.raises(PricingError, match="input order"):
        BatchResult("S", "sha256:x", (later, ok))
    with pytest.raises(PricingError, match="tuple of BatchItemResult"):
        BatchResult("S", "sha256:x", [ok])  # type: ignore[arg-type]
    assert BatchResult("S", "sha256:x", (ok, later)).failed == 2


def test_item_failure_keeps_structured_issues() -> None:
    error = PricingError([ValidationIssue("curve.currency", "mixed")])
    assert ItemFailure.from_error(error) == ItemFailure(
        "PricingError", "invalid pricing input: curve.currency: mixed", error.issues
    )
    missing = MissingMarketDataError("curve", "X")
    assert ItemFailure.from_error(missing).issues == ()
