"""Structured exception hierarchy for the BondForge engine.

Every error the engine raises on purpose derives from :class:`BondForgeError`, so
callers (CLI, API, batch runner) can tell expected validation failures apart from
programming bugs. Later phases add domain-specific subclasses here as they need them.

Serialisation
-------------
Exceptions with custom constructor arguments break Python's default
``BaseException.__reduce__``. That default rebuilds an exception by calling
``cls(*self.args)``, and ``args`` holds only the formatted message, not the
structured fields. Every exception here therefore defines ``__reduce__``
explicitly, so ``copy.copy``, ``copy.deepcopy`` and ``pickle`` (used when
errors cross process boundaries, for example in multiprocess batch execution)
rebuild the exception from its structured data, unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Any, ClassVar


class BondForgeError(Exception):
    """Base class for every deliberate engine error."""


class NumericPolicyError(BondForgeError, ValueError):
    """A value violates the engine's numeric precision policy.

    Raised for floats, NaN/Infinity, malformed numeric strings, values beyond the
    configured precision or exponent range, and arithmetic faults trapped by the
    financial decimal context (overflow, division by zero, invalid operation).

    ``field`` names the offending input so errors can be reported per field.
    """

    def __init__(self, message: str, *, field: str = "value") -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.reason = message

    def __reduce__(self) -> tuple[Any, ...]:
        # Rebuild from the structured parts. ``field`` is keyword-only, so it is
        # bound with functools.partial, which is itself picklable.
        return (partial(type(self), field=self.field), (self.reason,), self.__dict__.copy())


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """One field-level problem found while validating an input."""

    field: str
    message: str


class DomainValidationError(BondForgeError, ValueError):
    """Base for validation errors that report a list of field-level issues.

    Every problem found is reported at once (``issues``), so a caller can show
    complete validation feedback instead of fixing one field at a time.
    Subclasses only change the message prefix (``_prefix``).
    """

    _prefix: ClassVar[str] = "invalid input"

    def __init__(self, issues: list[ValidationIssue] | tuple[ValidationIssue, ...]) -> None:
        if not issues:
            raise ValueError(f"{type(self).__name__} requires at least one issue")
        self.issues: tuple[ValidationIssue, ...] = tuple(issues)
        detail = "; ".join(f"{issue.field}: {issue.message}" for issue in self.issues)
        super().__init__(f"{self._prefix}: {detail}")

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.issues,), self.__dict__.copy())

    @property
    def fields(self) -> frozenset[str]:
        return frozenset(issue.field for issue in self.issues)


class TermSheetValidationError(DomainValidationError):
    """A term sheet is malformed or internally inconsistent."""

    _prefix: ClassVar[str] = "invalid term sheet"


class UnsupportedInstrumentError(TermSheetValidationError):
    """The instrument type or feature is recognised but deliberately not supported."""


class MarketDataValidationError(DomainValidationError):
    """Market data (a quote, rate, curve or snapshot) is malformed or inconsistent."""

    _prefix: ClassVar[str] = "invalid market data"


class DayCountError(DomainValidationError):
    """Inputs to a day-count calculation are invalid (bad dates, missing reference periods)."""

    _prefix: ClassVar[str] = "invalid day-count input"


class CalendarError(DomainValidationError):
    """A business calendar is invalid, or a date lies outside the calendar's declared coverage."""

    _prefix: ClassVar[str] = "invalid calendar input"


class ScheduleError(DomainValidationError):
    """A coupon schedule cannot be generated from the given terms without guessing."""

    _prefix: ClassVar[str] = "invalid schedule input"


class CashFlowError(DomainValidationError):
    """Cash flows cannot be generated or aggregated (inconsistent inputs, mixed currencies)."""

    _prefix: ClassVar[str] = "invalid cash-flow input"


class SettlementError(DomainValidationError):
    """A settlement date is invalid, or its treatment needs a policy that is not defined."""

    _prefix: ClassVar[str] = "invalid settlement"


class PricingError(DomainValidationError):
    """Pricing inputs are invalid or need a convention the engine does not support."""

    _prefix: ClassVar[str] = "invalid pricing input"


class DemandError(DomainValidationError):
    """Demand inputs are invalid, inconsistent, or give an undefined elasticity."""

    _prefix: ClassVar[str] = "invalid demand input"


class MissingMarketDataError(BondForgeError, LookupError):
    """Required market data is absent from a snapshot.

    The engine never substitutes a default or a neighbouring value for missing
    data. ``kind`` is the data category (for example ``"quote"``) and ``key``
    identifies what was requested.
    """

    def __init__(self, kind: str, key: str) -> None:
        super().__init__(f"missing {kind}: {key}")
        self.kind = kind
        self.key = key

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.kind, self.key), self.__dict__.copy())
