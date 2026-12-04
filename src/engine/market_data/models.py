"""Immutable, validated market-data observations: bond quotes and reference-rate observations.

Scope
-----
This module only *represents and validates* market data. It performs no
discounting, interpolation, pricing or yield solving (later phases).

Explicit units (never inferred)
-------------------------------
Every value carries an explicit :class:`ValueUnit`. Nothing guesses whether
``5`` means 5% or 500%:

* prices: ``PERCENT_OF_PAR`` only (``"101.25"`` = 101.25 per 100 of face);
* rates and yields: ``DECIMAL_FRACTION`` (0.05), ``PERCENT`` (5) or
  ``BASIS_POINTS`` (500).

Values are stored exactly as given, together with their unit, for
traceability. :func:`to_decimal_fraction` provides the exact equivalent
decimal fraction (scaling by a power of ten, which is lossless in Decimal).

Rate meaning is explicit too
----------------------------
A rate or yield is ambiguous without its compounding and day-count basis,
and the challenge does not define one. Every rate-like value therefore requires an
explicit :class:`Compounding` and a ``DayCountConvention`` (reused from the
bond domain). Price quotes must not carry them.

Documented ASSUMPTIONS and policies
-----------------------------------
* Identifiers are validated **exactly as given and never altered**: no
  case-folding, no trimming. Changing an identifier could merge two
  different instruments. ``instrument_id`` uses the bond-identifier format,
  so quotes link to ``Bond.bond_id`` exactly. Other references (rate,
  curve, source, snapshot ids) use the same format.
* Currency follows the bond-domain policy: ISO 4217 *format* only.
* Prices must be > 0. Rates and yields may be negative (negative-rate
  markets exist), but must be greater than -100% as a decimal fraction. A
  rate at or below -100% has no economic meaning. No upper limit is imposed.
* ``observation_date`` is the market date the value belongs to.
  ``observed_at`` is an optional timezone-aware capture timestamp. They are
  not cross-checked: a market's trading date need not equal the UTC calendar
  date of the capture.
* Tenors such as ``12M`` and ``1Y`` are kept as written and are not treated
  as equal. Converting a tenor to a date needs calendar rules (Phase 4).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum, unique
from typing import Final, Never, NoReturn

from engine.bonds.conventions import BOND_ID_PATTERN, DayCountConvention
from engine.bonds.models import validate_bond_id, validate_currency
from engine.common.exceptions import MarketDataValidationError, ValidationIssue
from engine.common.precision import financial_context
from engine.common.validation import (
    IssueCollector,
    attempt,
    check_aware_timestamp,
    check_identifier,
    check_instance,
    check_mapping_keys,
    check_plain_date,
    check_policy_decimal,
    format_timestamp,
    parse_date,
    parse_decimal,
    parse_enum,
    parse_timestamp,
)

# --------------------------------------------------------------------------- identifiers & enums

# Same format as bond identifiers (see module docstring).
REFERENCE_ID_PATTERN: Final[re.Pattern[str]] = BOND_ID_PATTERN
REFERENCE_ID_DESCRIPTION: Final[str] = (
    "1-64 characters: letters, digits, '.', '_', ':' or '-', starting with a letter or digit"
)
MIN_RATE_FRACTION: Final[Decimal] = Decimal(-1)


@unique
class QuoteType(Enum):
    """What a bond quote measures. The types are never interchangeable."""

    CLEAN_PRICE = "CLEAN_PRICE"
    DIRTY_PRICE = "DIRTY_PRICE"
    YIELD_TO_MATURITY = "YIELD_TO_MATURITY"


PRICE_QUOTE_TYPES: Final[frozenset[QuoteType]] = frozenset(
    {QuoteType.CLEAN_PRICE, QuoteType.DIRTY_PRICE}
)


@unique
class ValueUnit(Enum):
    PERCENT_OF_PAR = "PERCENT_OF_PAR"
    DECIMAL_FRACTION = "DECIMAL_FRACTION"
    PERCENT = "PERCENT"
    BASIS_POINTS = "BASIS_POINTS"


PRICE_UNITS: Final[frozenset[ValueUnit]] = frozenset({ValueUnit.PERCENT_OF_PAR})
RATE_UNITS: Final[frozenset[ValueUnit]] = frozenset(
    {ValueUnit.DECIMAL_FRACTION, ValueUnit.PERCENT, ValueUnit.BASIS_POINTS}
)
# Exact power-of-ten scaling from each rate unit to a decimal fraction.
_RATE_UNIT_EXPONENT: Final[Mapping[ValueUnit, int]] = {
    ValueUnit.DECIMAL_FRACTION: 0,
    ValueUnit.PERCENT: -2,
    ValueUnit.BASIS_POINTS: -4,
}


@unique
class Compounding(Enum):
    """How a quoted rate compounds. Required for every rate-like value; never defaulted."""

    SIMPLE = "SIMPLE"
    ANNUAL = "ANNUAL"
    SEMI_ANNUAL = "SEMI_ANNUAL"
    QUARTERLY = "QUARTERLY"
    MONTHLY = "MONTHLY"
    CONTINUOUS = "CONTINUOUS"


@unique
class TenorUnit(Enum):
    DAY = "D"
    WEEK = "W"
    MONTH = "M"
    YEAR = "Y"


TENOR_PATTERN: Final[re.Pattern[str]] = re.compile(r"([1-9][0-9]{0,3})([DWMY])")
MAX_TENOR_COUNT: Final[int] = 9999  # the textual format allows at most four digits


# --------------------------------------------------------------------------- shared field rules


def to_decimal_fraction(value: Decimal, unit: ValueUnit) -> Decimal:
    """Exact decimal-fraction equivalent of a rate value (5 PERCENT -> 0.05).

    Raises ValueError for non-rate units: a price is never converted into a rate.
    """
    if unit not in RATE_UNITS:
        raise ValueError(f"{unit.name} is not a rate unit")
    with financial_context():
        return value.scaleb(_RATE_UNIT_EXPONENT[unit])


def check_reference_id(value: object, field: str, issues: IssueCollector) -> bool:
    return check_identifier(value, REFERENCE_ID_PATTERN, REFERENCE_ID_DESCRIPTION, field, issues)


def check_observation_metadata(
    observation_date: object, observed_at: object, source: object, issues: IssueCollector
) -> None:
    check_plain_date(observation_date, "observation_date", issues)
    if observed_at is not None:
        check_aware_timestamp(observed_at, "observed_at", issues)
    check_reference_id(source, "source", issues)


def check_rate_unit(unit: object, unit_field: str, issues: IssueCollector) -> bool:
    if not isinstance(unit, ValueUnit) or unit not in RATE_UNITS:
        issues.add(unit_field, f"must be one of {_names(RATE_UNITS)} for a rate, got {unit!r}")
        return False
    return True


def check_rate_bound(number: Decimal, unit: ValueUnit, field: str, issues: IssueCollector) -> None:
    if to_decimal_fraction(number, unit) <= MIN_RATE_FRACTION:
        issues.add(
            field,
            f"must be greater than -100% (-1 as a decimal fraction), got {number} {unit.name}",
        )


def check_rate_value(
    value: object, unit: object, field: str, unit_field: str, issues: IssueCollector
) -> None:
    """A rate-like value: policy-valid Decimal, a rate unit, and greater than -100%."""
    number = check_policy_decimal(value, field, issues)
    if check_rate_unit(unit, unit_field, issues) and number is not None:
        check_rate_bound(number, unit, field, issues)  # type: ignore[arg-type]


def check_rate_basis(compounding: object, day_count: object, issues: IssueCollector) -> None:
    if compounding is None:
        issues.add("compounding", "is required for a rate (it is never assumed)")
    else:
        check_instance(compounding, Compounding, "compounding", issues)
    if day_count is None:
        issues.add("day_count", "is required for a rate (it is never assumed)")
    else:
        check_instance(day_count, DayCountConvention, "day_count", issues)


def _names(units: frozenset[ValueUnit]) -> str:
    return ", ".join(sorted(unit.name for unit in units))


# Beyond this magnitude plain notation would be needlessly long, so scientific
# notation is kept. The text is still a pure function of the numeric value.
_PLAIN_NOTATION_LIMIT: Final[int] = 100


def canonical_decimal(value: Decimal) -> str:
    """Scale- and sign-of-zero-independent text for fingerprints.

    One numeric value always gives one string: ``100``, ``100.00`` and
    ``1E+2`` give ``"100"``; ``0.050`` gives ``"0.05"``; ``0``, ``0.00``,
    ``-0`` and ``-0.00`` all give ``"0"``. Plain notation is used whenever the
    decimal exponent is within +/-100. Only the text is canonical: stored
    values are never changed.
    """
    if value.is_zero():
        return "0"
    with financial_context():
        normalized = value.normalize()
    if abs(normalized.adjusted()) <= _PLAIN_NOTATION_LIMIT:
        return format(normalized, "f")
    return str(normalized)


def timestamp_text(value: datetime, *, canonical: bool) -> str:
    """Canonical form: UTC (for fingerprints). Otherwise the source spelling is kept."""
    return value.astimezone(UTC).isoformat() if canonical else format_timestamp(value)


def _unhandled_quote_type(quote_type: Never) -> NoReturn:
    raise MarketDataValidationError(
        [ValidationIssue("quote_type", f"{quote_type!r} has no validation rules")]
    )


# --------------------------------------------------------------------------- Tenor


@dataclass(frozen=True, slots=True)
class Tenor:
    """A period label such as 3M or 10Y. Kept as written (12M is not treated as 1Y)."""

    count: int
    unit: TenorUnit

    def __post_init__(self) -> None:
        issues = IssueCollector(MarketDataValidationError)
        if (
            isinstance(self.count, bool)
            or not isinstance(self.count, int)
            or not 1 <= self.count <= MAX_TENOR_COUNT
        ):
            issues.add(
                "tenor", f"count must be an int from 1 to {MAX_TENOR_COUNT}, got {self.count!r}"
            )
        check_instance(self.unit, TenorUnit, "tenor", issues)
        issues.raise_if_any()

    def __str__(self) -> str:
        return f"{self.count}{self.unit.value}"

    @classmethod
    def parse(cls, text: object) -> Tenor:
        match = TENOR_PATTERN.fullmatch(text) if isinstance(text, str) else None
        if match is None:
            raise MarketDataValidationError(
                [ValidationIssue("tenor", f"must look like 1D, 2W, 3M or 10Y, got {text!r}")]
            )
        return cls(int(match.group(1)), TenorUnit(match.group(2)))


# --------------------------------------------------------------------------- MarketQuote


@dataclass(frozen=True, slots=True)
class MarketQuote:
    """One observed quote for one bond (price or yield)."""

    instrument_id: str
    quote_type: QuoteType
    value: Decimal
    unit: ValueUnit
    currency: str
    observation_date: date
    source: str
    observed_at: datetime | None = None
    compounding: Compounding | None = None
    day_count: DayCountConvention | None = None

    def __post_init__(self) -> None:
        issues = IssueCollector(MarketDataValidationError)
        validate_bond_id(self.instrument_id, issues, field="instrument_id")
        validate_currency(self.currency, issues)
        check_observation_metadata(self.observation_date, self.observed_at, self.source, issues)
        if check_instance(self.quote_type, QuoteType, "quote_type", issues):
            self._check_value(issues)
        issues.raise_if_any()

    def _check_value(self, issues: IssueCollector) -> None:
        match self.quote_type:
            case QuoteType.CLEAN_PRICE | QuoteType.DIRTY_PRICE:
                number = check_policy_decimal(self.value, "value", issues)
                if number is not None and number <= 0:
                    issues.add("value", f"a price must be positive, got {number}")
                if self.unit not in PRICE_UNITS:
                    issues.add("unit", f"a price must use {_names(PRICE_UNITS)}, got {self.unit!r}")
                for field in ("compounding", "day_count"):
                    if getattr(self, field) is not None:
                        issues.add(field, "must be omitted for a price quote")
            case QuoteType.YIELD_TO_MATURITY:
                check_rate_value(self.value, self.unit, "value", "unit", issues)
                check_rate_basis(self.compounding, self.day_count, issues)
            case unhandled:
                _unhandled_quote_type(unhandled)

    @property
    def key(self) -> tuple[str, str]:
        """Uniqueness key inside a snapshot: one quote per instrument and quote type."""
        return (self.instrument_id, self.quote_type.name)

    def to_dict(self, *, canonical: bool = False) -> dict[str, str]:
        data = {
            "instrument_id": self.instrument_id,
            "quote_type": self.quote_type.name,
            "value": canonical_decimal(self.value) if canonical else str(self.value),
            "unit": self.unit.name,
            "currency": self.currency,
            "observation_date": self.observation_date.isoformat(),
            "source": self.source,
        }
        if self.observed_at is not None:
            data["observed_at"] = timestamp_text(self.observed_at, canonical=canonical)
        if self.compounding is not None:
            data["compounding"] = self.compounding.name
        if self.day_count is not None:
            data["day_count"] = self.day_count.name
        return data


# --------------------------------------------------------------------------- RateObservation


@dataclass(frozen=True, slots=True)
class RateObservation:
    """One observation of a reference interest rate for one tenor.

    No benchmark is built in: ``rate_id`` is whatever identifier the supplied
    data uses.
    """

    rate_id: str
    tenor: Tenor
    value: Decimal
    unit: ValueUnit
    compounding: Compounding
    day_count: DayCountConvention
    currency: str
    observation_date: date
    source: str
    observed_at: datetime | None = None

    def __post_init__(self) -> None:
        issues = IssueCollector(MarketDataValidationError)
        check_reference_id(self.rate_id, "rate_id", issues)
        check_instance(self.tenor, Tenor, "tenor", issues)
        check_rate_value(self.value, self.unit, "value", "unit", issues)
        check_rate_basis(self.compounding, self.day_count, issues)
        validate_currency(self.currency, issues)
        check_observation_metadata(self.observation_date, self.observed_at, self.source, issues)
        issues.raise_if_any()

    @property
    def key(self) -> tuple[str, str]:
        """Uniqueness key inside a snapshot: one value per rate and tenor."""
        return (self.rate_id, str(self.tenor))

    def to_dict(self, *, canonical: bool = False) -> dict[str, str]:
        data = {
            "rate_id": self.rate_id,
            "tenor": str(self.tenor),
            "value": canonical_decimal(self.value) if canonical else str(self.value),
            "unit": self.unit.name,
            "compounding": self.compounding.name,
            "day_count": self.day_count.name,
            "currency": self.currency,
            "observation_date": self.observation_date.isoformat(),
            "source": self.source,
        }
        if self.observed_at is not None:
            data["observed_at"] = timestamp_text(self.observed_at, canonical=canonical)
        return data


# --------------------------------------------------------------------------- parsers

_QUOTE_REQUIRED: Final = frozenset(
    {"instrument_id", "quote_type", "value", "unit", "currency", "observation_date", "source"}
)
_QUOTE_OPTIONAL: Final = frozenset({"observed_at", "compounding", "day_count"})
_RATE_REQUIRED: Final = frozenset(
    {
        "rate_id",
        "tenor",
        "value",
        "unit",
        "compounding",
        "day_count",
        "currency",
        "observation_date",
        "source",
    }
)
_RATE_OPTIONAL: Final = frozenset({"observed_at"})


def require_mapping(raw: object, what: str) -> Mapping[object, object]:
    if not isinstance(raw, Mapping):
        raise MarketDataValidationError(
            [ValidationIssue(what, f"must be a mapping, got {type(raw).__name__}")]
        )
    return raw


def parse_market_quote(raw: object) -> MarketQuote:
    """Parse one quote from untrusted input (for example decoded JSON)."""
    data = require_mapping(raw, "quote")
    issues = IssueCollector(MarketDataValidationError)
    check_mapping_keys(data, _QUOTE_REQUIRED, _QUOTE_OPTIONAL, issues)
    values = {
        "quote_type": parse_enum(QuoteType, data, "quote_type", issues),
        "value": parse_decimal(data, "value", issues),
        "unit": parse_enum(ValueUnit, data, "unit", issues),
        "observation_date": parse_date(data, "observation_date", issues),
        "observed_at": parse_timestamp(data, "observed_at", issues),
        "compounding": parse_enum(Compounding, data, "compounding", issues),
        "day_count": parse_enum(DayCountConvention, data, "day_count", issues),
    }
    reported = issues.fields
    quote = attempt(
        lambda: MarketQuote(
            instrument_id=data.get("instrument_id"),  # type: ignore[arg-type]
            currency=data.get("currency"),  # type: ignore[arg-type]
            source=data.get("source"),  # type: ignore[arg-type]
            **values,  # type: ignore[arg-type]
        ),
        issues,
        skip=reported,
    )
    issues.raise_if_any()
    if quote is None:  # pragma: no cover - raise_if_any() raises whenever quote is None
        raise AssertionError("unreachable")
    return quote


def parse_rate_observation(raw: object) -> RateObservation:
    """Parse one reference-rate observation from untrusted input."""
    data = require_mapping(raw, "rate")
    issues = IssueCollector(MarketDataValidationError)
    check_mapping_keys(data, _RATE_REQUIRED, _RATE_OPTIONAL, issues)
    tenor: Tenor | None = None
    if "tenor" in data:
        tenor = attempt(lambda: Tenor.parse(data["tenor"]), issues, skip=frozenset())
    values = {
        "value": parse_decimal(data, "value", issues),
        "unit": parse_enum(ValueUnit, data, "unit", issues),
        "compounding": parse_enum(Compounding, data, "compounding", issues),
        "day_count": parse_enum(DayCountConvention, data, "day_count", issues),
        "observation_date": parse_date(data, "observation_date", issues),
        "observed_at": parse_timestamp(data, "observed_at", issues),
    }
    reported = issues.fields
    rate = attempt(
        lambda: RateObservation(
            rate_id=data.get("rate_id"),  # type: ignore[arg-type]
            tenor=tenor,  # type: ignore[arg-type]
            currency=data.get("currency"),  # type: ignore[arg-type]
            source=data.get("source"),  # type: ignore[arg-type]
            **values,  # type: ignore[arg-type]
        ),
        issues,
        skip=reported,
    )
    issues.raise_if_any()
    if rate is None:  # pragma: no cover - raise_if_any() raises whenever rate is None
        raise AssertionError("unreachable")
    return rate
