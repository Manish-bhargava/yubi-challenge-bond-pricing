"""Immutable, validated bond and term-sheet models.

Design
------
* ``TermSheet`` holds the contractual terms. ``Bond`` adds the instrument's
  identity (``bond_id``) to a term sheet.
* All models are frozen, slotted dataclasses whose fields are immutable values
  (Decimal, date, enums, str). Equal inputs give equal, hashable objects, which
  later phases can use safely as cache keys.
* **Every invariant is enforced in the constructor**, so an invalid bond cannot
  exist, however it was created (from Python directly or from the parser in
  ``term_sheets.py``). Each rule is written once, in this module. The parser only
  converts raw input into typed values.
* Constructors take *typed* values (Decimal, date, enum members) and do no
  string conversion. Untrusted input goes through ``term_sheets.parse_bond``,
  which uses the central precision policy (``engine.common.precision``).
* Validation collects every problem it finds and raises a single
  :class:`TermSheetValidationError` listing all of them.

Units (documented ASSUMPTIONS, REQUIREMENTS.md OPEN-F10)
--------------------------------------------------------
* ``principal``: face amount in ``currency`` units.
* ``coupon_rate``: annual rate as a *decimal fraction* (0.075 means 7.5%).
  Values above 1 are rejected, which catches percent/fraction mix-ups.
* ``redemption_percent``: amount repaid at maturity, as a *percentage number*
  of principal: ``100`` means par and ``102.5`` means 102.5% of principal.
  It is NOT a fraction, so ``1`` means 1% of principal, not par. It must be
  greater than 0. No upper limit is imposed, because the challenge defines none.

Accepted numeric and date ranges (no extra limits are imposed)
--------------------------------------------------------------
* Every Decimal field must satisfy the Phase 1 precision policy, whether the
  model is built directly or through the parser. The same ``to_decimal`` check
  runs in both cases: finite, at most 34 significant digits, exponent within
  +/-999,999.
* There is no minimum or maximum principal beyond "greater than 0" and the
  precision policy.
* Dates may be anything ``datetime.date`` can represent (0001-01-01 to 9999-12-31).
* Before pricing is implemented, a *calculation safety policy* is still needed:
  extreme but valid inputs (for example principal 1E+999999, or a maturity near
  9999-12-31) could overflow decimal arithmetic or date arithmetic in later
  phases. Those faults are trapped and raised (never silently wrong), but the
  acceptable ranges must be decided explicitly.

Project assumptions (not universal financial rules)
---------------------------------------------------
* Negative coupon rates are rejected for the current instrument scope. Some
  markets have issued negative-coupon bonds; supporting them is a scope change.
* A FIXED_RATE_BULLET with a zero coupon is rejected; declare it ZERO_COUPON.
* Currency is checked for ISO 4217 *format* only (three upper-case letters),
  not membership in the official ISO currency list.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Final, Never, NoReturn

from engine.bonds.conventions import (
    BOND_ID_PATTERN,
    CALENDAR_ID_PATTERN,
    CURRENCY_PATTERN,
    FREQUENCY_DEPENDENT_DAY_COUNTS,
    BusinessDayConvention,
    CouponFrequency,
    DayCountConvention,
    InstrumentType,
)
from engine.common.exceptions import (
    NumericPolicyError,
    TermSheetValidationError,
    UnsupportedInstrumentError,
    ValidationIssue,
)
from engine.common.precision import to_decimal

# Sanity bound for coupon_rate as a decimal fraction (see module docstring).
MAX_COUPON_RATE: Final[Decimal] = Decimal(1)


class IssueCollector:
    """Accumulates validation issues, then raises them all together."""

    __slots__ = ("_issues",)

    def __init__(self) -> None:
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
            raise TermSheetValidationError(self._issues)


# --------------------------------------------------------------------------- rule functions
# Each rule is written exactly once. The constructors call these functions,
# and the parser reuses validate_bond_id.


def validate_bond_id(value: object, issues: IssueCollector) -> None:
    if not isinstance(value, str) or BOND_ID_PATTERN.fullmatch(value) is None:
        issues.add(
            "bond_id",
            "must be 1-64 characters: letters, digits, '.', '_', ':' or '-', "
            "starting with a letter or digit",
        )


def _check_policy_decimal(value: object, field: str, issues: IssueCollector) -> Decimal | None:
    """Require a Decimal that satisfies the central precision policy.

    The value must already be a Decimal: models do not convert strings or ints.
    The policy itself (finite, at most 34 significant digits, exponent range) is
    not restated here. It is delegated to ``to_decimal``, the same function the
    parser uses, so direct and parsed construction cannot diverge.
    """
    if not isinstance(value, Decimal):
        issues.add(field, f"must be a Decimal, got {type(value).__name__}")
        return None
    try:
        return to_decimal(value, field=field)
    except NumericPolicyError as exc:
        issues.add(field, exc.reason)
        return None


def _check_positive_decimal(value: object, field: str, issues: IssueCollector) -> None:
    number = _check_policy_decimal(value, field, issues)
    if number is not None and number <= 0:
        issues.add(field, f"must be positive, got {number}")


def _unhandled_instrument_type(instrument_type: Never) -> NoReturn:
    """Fail closed for an instrument type that has no validation rules.

    ``Never`` makes mypy report any InstrumentType member that the match in
    ``TermSheet._collect_issues`` does not handle. If one reaches this function
    at runtime anyway, it is rejected rather than skipping coupon validation.
    """
    raise UnsupportedInstrumentError(
        [
            ValidationIssue(
                "instrument_type",
                f"{instrument_type!r} has no validation rules and cannot be accepted",
            )
        ]
    )


def _check_plain_date(value: object, field: str, issues: IssueCollector) -> bool:
    # datetime is a subclass of date. A time component has no meaning in a
    # term sheet, so it is rejected rather than silently truncated.
    if isinstance(value, datetime) or not isinstance(value, date):
        issues.add(field, "must be a calendar date (datetime.date, without a time)")
        return False
    return True


def _check_instance(value: object, expected: type, field: str, issues: IssueCollector) -> bool:
    if not isinstance(value, expected):
        issues.add(field, f"must be a {expected.__name__}, got {type(value).__name__}")
        return False
    return True


# --------------------------------------------------------------------------- models


@dataclass(frozen=True, slots=True)
class ConventionSet:
    """Convention references used by later phases. No calculation is done here."""

    day_count: DayCountConvention
    business_day_convention: BusinessDayConvention
    calendar: str

    def __post_init__(self) -> None:
        issues = IssueCollector()
        self._collect_issues(issues)
        issues.raise_if_any()

    def _collect_issues(self, issues: IssueCollector) -> None:
        _check_instance(self.day_count, DayCountConvention, "day_count", issues)
        _check_instance(
            self.business_day_convention,
            BusinessDayConvention,
            "business_day_convention",
            issues,
        )
        if (
            not isinstance(self.calendar, str)
            or CALENDAR_ID_PATTERN.fullmatch(self.calendar) is None
        ):
            issues.add(
                "calendar",
                "must be an upper-case identifier (A-Z, 0-9, '_'; max 32 chars), "
                "for example 'WEEKENDS_ONLY'",
            )


@dataclass(frozen=True, slots=True)
class TermSheet:
    """Validated contractual terms of a supported bond.

    ``coupon_rate`` and ``coupon_frequency`` are required for FIXED_RATE_BULLET
    and must be ``None`` for ZERO_COUPON.
    """

    instrument_type: InstrumentType
    currency: str
    principal: Decimal
    issue_date: date
    maturity_date: date
    conventions: ConventionSet
    redemption_percent: Decimal
    coupon_rate: Decimal | None = None
    coupon_frequency: CouponFrequency | None = None

    def __post_init__(self) -> None:
        issues = IssueCollector()
        self._collect_issues(issues)
        issues.raise_if_any()

    def _collect_issues(self, issues: IssueCollector) -> None:
        type_ok = _check_instance(self.instrument_type, InstrumentType, "instrument_type", issues)
        if not isinstance(self.currency, str) or CURRENCY_PATTERN.fullmatch(self.currency) is None:
            issues.add("currency", "must be a 3-letter upper-case ISO 4217 code format, e.g. 'INR'")
        _check_positive_decimal(self.principal, "principal", issues)
        _check_positive_decimal(self.redemption_percent, "redemption_percent", issues)

        issue_ok = _check_plain_date(self.issue_date, "issue_date", issues)
        maturity_ok = _check_plain_date(self.maturity_date, "maturity_date", issues)
        if issue_ok and maturity_ok and self.maturity_date <= self.issue_date:
            issues.add(
                "maturity_date",
                f"must be after issue_date ({self.issue_date.isoformat()}), "
                f"got {self.maturity_date.isoformat()}",
            )

        conventions_ok = _check_instance(self.conventions, ConventionSet, "conventions", issues)

        if not type_ok:
            return
        match self.instrument_type:
            case InstrumentType.FIXED_RATE_BULLET:
                self._check_fixed_coupon(issues)
            case InstrumentType.ZERO_COUPON:
                self._check_zero_coupon(issues, conventions_ok)
            case unhandled:
                _unhandled_instrument_type(unhandled)

    def _check_fixed_coupon(self, issues: IssueCollector) -> None:
        if self.coupon_rate is None:
            issues.add("coupon_rate", "is required for FIXED_RATE_BULLET")
        else:
            rate = _check_policy_decimal(self.coupon_rate, "coupon_rate", issues)
            if rate is None:
                pass
            elif rate < 0:
                issues.add(
                    "coupon_rate",
                    f"negative coupon rates are not supported in the current instrument "
                    f"scope (project assumption), got {rate}",
                )
            elif rate == 0:
                issues.add(
                    "coupon_rate",
                    "must be positive for FIXED_RATE_BULLET; a bond with no coupon must be "
                    "declared ZERO_COUPON",
                )
            elif rate > MAX_COUPON_RATE:
                issues.add(
                    "coupon_rate",
                    f"must be a decimal fraction no greater than {MAX_COUPON_RATE} "
                    f"(0.075 means 7.5%), got {rate}",
                )
        if self.coupon_frequency is None:
            issues.add("coupon_frequency", "is required for FIXED_RATE_BULLET")
        else:
            _check_instance(self.coupon_frequency, CouponFrequency, "coupon_frequency", issues)

    def _check_zero_coupon(self, issues: IssueCollector, conventions_ok: bool) -> None:
        if self.coupon_rate is not None:
            issues.add("coupon_rate", "must be omitted for ZERO_COUPON (no coupon payments)")
        if self.coupon_frequency is not None:
            issues.add("coupon_frequency", "must be omitted for ZERO_COUPON (no coupon payments)")
        if conventions_ok and self.conventions.day_count in FREQUENCY_DEPENDENT_DAY_COUNTS:
            issues.add(
                "day_count",
                f"{self.conventions.day_count.value} needs a coupon frequency and "
                "cannot be used for ZERO_COUPON",
            )


@dataclass(frozen=True, slots=True)
class Bond:
    """A uniquely identified bond: identity plus its validated term sheet."""

    bond_id: str
    term_sheet: TermSheet

    def __post_init__(self) -> None:
        issues = IssueCollector()
        validate_bond_id(self.bond_id, issues)
        _check_instance(self.term_sheet, TermSheet, "term_sheet", issues)
        issues.raise_if_any()

    @property
    def instrument_type(self) -> InstrumentType:
        return self.term_sheet.instrument_type

    @property
    def is_zero_coupon(self) -> bool:
        return self.term_sheet.instrument_type is InstrumentType.ZERO_COUPON
