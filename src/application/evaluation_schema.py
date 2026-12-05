"""The evaluation input document, schema ``bondforge-evaluation/1``.

One JSON object (UTF-8, no byte-order mark)::

    {"schema_version": "bondforge-evaluation/1",
     "description":    "optional free text, e.g. 'synthetic sample data'",
     "market_data":    {"max_observation_age_days": 5 | null, "snapshot": {<schema v2 snapshot>}},
     "calendars":      [{<calendar>}, ...],
     "items":          [{"term_sheet": {...}, "pricing": {...}, "demand": {...}}, ...]}

* ``snapshot`` is exactly what :func:`~engine.market_data.parse_snapshot`
  accepts; the staleness limit must be stated (``null`` disables it explicitly).
* ``calendars`` use :func:`~engine.schedules.parse_calendar`.
* ``term_sheet`` uses :func:`~engine.bonds.parse_bond`.
* ``pricing``: ``curve_id`` and ``settlement_date`` (required), ``stub`` (a
  ``StubConvention`` name) and ``end_of_month`` (true/false), passed to the
  schedule generator only when given.
* ``demand`` (optional): see :mod:`application.demand_service`.

Numbers: decimals are written as JSON strings (``"0.075"``). A JSON number
with a fraction or exponent, ``NaN`` and ``Infinity`` are rejected, because
decoding them would go through binary floating point. Integers may be bare
where the engine accepts integers. Duplicate keys and unknown keys are rejected.

Errors are split in two:

* **Whole-document errors** (:class:`EvaluationInputError`): unreadable JSON,
  wrong schema version, wrong structure, invalid market data or calendars,
  no items, or duplicate bond ids. Nothing is priced.
* **Item errors**: a bad ``term_sheet`` (stage ``term_sheet``) or ``pricing``
  block (stage ``pricing_input``) fails that item only; a bad ``demand`` block
  (stage ``demand_input``) fails that item's demand analysis only. An item
  reports the first pricing-side stage that failed. Demand inputs are checked
  whenever the term sheet is valid, because the instrument is the bond.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from typing import Final, NoReturn

from application.demand_service import DemandRequest, parse_demand_request
from application.errors import EvaluationInputError, json_type
from application.market_data_service import load_calendars, load_market_data
from engine.batch import BatchItem, ItemFailure
from engine.bonds import Bond, parse_bond
from engine.common.exceptions import BondForgeError, PricingError, ValidationIssue
from engine.common.validation import (
    IssueCollector,
    attempt,
    check_mapping_keys,
    parse_date,
    parse_enum,
)
from engine.market_data import MarketDataSnapshot
from engine.schedules import BusinessCalendar, StubConvention

INPUT_SCHEMA_VERSION: Final = "bondforge-evaluation/1"

_DOCUMENT_REQUIRED: Final = frozenset({"schema_version", "market_data", "calendars", "items"})
_DOCUMENT_OPTIONAL: Final = frozenset({"description"})
_ITEM_REQUIRED: Final = frozenset({"term_sheet", "pricing"})
_ITEM_OPTIONAL: Final = frozenset({"demand"})
_PRICING_REQUIRED: Final = frozenset({"curve_id", "settlement_date"})
_PRICING_OPTIONAL: Final = frozenset({"stub", "end_of_month"})


@dataclass(frozen=True, slots=True)
class StageFailure:
    """An engine error, and the stage of the workflow where it happened."""

    stage: str
    failure: ItemFailure

    @classmethod
    def of(cls, stage: str, error: BondForgeError) -> StageFailure:
        return cls(stage, ItemFailure.from_error(error))


@dataclass(frozen=True, slots=True)
class InputItem:
    """One input item. ``batch_item`` is set exactly when ``failure`` is not.

    ``demand`` is ``None`` when no demand block was given, a request when it is
    valid, and a ``demand_input`` failure when it is not. It is also ``None``
    when the term sheet failed, because then the instrument is unknown.
    """

    index: int
    bond_id: str | None
    batch_item: BatchItem | None
    failure: StageFailure | None
    demand_requested: bool
    demand: DemandRequest | StageFailure | None


@dataclass(frozen=True, slots=True)
class EvaluationInput:
    snapshot: MarketDataSnapshot
    calendars: Mapping[str, BusinessCalendar]
    items: tuple[InputItem, ...]


class _RejectedJsonError(ValueError):
    pass


def read_document(data: bytes) -> object:
    """Decode the input bytes as strict JSON (see module doc)."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        _fail("input", f"is not valid UTF-8 (byte {error.start})")
    if text.startswith("\ufeff"):
        _fail("input", "starts with a byte-order mark; save it as UTF-8 without one")
    try:
        return json.loads(
            text,
            object_pairs_hook=_unique_keys,
            parse_float=_reject_float,
            parse_constant=_reject_constant,
        )
    except _RejectedJsonError as error:
        _fail("input", str(error))
    except json.JSONDecodeError as error:
        _fail(
            "input", f"is not valid JSON: {error.msg} (line {error.lineno}, column {error.colno})"
        )
    except (ValueError, RecursionError) as error:
        _fail("input", f"is not usable JSON: {error}")


