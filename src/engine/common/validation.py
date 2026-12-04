"""Shared validation and parsing primitives used by every engine domain.

The bond domain (Phase 2) and the market-data domain (Phase 3) both validate
typed models and parse untrusted mappings. The generic pieces live here so
each rule is written once:

* :class:`IssueCollector` gathers every problem and raises one
  :class:`DomainValidationError` subclass listing all of them;
* ``check_*`` functions validate already-typed values (used by model
  constructors);
* ``parse_*`` functions convert raw input values into typed ones (used by
  parsers). They do not apply domain rules; the model constructors do.

Numbers always go through the central precision policy
(``engine.common.precision``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from typing import Final

from engine.common.exceptions import DomainValidationError, NumericPolicyError, ValidationIssue
from engine.common.precision import to_decimal

_ZERO_OFFSET_SUFFIXES: Final[frozenset[str]] = frozenset({"+00:00", "-00:00"})

ISO_DATE_PATTERN: Final[re.Pattern[str]] = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# ISO 8601 date and time with a REQUIRED offset ("Z" or +HH:MM). A timestamp
# without an offset is ambiguous, so it is rejected rather than guessed.
ISO_TIMESTAMP_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?"
    r"(?:Z|[+-][0-9]{2}:[0-9]{2})"
)


class IssueCollector:
    """Accumulates validation issues, then raises them all as ``error_type``."""

    __slots__ = ("_error_type", "_issues")

    def __init__(self, error_type: type[DomainValidationError]) -> None:
        self._error_type = error_type
        self._issues: list[ValidationIssue] = []

    def add(self, field: str, message: str) -> None:
        self._issues.append(ValidationIssue(field, message))

    def extend(self, issues: tuple[ValidationIssue, ...] | list[ValidationIssue]) -> None:
        self._issues.extend(issues)

    @property
    def fields(self) -> frozenset[str]:
        return frozenset(issue.field for issue in self._issues)

    def raise_if_any(self) -> None:
        if self._issues:
            raise self._error_type(self._issues)


# --------------------------------------------------------------------------- typed-value checks


def check_instance(value: object, expected: type, field: str, issues: IssueCollector) -> bool:
    if not isinstance(value, expected):
        issues.add(field, f"must be a {expected.__name__}, got {type(value).__name__}")
        return False
    return True


def check_plain_date(value: object, field: str, issues: IssueCollector) -> bool:
    # datetime is a subclass of date. A time component has no meaning for a
    # calendar date, so it is rejected rather than silently truncated.
    if isinstance(value, datetime) or not isinstance(value, date):
        issues.add(field, "must be a calendar date (datetime.date, without a time)")
        return False
    return True


def check_aware_timestamp(value: object, field: str, issues: IssueCollector) -> bool:
    """Require a timezone-aware datetime. Naive timestamps are ambiguous and rejected."""
    if not isinstance(value, datetime) or value.utcoffset() is None:
        issues.add(field, "must be a timezone-aware datetime (naive timestamps are ambiguous)")
        return False
    return True


def check_policy_decimal(value: object, field: str, issues: IssueCollector) -> Decimal | None:
    """Require a Decimal that satisfies the central precision policy.

    The value must already be a Decimal: models do not convert strings or ints.
    The policy itself (finite, at most 34 significant digits, exponent range) is
    not restated here. It is delegated to ``to_decimal``, the same function the
    parsers use, so direct and parsed construction cannot diverge.
    """
    if not isinstance(value, Decimal):
        issues.add(field, f"must be a Decimal, got {type(value).__name__}")
        return None
    try:
        return to_decimal(value, field=field)
    except NumericPolicyError as exc:
        issues.add(field, exc.reason)
        return None


def check_positive_decimal(value: object, field: str, issues: IssueCollector) -> Decimal | None:
    number = check_policy_decimal(value, field, issues)
    if number is not None and number <= 0:
        issues.add(field, f"must be positive, got {number}")
        return None
    return number


def check_identifier(
    value: object, pattern: re.Pattern[str], description: str, field: str, issues: IssueCollector
) -> bool:
    """Identifiers are validated exactly as given and never altered (see callers' policy)."""
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        issues.add(field, f"must be {description}")
        return False
    return True


# --------------------------------------------------------------------------- raw-input parsing


def check_mapping_keys(
    raw: Mapping[object, object],
    required: Collection[str],
    optional: Collection[str],
    issues: IssueCollector,
    *,
    prefix: str = "",
) -> None:
    """Report unknown keys (to catch typos) and each missing required key."""
    known = set(required) | set(optional)
    for key in sorted(map(str, raw.keys() - known)):
        issues.add(f"{prefix}{key}", "unknown field")
    for key in sorted(set(required) - raw.keys()):
        issues.add(f"{prefix}{key}", "is required")


def parse_decimal(
    raw: Mapping[object, object],
    field: str,
    issues: IssueCollector,
    *,
    default: str | None = None,
) -> Decimal | None:
    if field not in raw:
        return None if default is None else to_decimal(default, field=field)
    try:
        return to_decimal(raw[field], field=field)
    except NumericPolicyError as exc:
        issues.add(field, exc.reason)
        return None


def parse_date(raw: Mapping[object, object], field: str, issues: IssueCollector) -> date | None:
    if field not in raw:
        return None
    value = raw[field]
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or ISO_DATE_PATTERN.fullmatch(value) is None:
        issues.add(field, f"must be a date string in YYYY-MM-DD format, got {value!r}")
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        issues.add(field, f"is not a valid calendar date: {value!r}")
        return None


def parse_timestamp(
    raw: Mapping[object, object], field: str, issues: IssueCollector
) -> datetime | None:
    """Parse a strict ISO 8601 timestamp with an explicit UTC offset.

    The offset is kept as given, which preserves the source representation.
    Aware datetimes compare and hash by instant, so ``10:00+05:30`` equals
    ``04:30Z``. Fingerprints normalise to UTC.
    """
    if field not in raw:
        return None
    value = raw[field]
    if isinstance(value, datetime):
        return value  # awareness is checked by the model
    if not isinstance(value, str) or ISO_TIMESTAMP_PATTERN.fullmatch(value) is None:
        issues.add(
            field,
            "must be an ISO 8601 timestamp with an explicit offset, "
            f"e.g. '2024-01-15T10:30:00Z', got {value!r}",
        )
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        issues.add(field, f"is not a valid timestamp: {value!r}")
        return None
    suffix = value[-6:]
    if suffix in _ZERO_OFFSET_SUFFIXES:
        # fromisoformat gives "Z" and "+00:00" the same tzinfo (UTC). A named
        # zero-offset timezone records which spelling the source used, so
        # format_timestamp can write it back unchanged. The instant is identical.
        return parsed.replace(tzinfo=timezone(timedelta(0), suffix))
    return parsed


def format_timestamp(value: datetime) -> str:
    """Write a timestamp in its source spelling (the inverse of ``parse_timestamp``).

    * ``datetime.UTC`` (what ``parse_timestamp`` gives for a ``Z`` suffix) is
      written with ``Z``;
    * a zero offset spelled ``+00:00`` or ``-00:00`` at parse time keeps that spelling;
    * any other offset is written as ISO 8601 with that offset.

    Only the text differs between these spellings: equality, ordering and
    hashing of aware datetimes use the instant, and fingerprints use UTC.
    """
    text = value.isoformat()
    if value.tzinfo is UTC:
        return text.removesuffix("+00:00") + "Z"
    name = value.tzname()
    if value.utcoffset() == timedelta(0) and name in _ZERO_OFFSET_SUFFIXES:
        return text.removesuffix("+00:00") + name
    return text


def parse_enum[E: Enum](
    enum_type: type[E], raw: Mapping[object, object], field: str, issues: IssueCollector
) -> E | None:
    if field not in raw:
        return None
    value = raw[field]
    if isinstance(value, str) and value in enum_type.__members__:
        return enum_type.__members__[value]
    issues.add(field, f"must be one of {enum_names(enum_type)}, got {value!r}")
    return None


def enum_names(enum_type: type[Enum]) -> str:
    return ", ".join(enum_type.__members__)


def attempt[T](
    factory: Callable[[], T], issues: IssueCollector, *, skip: frozenset[str]
) -> T | None:
    """Build a model, merging its issues except for fields already reported by the parser."""
    try:
        return factory()
    except DomainValidationError as exc:
        issues.extend([issue for issue in exc.issues if issue.field not in skip])
        return None


def prefix_issues(issues: tuple[ValidationIssue, ...], prefix: str) -> list[ValidationIssue]:
    """Re-root nested issues, e.g. ``value`` -> ``quotes[3].value``."""
    return [ValidationIssue(f"{prefix}{issue.field}", issue.message) for issue in issues]
