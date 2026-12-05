"""Batch pricing: many bonds against one immutable market-data snapshot.

Contract (approved)
-------------------
* **Inputs.** A non-empty sequence of :class:`BatchItem` (a validated
  :class:`~engine.bonds.Bond`, the curve to price on, the settlement date and
  the schedule options of :func:`~engine.schedules.generate_schedule`), one
  :class:`~engine.market_data.MarketDataSnapshot` and the business calendars
  the bonds refer to, keyed by calendar id.
* **Batch-level errors** (:class:`PricingError`, raised before any pricing,
  every problem reported at once): an empty or non-sequence item list, an item
  that is not a :class:`BatchItem`, duplicate bond ids, a snapshot of the
  wrong type, or calendars that are not a mapping of matching
  :class:`~engine.schedules.BusinessCalendar` by id.
* **Item-level failures.** Any :class:`BondForgeError` raised while pricing one
  item is recorded on that item (type, message, field issues) and the batch
  continues. Nothing is skipped: every input has exactly one result, in input
  order, and ``succeeded + failed == len(items)``. Any other exception is a
  programming error and propagates.
* **Exact parity.** Each item is priced by the same function as
  :func:`~engine.pricing.price_bond`
  (:func:`~engine.pricing.valuation.price_bond_using`), so every successful
  result equals the single-bond result exactly, and every failure is the error
  ``price_bond`` would raise for that item.

Reuse: each curve the batch uses is converted to a
:class:`~engine.pricing.DiscountCurve` once, from this batch's snapshot only,
and reused for every item on that curve. A conversion that fails is recorded
once and reported for each item on that curve. Nothing is cached between
batches. There is no concurrency: items are priced one after another, in order.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType

from engine.bonds.models import Bond
from engine.common.exceptions import (
    BondForgeError,
    DomainValidationError,
    PricingError,
    ScheduleError,
    ValidationIssue,
)
from engine.common.validation import IssueCollector, check_instance, check_plain_date
from engine.market_data.curves import YieldCurve
from engine.market_data.snapshots import MarketDataSnapshot
from engine.pricing.discounting import DiscountCurve
from engine.pricing.valuation import BondPrice, price_bond_using
from engine.schedules.calendars import BusinessCalendar
from engine.schedules.generator import StubConvention, generate_schedule


@dataclass(frozen=True, slots=True, kw_only=True)
class BatchItem:
    """One bond to price. ``stub`` and ``end_of_month`` mean what they mean in
    :func:`~engine.schedules.generate_schedule` (``None`` there means "not given")."""

    bond: Bond
    curve_id: str
    settlement_date: date
    stub: StubConvention | None = None
    end_of_month: bool | None = None

    def __post_init__(self) -> None:
        issues = IssueCollector(PricingError)
        check_instance(self.bond, Bond, "bond", issues)
        check_instance(self.curve_id, str, "curve_id", issues)
        check_plain_date(self.settlement_date, "settlement_date", issues)
        if self.stub is not None:
            check_instance(self.stub, StubConvention, "stub", issues)
        if self.end_of_month is not None and not isinstance(self.end_of_month, bool):
            issues.add("end_of_month", f"must be True, False or None, got {self.end_of_month!r}")
        issues.raise_if_any()


@dataclass(frozen=True, slots=True)
class ItemFailure:
    """Why one item could not be priced: the engine error, as structured data."""

    error_type: str
    message: str
    issues: tuple[ValidationIssue, ...]

    @classmethod
    def from_error(cls, error: BondForgeError) -> ItemFailure:
        issues = error.issues if isinstance(error, DomainValidationError) else ()
        return cls(type(error).__name__, str(error), issues)


@dataclass(frozen=True, slots=True)
class BatchItemResult:
    """The outcome for the item at ``index``: exactly one of ``price`` and ``failure``."""

    index: int
    bond_id: str
    price: BondPrice | None
    failure: ItemFailure | None

    def __post_init__(self) -> None:
        if (self.price is None) == (self.failure is None):
            raise PricingError(
                [ValidationIssue("price", "exactly one of price and failure must be set")]
            )

    @property
    def succeeded(self) -> bool:
        return self.price is not None


@dataclass(frozen=True, slots=True)
class BatchResult:
    snapshot_id: str
    snapshot_fingerprint: str
    items: tuple[BatchItemResult, ...]

    def __post_init__(self) -> None:
        issues = IssueCollector(PricingError)
        if not isinstance(self.items, tuple) or not all(
            isinstance(item, BatchItemResult) for item in self.items
        ):
            issues.add("items", "must be a tuple of BatchItemResult")
        elif [item.index for item in self.items] != list(range(len(self.items))):
            issues.add("items", "must be in input order, indexed 0..n-1")
        issues.raise_if_any()

    @property
    def succeeded(self) -> int:
        return sum(1 for item in self.items if item.succeeded)

    @property
    def failed(self) -> int:
        return len(self.items) - self.succeeded


def price_batch(
    items: Sequence[BatchItem],
    snapshot: MarketDataSnapshot,
    calendars: Mapping[str, BusinessCalendar],
) -> BatchResult:
    """Price every item against ``snapshot`` (see module doc for the contract)."""
    return _run(items, snapshot, calendars, _discount_curves_once())


def price_batch_reference(
    items: Sequence[BatchItem],
    snapshot: MarketDataSnapshot,
    calendars: Mapping[str, BusinessCalendar],
) -> BatchResult:
    """The unoptimised reference: identical to :func:`price_batch` except that every
    item converts its curve again, exactly as a standalone :func:`price_bond` call does.

    It exists to measure the optimisation and to prove parity; use :func:`price_batch`.
    """
    return _run(items, snapshot, calendars, DiscountCurve.from_yield_curve)


def _run(
    items: Sequence[BatchItem],
    snapshot: MarketDataSnapshot,
    calendars: Mapping[str, BusinessCalendar],
    discount_curve: Callable[[YieldCurve], DiscountCurve],
) -> BatchResult:
    frozen_calendars = _validate_batch(items, snapshot, calendars)
    results = tuple(
        _price_item(index, item, snapshot, frozen_calendars, discount_curve)
        for index, item in enumerate(items)
    )
    return BatchResult(snapshot.snapshot_id, snapshot.fingerprint, results)


def _validate_batch(
    items: object, snapshot: object, calendars: object
) -> Mapping[str, BusinessCalendar]:
    issues = IssueCollector(PricingError)
    check_instance(snapshot, MarketDataSnapshot, "snapshot", issues)
    frozen: dict[str, BusinessCalendar] = {}
    if not isinstance(calendars, Mapping):
        issues.add("calendars", "must be a mapping of calendar id to BusinessCalendar")
    else:
        for key, calendar in calendars.items():
            if not isinstance(calendar, BusinessCalendar) or calendar.calendar_id != key:
                issues.add(f"calendars[{key!r}]", "must be the BusinessCalendar with that id")
            else:
                frozen[key] = calendar
    sequence: Sequence[object] = (
        items if isinstance(items, Sequence) and not isinstance(items, str | bytes) else ()
    )
    if not sequence:
        issues.add("items", "must be a non-empty sequence of BatchItem")
    seen: dict[str, int] = {}
    for index, item in enumerate(sequence):
        if not isinstance(item, BatchItem):
            issues.add(f"items[{index}]", "must be a BatchItem")
        elif item.bond.bond_id in seen:
            issues.add(
                f"items[{index}].bond.bond_id",
                f"{item.bond.bond_id} is already items[{seen[item.bond.bond_id]}]; "
                "bond ids must be unique",
            )
        else:
            seen[item.bond.bond_id] = index
    issues.raise_if_any()
    return MappingProxyType(frozen)


def _discount_curves_once() -> Callable[[YieldCurve], DiscountCurve]:
    """A builder that converts each curve of one batch once, remembering failures too."""
    built: dict[str, DiscountCurve | BondForgeError] = {}

    def build(curve: YieldCurve) -> DiscountCurve:
        if curve.curve_id not in built:
            try:
                built[curve.curve_id] = DiscountCurve.from_yield_curve(curve)
            except BondForgeError as error:
                built[curve.curve_id] = error
        result = built[curve.curve_id]
        if isinstance(result, BondForgeError):
            raise result
        return result

    return build


def _price_item(
    index: int,
    item: BatchItem,
    snapshot: MarketDataSnapshot,
    calendars: Mapping[str, BusinessCalendar],
    discount_curve: Callable[[YieldCurve], DiscountCurve],
) -> BatchItemResult:
    try:
        calendar_id = item.bond.term_sheet.conventions.calendar
        calendar = calendars.get(calendar_id)
        if calendar is None:
            raise ScheduleError(
                [ValidationIssue("calendar", f"calendar {calendar_id!r} was not supplied")]
            )
        schedule = generate_schedule(
            item.bond, calendar, stub=item.stub, end_of_month=item.end_of_month
        )
        price = price_bond_using(
            item.bond,
            schedule,
            snapshot,
            curve_id=item.curve_id,
            settlement_date=item.settlement_date,
            discount_curve=discount_curve,
        )
    except BondForgeError as error:
        return BatchItemResult(index, item.bond.bond_id, None, ItemFailure.from_error(error))
    return BatchItemResult(index, item.bond.bond_id, price, None)
