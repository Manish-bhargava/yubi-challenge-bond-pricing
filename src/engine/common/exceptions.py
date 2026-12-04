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
from typing import Any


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


class TermSheetValidationError(BondForgeError, ValueError):
    """A term sheet is malformed or internally inconsistent.

    Every problem found is reported at once (``issues``), so a caller can show
    complete validation feedback instead of fixing one field at a time.
    """

    def __init__(self, issues: list[ValidationIssue] | tuple[ValidationIssue, ...]) -> None:
        if not issues:
            raise ValueError("TermSheetValidationError requires at least one issue")
        self.issues: tuple[ValidationIssue, ...] = tuple(issues)
        detail = "; ".join(f"{issue.field}: {issue.message}" for issue in self.issues)
        super().__init__(f"invalid term sheet: {detail}")

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.issues,), self.__dict__.copy())

    @property
    def fields(self) -> frozenset[str]:
        return frozenset(issue.field for issue in self.issues)


class UnsupportedInstrumentError(TermSheetValidationError):
    """The instrument type or feature is recognised but deliberately not supported."""
