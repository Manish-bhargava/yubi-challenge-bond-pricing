"""Structured exception hierarchy for the BondForge engine.

Every error the engine raises on purpose derives from :class:`BondForgeError`, so
callers (CLI, API, batch runner) can tell expected validation failures apart from
programming bugs. Later phases add domain-specific subclasses here as they need them.
"""

from __future__ import annotations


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
