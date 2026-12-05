"""Market data and calendars of an evaluation input, built with the engine parsers.

Both are whole-document inputs: if either is invalid, nothing can be priced, so
the problems are raised as :class:`EvaluationInputError` with field paths
rooted at the document (``market_data.snapshot.curves[0].nodes[2].value``).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from application.errors import EvaluationInputError, json_type
from engine.common.exceptions import BondForgeError, DomainValidationError, ValidationIssue
from engine.common.validation import IssueCollector, check_mapping_keys, prefix_issues
from engine.market_data import MarketDataSnapshot, parse_snapshot
from engine.schedules import BusinessCalendar, parse_calendar

_MARKET_DATA_FIELDS: Final = frozenset({"max_observation_age_days", "snapshot"})
_STALENESS_FIELD: Final = "max_observation_age_days"


def load_market_data(raw: object) -> MarketDataSnapshot:
    """The snapshot, validated with an explicitly stated staleness limit (int or null)."""
    if not isinstance(raw, Mapping):
        raise EvaluationInputError(
            [ValidationIssue("market_data", f"must be an object, got {json_type(raw)}")]
        )
    data: Mapping[object, object] = raw
    issues = IssueCollector(EvaluationInputError)
    check_mapping_keys(data, _MARKET_DATA_FIELDS, (), issues, prefix="market_data.")
    issues.raise_if_any()
    try:
        return parse_snapshot(
            data["snapshot"],
            max_observation_age_days=data[_STALENESS_FIELD],  # type: ignore[arg-type]
        )
    except DomainValidationError as error:
        issues.extend([_market_data_issue(issue) for issue in error.issues])
    except BondForgeError as error:  # pragma: no cover - parse_snapshot raises validation errors
        issues.add("market_data.snapshot", str(error))
    issues.raise_if_any()
    raise AssertionError("unreachable")  # pragma: no cover


def load_calendars(raw: object) -> Mapping[str, BusinessCalendar]:
    """Calendars keyed by id, in a read-only mapping. Duplicate ids are rejected."""
    if not isinstance(raw, list):
        raise EvaluationInputError(
            [
                ValidationIssue(
                    "calendars", f"must be a list of calendar objects, got {json_type(raw)}"
                )
            ]
        )
    issues = IssueCollector(EvaluationInputError)
    calendars: dict[str, BusinessCalendar] = {}
    first: dict[str, int] = {}
    for index, item in enumerate(raw):
        prefix = f"calendars[{index}]."
        try:
            calendar = parse_calendar(item)
        except DomainValidationError as error:
            issues.extend(prefix_issues(error.issues, prefix))
            continue
        if calendar.calendar_id in first:
            issues.add(
                f"{prefix}calendar_id",
                f"{calendar.calendar_id} is already calendars[{first[calendar.calendar_id]}]; "
                "calendar ids must be unique",
            )
            continue
        first[calendar.calendar_id] = index
        calendars[calendar.calendar_id] = calendar
    issues.raise_if_any()
    return MappingProxyType(calendars)


def _market_data_issue(issue: ValidationIssue) -> ValidationIssue:
    # The staleness limit sits next to the snapshot in the document, not inside it.
    if issue.field == _STALENESS_FIELD:
        return ValidationIssue(f"market_data.{_STALENESS_FIELD}", issue.message)
    if issue.field == "snapshot":
        return ValidationIssue("market_data.snapshot", issue.message)
    return ValidationIssue(f"market_data.snapshot.{issue.field}", issue.message)
