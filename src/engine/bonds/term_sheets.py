"""Parse untrusted term-sheet input (for example decoded JSON) into a validated :class:`Bond`.

Parsing is kept separate from validation (claude.md section 6). This module only
*converts* raw values into typed ones:

* numbers go through the central precision policy (:func:`to_decimal`), so
  floats, NaN/Infinity and malformed numerals are rejected;
* dates must be strict ``YYYY-MM-DD`` strings (or ``datetime.date``);
* conventions must be exact enum names.

Every domain rule (positive principal, maturity after issue, coupon
consistency, ...) lives in ``models.py`` and is reused here, never restated.
Problems from both layers are merged, so one call reports every issue it can find.

Input schema (flat mapping; keys are case-sensitive; unknown keys are rejected)
-----------------------------------------------------------------------------
=========================  ========  ===============================================
key                        required  value
=========================  ========  ===============================================
bond_id                    yes       str, 1-64 chars
instrument_type            yes       "FIXED_RATE_BULLET" | "ZERO_COUPON"
currency                   yes       3 upper-case letters (ISO 4217 format)
principal                  yes       numeric string / int, > 0
issue_date                 yes       "YYYY-MM-DD"
maturity_date              yes       "YYYY-MM-DD", after issue_date
day_count                  yes       DayCountConvention name
business_day_convention    yes       BusinessDayConvention name
calendar                   yes       calendar identifier, e.g. "WEEKENDS_ONLY"
coupon_rate                fixed     decimal fraction (0.075 = 7.5%); omit for zero-coupon
coupon_frequency           fixed     CouponFrequency name; omit for zero-coupon
redemption_percent         no        % of principal repaid at maturity; default "100" (par)
=========================  ========  ===============================================

The ``redemption_percent`` default of 100 (par) is a documented ASSUMPTION. It
is stored explicitly on the model, never applied implicitly later.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Final

from engine.bonds.conventions import (
    UNSUPPORTED_INSTRUMENT_TYPES,
    BusinessDayConvention,
    CouponFrequency,
    DayCountConvention,
    InstrumentType,
)
from engine.bonds.models import Bond, ConventionSet, IssueCollector, TermSheet, validate_bond_id
from engine.common.exceptions import (
    NumericPolicyError,
    TermSheetValidationError,
    UnsupportedInstrumentError,
    ValidationIssue,
)
from engine.common.precision import to_decimal

REQUIRED_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "bond_id",
        "instrument_type",
        "currency",
        "principal",
        "issue_date",
        "maturity_date",
        "day_count",
        "business_day_convention",
        "calendar",
    }
)
OPTIONAL_FIELDS: Final[frozenset[str]] = frozenset(
    {"coupon_rate", "coupon_frequency", "redemption_percent"}
)
KNOWN_FIELDS: Final[frozenset[str]] = REQUIRED_FIELDS | OPTIONAL_FIELDS

# Input keys that signal an unsupported instrument feature. They are mapped to a
# precise rejection instead of a generic "unknown field" error.
UNSUPPORTED_FEATURE_FIELDS: Final[Mapping[str, str]] = {
    "floating_index": "FLOATING_RATE",
    "call_schedule": "CALLABLE",
    "put_schedule": "PUTTABLE",
    "amortization_schedule": "AMORTIZING",
}

DEFAULT_REDEMPTION_PERCENT: Final[str] = "100"

_ISO_DATE: Final[re.Pattern[str]] = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def parse_bond(raw: object) -> Bond:
    """Parse and validate one term sheet.

    Raises :class:`UnsupportedInstrumentError` for recognised but unsupported
    instruments and :class:`TermSheetValidationError` for every other problem.
    """
    if not isinstance(raw, Mapping):
        raise TermSheetValidationError(
            [ValidationIssue("term_sheet", f"must be a mapping, got {type(raw).__name__}")]
        )
    _reject_unsupported(raw)

    issues = IssueCollector()
    for key in sorted(map(str, raw.keys() - KNOWN_FIELDS)):
        issues.add(key, "unknown field")
    for key in sorted(REQUIRED_FIELDS - raw.keys()):
        issues.add(key, "is required")

    instrument_type = _parse_enum(InstrumentType, raw, "instrument_type", issues)
    principal = _parse_decimal(raw, "principal", issues)
    coupon_rate = _parse_decimal(raw, "coupon_rate", issues)
    coupon_frequency = _parse_enum(CouponFrequency, raw, "coupon_frequency", issues)
    redemption_percent = _parse_decimal(
        raw, "redemption_percent", issues, default=DEFAULT_REDEMPTION_PERCENT
    )
    issue_date = _parse_date(raw, "issue_date", issues)
    maturity_date = _parse_date(raw, "maturity_date", issues)
    day_count = _parse_enum(DayCountConvention, raw, "day_count", issues)
    business_day = _parse_enum(BusinessDayConvention, raw, "business_day_convention", issues)

    # Fields the parser has already reported are skipped when merging model
    # issues, so the model's follow-on complaints about placeholder values do
    # not duplicate them.
    reported = issues.fields
    conventions = _attempt(
        lambda: ConventionSet(
            day_count=day_count,  # type: ignore[arg-type]
            business_day_convention=business_day,  # type: ignore[arg-type]
            calendar=raw.get("calendar"),  # type: ignore[arg-type]
        ),
        issues,
        skip=reported,
    )
    term_sheet = _attempt(
        lambda: TermSheet(
            instrument_type=instrument_type,  # type: ignore[arg-type]
            currency=raw.get("currency"),  # type: ignore[arg-type]
            principal=principal,  # type: ignore[arg-type]
            issue_date=issue_date,  # type: ignore[arg-type]
            maturity_date=maturity_date,  # type: ignore[arg-type]
            conventions=conventions,  # type: ignore[arg-type]
            redemption_percent=redemption_percent,  # type: ignore[arg-type]
            coupon_rate=coupon_rate,
            coupon_frequency=coupon_frequency,
        ),
        issues,
        # If the convention set failed, its own issues were already reported.
        skip=reported | ({"conventions"} if conventions is None else frozenset()),
    )
    if term_sheet is None:
        if "bond_id" not in reported:
            validate_bond_id(raw.get("bond_id"), issues)
        issues.raise_if_any()
        raise AssertionError("unreachable: term sheet failed without issues")  # pragma: no cover

    bond = _attempt(
        lambda: Bond(bond_id=raw.get("bond_id"), term_sheet=term_sheet),  # type: ignore[arg-type]
        issues,
        skip=reported,
    )
    issues.raise_if_any()
    if bond is None:  # pragma: no cover - raise_if_any() raises whenever bond is None
        raise AssertionError("unreachable: bond construction failed without issues")
    return bond


def _reject_unsupported(raw: Mapping[object, object]) -> None:
    issues: list[ValidationIssue] = []
    declared = raw.get("instrument_type")
    if isinstance(declared, str) and declared in UNSUPPORTED_INSTRUMENT_TYPES:
        issues.append(
            ValidationIssue(
                "instrument_type",
                f"{declared} is recognised but not supported; supported types: "
                f"{_names(InstrumentType)}",
            )
        )
    for key, feature in UNSUPPORTED_FEATURE_FIELDS.items():
        if key in raw:
            issues.append(
                ValidationIssue(key, f"implies a {feature} instrument, which is not supported")
            )
    if issues:
        raise UnsupportedInstrumentError(issues)


def _attempt[T](
    factory: Callable[[], T], issues: IssueCollector, *, skip: frozenset[str]
) -> T | None:
    try:
        return factory()
    except TermSheetValidationError as exc:
        issues.extend([issue for issue in exc.issues if issue.field not in skip])
        return None


def _parse_decimal(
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


def _parse_date(raw: Mapping[object, object], field: str, issues: IssueCollector) -> date | None:
    if field not in raw:
        return None
    value = raw[field]
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or _ISO_DATE.fullmatch(value) is None:
        issues.add(field, f"must be a date string in YYYY-MM-DD format, got {value!r}")
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        issues.add(field, f"is not a valid calendar date: {value!r}")
        return None


def _parse_enum[E: Enum](
    enum_type: type[E], raw: Mapping[object, object], field: str, issues: IssueCollector
) -> E | None:
    if field not in raw:
        return None
    value = raw[field]
    if isinstance(value, str) and value in enum_type.__members__:
        return enum_type.__members__[value]
    issues.add(field, f"must be one of {_names(enum_type)}, got {value!r}")
    return None


def _names(enum_type: type[Enum]) -> str:
    return ", ".join(enum_type.__members__)


__all__ = [
    "DEFAULT_REDEMPTION_PERCENT",
    "KNOWN_FIELDS",
    "REQUIRED_FIELDS",
    "UNSUPPORTED_FEATURE_FIELDS",
    "parse_bond",
]
