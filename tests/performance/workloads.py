"""Deterministic synthetic batch-pricing workloads (shared by tests and benchmarks).

Every value is a function of the item index, so a workload of a given size is
identical on every run and machine. No randomness is used. All data is
synthetic.

Snapshot: valuation 2024-01-15 with two INR curves that reach 2056:

* ``INR-ZERO-Q``: 129 quarterly zero-rate nodes (percent, semi-annual compounding);
* ``INR-DF-10``: 10 discount-factor nodes at 1, 2, 3, 5, 7, 10, 15, 20, 25 and 32 years.

Bonds: fixed-rate bullets mixing all four coupon frequencies, all five day
counts and all five business-day conventions, maturities of 2 to 30 years from
2023, and every tenth bond a zero-coupon bond. Coupon days are 1-10 or 20-27 of
the month, so no schedule needs a stub or an end-of-month decision and no
settlement on 2024-01-16 falls inside a coupon-entitlement window. Settlement is
2024-01-16 for all valid items.

``invalid_every``: one item in that many is invalid on purpose (alternately a
missing curve and a settlement date before the valuation date), so failures are
measured too.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Final

from engine.batch import BatchItem
from engine.bonds import DayCountConvention, parse_bond
from engine.market_data import (
    Compounding,
    CurveNode,
    CurveValueType,
    MarketDataSnapshot,
    ValueUnit,
    YieldCurve,
)
from engine.schedules import BusinessCalendar, Weekday

VALUATION: Final = date(2024, 1, 15)
SETTLEMENT: Final = date(2024, 1, 16)
LARGE_CURVE: Final = "INR-ZERO-Q"
SMALL_CURVE: Final = "INR-DF-10"

CALENDARS: Final = {
    "WEEKENDS_ONLY": BusinessCalendar(
        calendar_id="WEEKENDS_ONLY",
        weekend_days=frozenset({Weekday.SATURDAY, Weekday.SUNDAY}),
        holidays=frozenset(),
        valid_from=date(1900, 1, 1),
        valid_until=date(2200, 12, 31),
    )
}

_FREQUENCIES: Final = ("ANNUAL", "SEMI_ANNUAL", "QUARTERLY", "MONTHLY")
_DAY_COUNTS: Final = (
    "ACT_365_FIXED",
    "ACT_360",
    "THIRTY_360_BOND_BASIS",
    "THIRTY_E_360",
    "ACT_ACT_ICMA",
)
_ADJUSTMENTS: Final = (
    "UNADJUSTED",
    "FOLLOWING",
    "MODIFIED_FOLLOWING",
    "PRECEDING",
    "MODIFIED_PRECEDING",
)
_COUPON_DAYS: Final = (*range(1, 11), *range(20, 28))


def snapshot() -> MarketDataSnapshot:
    zero = YieldCurve(
        curve_id=LARGE_CURVE,
        currency="INR",
        valuation_date=VALUATION,
        value_type=CurveValueType.ZERO_RATE,
        day_count=DayCountConvention.ACT_365_FIXED,
        source="synthetic",
        unit=ValueUnit.PERCENT,
        compounding=Compounding.SEMI_ANNUAL,
        nodes=tuple(
            CurveNode(VALUATION + timedelta(days=91 * k), Decimal("6.5") + Decimal(k % 9) / 20)
            for k in range(1, 130)
        ),
    )
    years = (1, 2, 3, 5, 7, 10, 15, 20, 25, 32)
    factors = (
        "0.935",
        "0.875",
        "0.818",
        "0.713",
        "0.622",
        "0.507",
        "0.358",
        "0.252",
        "0.178",
        "0.11",
    )
    discount = YieldCurve(
        curve_id=SMALL_CURVE,
        currency="INR",
        valuation_date=VALUATION,
        value_type=CurveValueType.DISCOUNT_FACTOR,
        day_count=DayCountConvention.ACT_365_FIXED,
        source="synthetic",
        nodes=tuple(
            CurveNode(VALUATION.replace(year=VALUATION.year + y), Decimal(f))
            for y, f in zip(years, factors, strict=True)
        ),
    )
    return MarketDataSnapshot(
        snapshot_id="SNAP-BENCH-2024-01-15",
        valuation_date=VALUATION,
        created_at=datetime(2024, 1, 15, 18, 0, tzinfo=UTC),
        max_observation_age_days=None,
        curves=(zero, discount),
    )


def item(index: int, *, curve_id: str | None = None, invalid_every: int = 0) -> BatchItem:
    month = 1 + index % 12
    day = _COUPON_DAYS[index % len(_COUPON_DAYS)]
    years = 2 + index % 29
    zero_coupon = index % 10 == 9
    raw: dict[str, object] = {
        "bond_id": f"SYN-{index:06d}",
        "instrument_type": "ZERO_COUPON" if zero_coupon else "FIXED_RATE_BULLET",
        "currency": "INR",
        "principal": str(100_000 * (1 + index % 50)),
        "issue_date": date(2023, month, day).isoformat(),
        "maturity_date": date(2023 + years, month, day).isoformat(),
        "day_count": "ACT_365_FIXED" if zero_coupon else _DAY_COUNTS[index % 5],
        "business_day_convention": _ADJUSTMENTS[(index // 5) % 5],
        "calendar": "WEEKENDS_ONLY",
    }
    if not zero_coupon:
        raw["coupon_rate"] = f"0.{40 + index % 45:03d}"  # 4.0% to 8.4%
        raw["coupon_frequency"] = _FREQUENCIES[(index // 3) % 4]
    chosen = curve_id or (LARGE_CURVE if index % 2 == 0 else SMALL_CURVE)
    settlement = SETTLEMENT
    if invalid_every and index % invalid_every == invalid_every - 1:
        if (index // invalid_every) % 2 == 0:
            chosen = "MISSING-CURVE"
        else:
            settlement = VALUATION - timedelta(days=5)
    return BatchItem(bond=parse_bond(raw), curve_id=chosen, settlement_date=settlement)


def items(size: int, *, curve_id: str | None = None, invalid_every: int = 0) -> list[BatchItem]:
    return [item(i, curve_id=curve_id, invalid_every=invalid_every) for i in range(size)]
