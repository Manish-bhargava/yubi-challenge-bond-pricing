"""Immutable, fingerprinted market-data snapshots.

Every pricing run will use one explicit snapshot, so a result can always be
traced to the exact market data behind it.

Design
------
* A snapshot is a frozen dataclass of tuples of frozen models. It cannot be
  modified after construction, and no method changes it. To "update" market
  data you build a new snapshot; the old one is untouched.
* Construction validates every rule: field-level rules in the models,
  collection-level rules in ``validation.py``. An invalid snapshot cannot exist.
* Collections are stored in canonical order (quotes by instrument and quote
  type, rates by rate id and tenor, curves by curve id), so input order never
  changes the snapshot.
* ``created_at`` must be passed in explicitly. The engine never reads the
  clock, so the same inputs always produce the same snapshot.
* Missing data is never substituted. ``quote()``, ``rate()`` and ``curve()``
  raise :class:`MissingMarketDataError` instead of falling back to anything.

Fingerprint algorithm (``FINGERPRINT_SCHEMA``)
----------------------------------------------
1. Build the canonical *content*: the schema id, the valuation date, and the
   canonical form of every quote, rate and curve, in canonical order.
   Canonical form means:
   * enums by name;
   * dates in ISO 8601;
   * timestamps converted to UTC ISO 8601 (the same instant always gives the
     same text, whatever offset it was given in);
   * Decimals normalised to plain notation, so ``100``, ``100.0`` and
     ``1E+2`` all become ``"100"``, and ``-0``/``0.00`` become ``"0"``.
     Scale and the sign of zero have no economic meaning.
2. Serialise it as JSON with sorted keys, no whitespace and ASCII-only output.
   That is independent of dict insertion order and of Python's per-process
   hash seed.
3. Take the SHA-256 of the UTF-8 bytes and write it as ``sha256:<64 hex chars>``.

**Included** (economically or traceably relevant): every observation field,
including the source, the unit *as given* and the capture timestamp, plus
the valuation date. So ``5 PERCENT`` and ``0.05 DECIMAL_FRACTION`` give
different fingerprints even though they are economically equal: they are
different source records.

**Excluded:** ``snapshot_id`` and ``created_at`` (labels for a snapshot, not
its content), and ``max_observation_age_days`` (the validation policy that
was applied, recorded for traceability). Re-snapshotting identical data
therefore reproduces the fingerprint. Python's built-in ``hash()`` is never
used, because it is randomised per process.

**Scope of the guarantee.** The fingerprint verifies the canonical market-data
*content*, not every piece of snapshot metadata. ``parse_snapshot`` detects
any change to an observation, a curve or the valuation date, but an edited
``snapshot_id``, ``created_at`` or staleness limit still parses (it is still
validated: ``created_at`` must not precede any capture time). It is a content
checksum, not a signature: anyone who changes the content can recompute it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Final

from engine.common.exceptions import (
    MarketDataValidationError,
    MissingMarketDataError,
    ValidationIssue,
)
from engine.common.validation import (
    IssueCollector,
    attempt,
    check_aware_timestamp,
    check_mapping_keys,
    check_plain_date,
    parse_date,
    parse_timestamp,
    prefix_issues,
)
from engine.market_data.curves import YieldCurve, parse_yield_curve
from engine.market_data.models import (
    MarketQuote,
    QuoteType,
    RateObservation,
    Tenor,
    check_reference_id,
    parse_market_quote,
    parse_rate_observation,
    require_mapping,
    timestamp_text,
)
from engine.market_data.validation import (
    check_capture_times,
    check_curve_dates,
    check_instrument_currencies,
    check_observation_dates,
    check_rate_series,
    check_unique,
)

# v2: canonical decimals use plain notation ("100", not "1E+2") and -0 is "0".
FINGERPRINT_SCHEMA: Final[str] = "bondforge.market-data-snapshot/v2"
FINGERPRINT_PATTERN: Final[re.Pattern[str]] = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketDataSnapshot:
    snapshot_id: str
    valuation_date: date
    created_at: datetime
    max_observation_age_days: int | None
    quotes: tuple[MarketQuote, ...] = ()
    rates: tuple[RateObservation, ...] = ()
    curves: tuple[YieldCurve, ...] = ()
    fingerprint: str = field(init=False)

    def __post_init__(self) -> None:
        issues = IssueCollector(MarketDataValidationError)
        check_reference_id(self.snapshot_id, "snapshot_id", issues)
        valuation_ok = check_plain_date(self.valuation_date, "valuation_date", issues)
        created_ok = check_aware_timestamp(self.created_at, "created_at", issues)
        max_age = self.max_observation_age_days
        if max_age is not None and (
            isinstance(max_age, bool) or not isinstance(max_age, int) or max_age < 0
        ):
            issues.add(
                "max_observation_age_days",
                f"must be a non-negative int, or None to disable staleness checks explicitly, "
                f"got {max_age!r}",
            )
            max_age = None
        quotes = _typed_items(self.quotes, MarketQuote, "quotes", issues)
        rates = _typed_items(self.rates, RateObservation, "rates", issues)
        curves = _typed_items(self.curves, YieldCurve, "curves", issues)
        if quotes is not None and rates is not None and curves is not None:
            if not (quotes or rates or curves):
                issues.add("snapshot", "must contain at least one quote, rate or curve")
            check_unique(quotes, "quotes", issues)
            check_unique(rates, "rates", issues)
            check_unique(curves, "curves", issues)
            check_instrument_currencies(quotes, issues)
            check_rate_series(rates, issues)
            if valuation_ok:
                check_observation_dates(quotes, "quotes", self.valuation_date, max_age, issues)
                check_observation_dates(rates, "rates", self.valuation_date, max_age, issues)
                check_curve_dates(curves, self.valuation_date, issues)
            if created_ok:
                check_capture_times(quotes, "quotes", self.created_at, issues)
                check_capture_times(rates, "rates", self.created_at, issues)
        issues.raise_if_any()
        if quotes is None or rates is None or curves is None:  # pragma: no cover
            raise AssertionError("unreachable: invalid collections always raise above")
        # Canonical order and a content fingerprint (frozen, hence object.__setattr__).
        object.__setattr__(self, "quotes", tuple(sorted(quotes, key=lambda q: q.key)))
        object.__setattr__(self, "rates", tuple(sorted(rates, key=lambda r: r.key)))
        object.__setattr__(self, "curves", tuple(sorted(curves, key=lambda c: c.key)))
        object.__setattr__(self, "fingerprint", _fingerprint(self.content(canonical=True)))

    # ----------------------------------------------------------------- lookups (no fallback)

    def quote(self, instrument_id: str, quote_type: QuoteType) -> MarketQuote:
        for item in self.quotes:
            if item.instrument_id == instrument_id and item.quote_type is quote_type:
                return item
        raise MissingMarketDataError("quote", f"{instrument_id}/{quote_type.name}")

    def rate(self, rate_id: str, tenor: Tenor) -> RateObservation:
        for item in self.rates:
            if item.rate_id == rate_id and item.tenor == tenor:
                return item
        raise MissingMarketDataError("rate", f"{rate_id}/{tenor}")

    def curve(self, curve_id: str) -> YieldCurve:
        for item in self.curves:
            if item.curve_id == curve_id:
                return item
        raise MissingMarketDataError("curve", curve_id)

    @property
    def sources(self) -> tuple[str, ...]:
        """Every source referenced by the snapshot, sorted, for traceability."""
        sources = {item.source for item in self.quotes}
        sources.update(item.source for item in self.rates)
        sources.update(item.source for item in self.curves)
        return tuple(sorted(sources))

    # ----------------------------------------------------------------- serialisation

    def content(self, *, canonical: bool) -> dict[str, Any]:
        """The market-data content: exactly what the fingerprint covers."""
        return {
            "schema": FINGERPRINT_SCHEMA,
            "valuation_date": self.valuation_date.isoformat(),
            "quotes": [q.to_dict(canonical=canonical) for q in self.quotes],
            "rates": [r.to_dict(canonical=canonical) for r in self.rates],
            "curves": [c.to_dict(canonical=canonical) for c in self.curves],
        }

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready representation; ``parse_snapshot`` turns it back into an equal snapshot."""
        data = self.content(canonical=False)
        data.update(
            snapshot_id=self.snapshot_id,
            created_at=timestamp_text(self.created_at, canonical=False),
            fingerprint=self.fingerprint,
        )
        return data


