"""Centralised consistency checks across a collection of market data.

Field-level rules (one observation on its own) live in the model constructors
(``models.py``, ``curves.py``). This module checks how observations relate
to each other and to the valuation context of a snapshot:

* **uniqueness:** one quote per (instrument, quote type), one rate value per
  (rate id, tenor), one curve per curve id. Exact duplicates and conflicting
  values are both rejected, with different messages. Choosing between
  sources is a policy the challenge does not define, so nothing is picked
  silently;
* **no look-ahead:** an observation dated after the valuation date is rejected;
* **staleness:** with an explicit ``max_observation_age_days``, an
  observation older than that many calendar days before the valuation date
  is rejected. There is no built-in default threshold: the caller must pass
  an int, or ``None`` to disable the check explicitly;
* **capture time:** an ``observed_at`` later than the snapshot's
  ``created_at`` is impossible and is rejected;
* **curve dates:** every curve must have the snapshot's valuation date.
  Mixing curves built for different dates is rejected;
* **one currency per instrument:** all quotes for one ``instrument_id`` must
  share a currency;
* **one basis per reference rate:** all tenors of one ``rate_id`` must share
  the currency, compounding and day count. ``unit`` and ``source`` are not
  conventions (a unit converts exactly, a source is provenance) and may
  differ between tenors.

Mixed currencies across *different* instruments are legitimate and allowed:
there is no snapshot-wide currency. Nothing is converted between currencies.
Checking that a bond's currency matches the curve used to price it belongs
to the pricing request (Phase 6).

OPEN CONVENTION DECISION (deferred, F3): look-ahead is checked on the
``observation_date`` only. An ``observed_at`` instant may fall after the
valuation date as long as it precedes ``created_at``. Turning a valuation
*date* into a cutoff *instant* needs a policy (market timezone, close time,
or UTC end of day) that the challenge does not define, so none is assumed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Hashable, Sequence
from datetime import date, datetime
from enum import Enum
from typing import Final, Protocol

from engine.common.validation import IssueCollector
from engine.market_data.curves import YieldCurve
from engine.market_data.models import MarketQuote, RateObservation


class _Keyed(Protocol):
    @property
    def key(self) -> Hashable: ...


def key_label(key: Hashable) -> str:
    return "/".join(key) if isinstance(key, tuple) else str(key)


def check_unique(items: Sequence[_Keyed], collection: str, issues: IssueCollector) -> None:
    groups: dict[Hashable, list[_Keyed]] = defaultdict(list)
    for item in items:
        groups[item.key].append(item)
    for key in sorted(groups, key=key_label):
        group = groups[key]
        if len(group) < 2:
            continue
        label = f"{collection}[{key_label(key)}]"
        if all(item == group[0] for item in group[1:]):
            issues.add(label, f"duplicate entry ({len(group)} identical copies)")
        else:
            issues.add(label, f"conflicting entries ({len(group)} different values for one key)")


def check_observation_dates(
    observations: Sequence[MarketQuote | RateObservation],
    collection: str,
    valuation_date: date,
    max_age_days: int | None,
    issues: IssueCollector,
) -> None:
    for item in observations:
        label = f"{collection}[{key_label(item.key)}].observation_date"
        if item.observation_date > valuation_date:
            issues.add(
                label,
                f"{item.observation_date.isoformat()} is after the valuation date "
                f"{valuation_date.isoformat()} (look-ahead data is not allowed)",
            )
        elif max_age_days is not None:
            age = (valuation_date - item.observation_date).days
            if age > max_age_days:
                issues.add(
                    label,
                    f"stale: {age} days before the valuation date, limit is {max_age_days}",
                )


def check_capture_times(
    observations: Sequence[MarketQuote | RateObservation],
    collection: str,
    created_at: datetime,
    issues: IssueCollector,
) -> None:
    for item in observations:
        if item.observed_at is not None and item.observed_at > created_at:
            issues.add(
                f"{collection}[{key_label(item.key)}].observed_at",
                f"{item.observed_at.isoformat()} is after the snapshot creation time "
                f"{created_at.isoformat()}",
            )


def check_consistent_fields[T](
    items: Sequence[T],
    collection: str,
    group_by: Callable[[T], str],
    member_label: Callable[[T], str],
    fields: Sequence[str],
    issues: IssueCollector,
) -> None:
    """Require every item sharing ``group_by(item)`` to agree on each of ``fields``.

    Reported as ``{collection}[{group}].{field}``, listing each member's value,
    e.g. ``rates[REF-RATE].currency: inconsistent across REF-RATE: 3M=INR, 6M=USD``.
    """
    groups: dict[str, list[T]] = defaultdict(list)
    for item in items:
        groups[group_by(item)].append(item)
    for group in sorted(groups):
        members = sorted(groups[group], key=member_label)
        for field in fields:
            values = {_field_text(getattr(member, field)) for member in members}
            if len(values) > 1:
                listing = ", ".join(
                    f"{member_label(m)}={_field_text(getattr(m, field))}" for m in members
                )
                issues.add(
                    f"{collection}[{group}].{field}",
                    f"inconsistent across {group}: {listing}",
                )


def _field_text(value: object) -> str:
    return value.name if isinstance(value, Enum) else str(value)


def check_instrument_currencies(quotes: Sequence[MarketQuote], issues: IssueCollector) -> None:
    """All quotes for one instrument must use one currency."""
    check_consistent_fields(
        quotes,
        "quotes",
        lambda q: q.instrument_id,
        lambda q: q.quote_type.name,
        ("currency",),
        issues,
    )


RATE_BASIS_FIELDS: Final[tuple[str, ...]] = ("currency", "compounding", "day_count")


def check_rate_series(rates: Sequence[RateObservation], issues: IssueCollector) -> None:
    """All tenors of one reference rate must share currency, compounding and day count."""
    check_consistent_fields(
        rates,
        "rates",
        lambda r: r.rate_id,
        lambda r: str(r.tenor),
        RATE_BASIS_FIELDS,
        issues,
    )


def check_curve_dates(
    curves: Sequence[YieldCurve], valuation_date: date, issues: IssueCollector
) -> None:
    for curve in curves:
        if curve.valuation_date != valuation_date:
            issues.add(
                f"curves[{curve.curve_id}].valuation_date",
                f"{curve.valuation_date.isoformat()} does not match the snapshot valuation date "
                f"{valuation_date.isoformat()}",
            )
