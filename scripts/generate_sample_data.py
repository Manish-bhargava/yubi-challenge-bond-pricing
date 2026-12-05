"""Write a deterministic, synthetic evaluation input of any size (out-of-sample and stress data).

    python scripts/generate_sample_data.py --items 1000 --output /tmp/stress.json
    python scripts/generate_sample_data.py --items 50 --invalid-every 10 --demand-every 5 -o in.json

The bonds, curves and calendar come from ``tests/performance/workloads.py`` (the
Phase 8 benchmark workload): fixed-rate and zero-coupon bonds of 2 to 30 years
mixing every coupon frequency, day count and business-day convention, on a
129-node zero curve and a 10-node discount-factor curve. Every value is a
function of the item index, so the same arguments always give the same file.
All data is synthetic and the file says so in its ``description``.

* ``--invalid-every K``: one item in K is invalid on purpose (alternately a
  missing curve and a settlement date before the valuation date).
* ``--demand-every K``: one item in K carries an ASSUMED constant-elasticity
  demand model and price scenarios (the parameters are illustrative).

Standard library only; the written file is plain ``bondforge-evaluation/1`` JSON.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests" / "performance")]

import workloads  # noqa: E402

from engine.batch import BatchItem  # noqa: E402
from engine.bonds import Bond  # noqa: E402
from engine.schedules import BusinessCalendar  # noqa: E402

SCHEMA_VERSION = "bondforge-evaluation/1"


def build(items: int, *, invalid_every: int = 0, demand_every: int = 0) -> dict[str, Any]:
    if items < 1:
        raise ValueError("items must be at least 1")
    return {
        "schema_version": SCHEMA_VERSION,
        "description": (
            f"SYNTHETIC generated data ({items} items, invalid_every={invalid_every}, "
            f"demand_every={demand_every}) from tests/performance/workloads.py; "
            "not real market data, holidays or securities."
        ),
        "market_data": {
            "max_observation_age_days": None,
            "snapshot": workloads.snapshot().to_dict(),
        },
        "calendars": [calendar_dict(c) for c in workloads.CALENDARS.values()],
        "items": [
            item_dict(i, workloads.item(i, invalid_every=invalid_every), demand_every)
            for i in range(items)
        ],
    }


def item_dict(index: int, item: BatchItem, demand_every: int) -> dict[str, Any]:
    data: dict[str, Any] = {
        "term_sheet": term_sheet_dict(item.bond),
        "pricing": {
            "curve_id": item.curve_id,
            "settlement_date": item.settlement_date.isoformat(),
        },
    }
    if demand_every and index % demand_every == 0:
        data["demand"] = {
            "price_basis": "CLEAN_PRICE_PER_100",
            "quantity_unit": "FACE_AMOUNT",
            "model": {
                "type": "CONSTANT_ELASTICITY",
                "scale": "5000000000",
                "elasticity_parameter": f"-{1 + index % 3}.{index % 10}",
            },
            "scenarios": {"price_changes": ["-0.02", "0.02"]},
        }
    return data


def term_sheet_dict(bond: Bond) -> dict[str, str]:
    """The term-sheet input that ``parse_bond`` turns back into an equal bond."""
    sheet = bond.term_sheet
    data = {
        "bond_id": bond.bond_id,
        "instrument_type": sheet.instrument_type.name,
        "currency": sheet.currency,
        "principal": str(sheet.principal),
        "issue_date": sheet.issue_date.isoformat(),
        "maturity_date": sheet.maturity_date.isoformat(),
        "day_count": sheet.conventions.day_count.name,
        "business_day_convention": sheet.conventions.business_day_convention.name,
        "calendar": sheet.conventions.calendar,
        "redemption_percent": str(sheet.redemption_percent),
    }
    if sheet.coupon_rate is not None and sheet.coupon_frequency is not None:
        data["coupon_rate"] = str(sheet.coupon_rate)
        data["coupon_frequency"] = sheet.coupon_frequency.name
    return data


def calendar_dict(calendar: BusinessCalendar) -> dict[str, Any]:
    return {
        "calendar_id": calendar.calendar_id,
        "weekend_days": [day.name for day in sorted(calendar.weekend_days)],
        "holidays": [day.isoformat() for day in sorted(calendar.holidays)],
        "valid_from": calendar.valid_from.isoformat(),
        "valid_until": calendar.valid_until.isoformat(),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--items", type=int, required=True)
    parser.add_argument("--invalid-every", type=int, default=0)
    parser.add_argument("--demand-every", type=int, default=0)
    parser.add_argument("-o", "--output", type=Path, required=True)
    args = parser.parse_args(argv)
    document = build(args.items, invalid_every=args.invalid_every, demand_every=args.demand_every)
    args.output.write_text(json.dumps(document, indent=2) + "\n", encoding="ascii")
    return 0


if __name__ == "__main__":
    sys.exit(main())