def parse_document(raw: object) -> EvaluationInput:
    """Validate a decoded document; whole-document problems raise :class:`EvaluationInputError`."""
    issues = IssueCollector(EvaluationInputError)
    if not isinstance(raw, Mapping):
        _fail("input", f"must be a JSON object, got {json_type(raw)}")
    version = raw.get("schema_version")
    if version != INPUT_SCHEMA_VERSION:
        # Other versions may have another structure, so nothing else is checked.
        _fail("schema_version", f"must be {INPUT_SCHEMA_VERSION!r}, got {version!r}")
    check_mapping_keys(raw, _DOCUMENT_REQUIRED, _DOCUMENT_OPTIONAL, issues)
    if "description" in raw and not isinstance(raw["description"], str):
        issues.add("description", f"must be a string, got {json_type(raw['description'])}")
    snapshot = calendars = None
    if "market_data" in raw:
        try:
            snapshot = load_market_data(raw["market_data"])
        except EvaluationInputError as error:
            issues.extend(error.issues)
    if "calendars" in raw:
        try:
            calendars = load_calendars(raw["calendars"])
        except EvaluationInputError as error:
            issues.extend(error.issues)
    raw_items = _item_objects(raw.get("items"), issues) if "items" in raw else []
    issues.raise_if_any()
    items = tuple(_parse_item(index, item) for index, item in enumerate(raw_items))
    return EvaluationInput(snapshot, calendars, items)  # type: ignore[arg-type]


def select_bonds(document: EvaluationInput, bond_ids: Collection[str]) -> EvaluationInput:
    """Only the items for ``bond_ids``, in input order (their input index is kept).

    Raises ``KeyError`` naming any requested id that is not in the document.
    """
    present = {item.bond_id for item in document.items}
    missing = sorted(set(bond_ids) - present)
    if missing:
        raise KeyError(", ".join(missing))
    wanted = set(bond_ids)
    return replace(document, items=tuple(i for i in document.items if i.bond_id in wanted))


# --------------------------------------------------------------------------- document structure


def _item_objects(raw: object, issues: IssueCollector) -> list[Mapping[object, object]]:
    if not isinstance(raw, list) or not raw:
        issues.add("items", f"must be a non-empty list of item objects, got {json_type(raw)}")
        return []
    seen: dict[str, int] = {}
    for index, item in enumerate(raw):
        prefix = f"items[{index}]."
        if not isinstance(item, Mapping):
            issues.add(f"items[{index}]", f"must be an object, got {json_type(item)}")
            continue
        check_mapping_keys(item, _ITEM_REQUIRED, _ITEM_OPTIONAL, issues, prefix=prefix)
        bond_id = _raw_bond_id(item)
        if bond_id is None:
            continue
        if bond_id in seen:
            issues.add(
                f"{prefix}term_sheet.bond_id",
                f"{bond_id} is already items[{seen[bond_id]}]; bond ids must be unique",
            )
        else:
            seen[bond_id] = index
    return raw


def _raw_bond_id(item: Mapping[object, object]) -> str | None:
    term_sheet = item.get("term_sheet")
    if isinstance(term_sheet, Mapping) and isinstance(term_sheet.get("bond_id"), str):
        return term_sheet["bond_id"]  # type: ignore[no-any-return]
    return None


# --------------------------------------------------------------------------- items


def _parse_item(index: int, raw: Mapping[object, object]) -> InputItem:
    bond_id = _raw_bond_id(raw)
    requested = "demand" in raw
    try:
        bond = parse_bond(raw["term_sheet"])
    except BondForgeError as error:
        return InputItem(
            index, bond_id, None, StageFailure.of("term_sheet", error), requested, None
        )
    demand: DemandRequest | StageFailure | None = None
    if requested:
        try:
            demand = parse_demand_request(raw["demand"], bond.bond_id)
        except BondForgeError as error:
            demand = StageFailure.of("demand_input", error)
    try:
        batch_item = _batch_item(bond, raw["pricing"])
    except BondForgeError as error:
        failure = StageFailure.of("pricing_input", error)
        return InputItem(index, bond.bond_id, None, failure, requested, demand)
    return InputItem(index, bond.bond_id, batch_item, None, requested, demand)


def _batch_item(bond: Bond, raw: object) -> BatchItem:
    issues = IssueCollector(PricingError)
    if not isinstance(raw, Mapping):
        issues.add("pricing", f"must be an object, got {json_type(raw)}")
        issues.raise_if_any()
    data: Mapping[object, object] = raw  # type: ignore[assignment]
    check_mapping_keys(data, _PRICING_REQUIRED, _PRICING_OPTIONAL, issues)
    settlement = parse_date(data, "settlement_date", issues)
    stub = parse_enum(StubConvention, data, "stub", issues)
    item = attempt(
        lambda: BatchItem(
            bond=bond,
            curve_id=data.get("curve_id"),  # type: ignore[arg-type]
            settlement_date=settlement,  # type: ignore[arg-type]
            stub=stub,
            end_of_month=data.get("end_of_month"),  # type: ignore[arg-type]
        ),
        issues,
        skip=issues.fields,
    )
    issues.raise_if_any()
    if item is None:  # pragma: no cover - raise_if_any() raises whenever item is None
        raise AssertionError("unreachable")
    return item


# --------------------------------------------------------------------------- strict JSON


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _RejectedJsonError(f"has the key {key!r} twice in one object")
        result[key] = value
    return result


def _reject_float(text: str) -> NoReturn:
    raise _RejectedJsonError(
        f'contains the JSON number {text}; write decimal values as strings, e.g. "{text}", '
        "so they are never converted through binary floating point"
    )


def _reject_constant(text: str) -> NoReturn:
    raise _RejectedJsonError(f"contains {text}, which is not a valid number")


def _fail(field: str, message: str) -> NoReturn:
    raise EvaluationInputError([ValidationIssue(field, message)])