def _typed_items[T](
    items: object, expected: type[T], collection: str, issues: IssueCollector
) -> tuple[T, ...] | None:
    if not isinstance(items, (tuple, list)):
        issues.add(
            collection, f"must be a sequence of {expected.__name__}, got {type(items).__name__}"
        )
        return None
    bad = [i for i, item in enumerate(items) if not isinstance(item, expected)]
    for i in bad:
        issues.add(f"{collection}[{i}]", f"must be a {expected.__name__}")
    return None if bad else tuple(items)


def _fingerprint(content: Mapping[str, Any]) -> str:
    payload = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- parser

_SNAPSHOT_REQUIRED: Final = frozenset({"snapshot_id", "valuation_date", "created_at"})
# "schema" and "fingerprint" are accepted so to_dict() output parses back. They
# are checked against the recomputed values, never trusted blindly.
_SNAPSHOT_OPTIONAL: Final = frozenset({"quotes", "rates", "curves", "schema", "fingerprint"})


def parse_snapshot(raw: object, *, max_observation_age_days: int | None) -> MarketDataSnapshot:
    """Parse a snapshot from untrusted input.

    ``max_observation_age_days`` is a keyword-only argument with no default.
    The staleness policy is always an explicit decision by the caller.
    """
    data = require_mapping(raw, "snapshot")
    issues = IssueCollector(MarketDataValidationError)
    check_mapping_keys(data, _SNAPSHOT_REQUIRED, _SNAPSHOT_OPTIONAL, issues)
    if "schema" in data and data["schema"] != FINGERPRINT_SCHEMA:
        issues.add(
            "schema", f"unsupported schema {data['schema']!r}, expected {FINGERPRINT_SCHEMA!r}"
        )
    quotes = _parse_collection(data, "quotes", parse_market_quote, issues)
    rates = _parse_collection(data, "rates", parse_rate_observation, issues)
    curves = _parse_collection(data, "curves", parse_yield_curve, issues)
    valuation_date = parse_date(data, "valuation_date", issues)
    created_at = parse_timestamp(data, "created_at", issues)
    # Collections that failed to parse were already reported item by item; the
    # snapshot's follow-on complaint about their placeholder value is skipped.
    failed = {
        name
        for name, parsed in (("quotes", quotes), ("rates", rates), ("curves", curves))
        if parsed is None
    }
    reported = issues.fields | failed
    snapshot = attempt(
        lambda: MarketDataSnapshot(
            snapshot_id=data.get("snapshot_id"),  # type: ignore[arg-type]
            valuation_date=valuation_date,  # type: ignore[arg-type]
            created_at=created_at,  # type: ignore[arg-type]
            max_observation_age_days=max_observation_age_days,
            quotes=quotes,  # type: ignore[arg-type]
            rates=rates,  # type: ignore[arg-type]
            curves=curves,  # type: ignore[arg-type]
        ),
        issues,
        skip=reported,
    )
    if "fingerprint" in data:
        claimed = data["fingerprint"]
        if not isinstance(claimed, str):
            issues.add(
                "fingerprint",
                f"must be a string 'sha256:<64 lower-case hex digits>', "
                f"got {type(claimed).__name__}",
            )
        elif FINGERPRINT_PATTERN.fullmatch(claimed) is None:
            issues.add(
                "fingerprint",
                f"must have the form 'sha256:<64 lower-case hex digits>', got {claimed!r}",
            )
        elif snapshot is not None and claimed != snapshot.fingerprint:
            issues.add(
                "fingerprint",
                f"does not match the content: given {claimed!r}, computed {snapshot.fingerprint!r}",
            )
    issues.raise_if_any()
    if snapshot is None:  # pragma: no cover - raise_if_any() raises whenever snapshot is None
        raise AssertionError("unreachable")
    return snapshot


def _parse_collection[T](
    data: Mapping[object, object],
    collection: str,
    parse_item: Callable[[object], T],
    issues: IssueCollector,
) -> tuple[T, ...] | None:
    if collection not in data:
        return ()
    raw_items = data[collection]
    if not isinstance(raw_items, Sequence) or isinstance(raw_items, (str, bytes)):
        issues.add(collection, f"must be a list, got {type(raw_items).__name__}")
        return None
    parsed: list[T] = []
    failed = False
    for i, raw_item in enumerate(raw_items):
        try:
            parsed.append(parse_item(raw_item))
        except MarketDataValidationError as exc:
            # Top-level item errors (e.g. "quote: must be a mapping") collapse to the index.
            issues.extend(
                [
                    ValidationIssue(f"{collection}[{i}]", issue.message)
                    if issue.field in {"quote", "rate", "curve"}
                    else prefixed
                    for issue, prefixed in zip(
                        exc.issues, prefix_issues(exc.issues, f"{collection}[{i}]."), strict=True
                    )
                ]
            )
            failed = True
    return None if failed else tuple(parsed)
