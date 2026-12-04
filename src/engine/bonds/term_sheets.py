"""Parse untrusted term-sheet input (for example decoded JSON) into a validated :class:`Bond`.

Parsing is kept separate from validation. This module only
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

from collections.abc import Mapping
from typing import Final

from engine.bonds.conventions import (
    UNSUPPORTED_INSTRUMENT_TYPES,
    BusinessDayConvention,
    CouponFrequency,
    DayCountConvention,
    InstrumentType,
)
from engine.bonds.models import Bond, ConventionSet, TermSheet, validate_bond_id
from engine.common.exceptions import (
    TermSheetValidationError,
    UnsupportedInstrumentError,
    ValidationIssue,
)
from engine.common.validation import (
    IssueCollector,
    attempt,
    check_mapping_keys,
    enum_names,
    parse_date,
    parse_decimal,
    parse_enum,
)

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

    issues = IssueCollector(TermSheetValidationError)
    check_mapping_keys(raw, REQUIRED_FIELDS, OPTIONAL_FIELDS, issues)

    instrument_type = parse_enum(InstrumentType, raw, "instrument_type", issues)
    principal = parse_decimal(raw, "principal", issues)
    coupon_rate = parse_decimal(raw, "coupon_rate", issues)
    coupon_frequency = parse_enum(CouponFrequency, raw, "coupon_frequency", issues)
    redemption_percent = parse_decimal(
        raw, "redemption_percent", issues, default=DEFAULT_REDEMPTION_PERCENT
    )
    issue_date = parse_date(raw, "issue_date", issues)
    maturity_date = parse_date(raw, "maturity_date", issues)
    day_count = parse_enum(DayCountConvention, raw, "day_count", issues)
    business_day = parse_enum(BusinessDayConvention, raw, "business_day_convention", issues)

    # Fields the parser has already reported are skipped when merging model
    # issues, so the model's follow-on complaints about placeholder values do
    # not duplicate them.
    reported = issues.fields
    conventions = attempt(
        lambda: ConventionSet(
            day_count=day_count,  # type: ignore[arg-type]
            business_day_convention=business_day,  # type: ignore[arg-type]
            calendar=raw.get("calendar"),  # type: ignore[arg-type]
        ),
        issues,
        skip=reported,
    )
    term_sheet = attempt(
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

    bond = attempt(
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
                f"{enum_names(InstrumentType)}",
            )
        )
    for key, feature in UNSUPPORTED_FEATURE_FIELDS.items():
        if key in raw:
            issues.append(
                ValidationIssue(key, f"implies a {feature} instrument, which is not supported")
            )
    if issues:
        raise UnsupportedInstrumentError(issues)


__all__ = [
    "DEFAULT_REDEMPTION_PERCENT",
    "KNOWN_FIELDS",
    "REQUIRED_FIELDS",
    "UNSUPPORTED_FEATURE_FIELDS",
    "parse_bond",
]
