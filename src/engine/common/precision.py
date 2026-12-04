"""Centralised Decimal precision policy for every precision-sensitive calculation.

Why this module exists
----------------------
Bond prices, accrued interest and discount factors must be reproducible to the
last digit. Binary floats cannot represent most decimal fractions (0.1 is stored
as 0.1000000000000000055...), and the default ``decimal`` context is global,
mutable and does not trap faults. This module fixes the numeric rules in one place.

Policy (each choice and its reason)
-----------------------------------
* **Precision: 34 significant digits.** This is the IEEE 754-2008 *decimal128*
  precision, a published standard rather than an arbitrary number. A price of
  ~1e2 quoted to 1e-12 needs ~15 digits, and a face value of 1e15 carried to
  1e-6 needs ~22. 34 digits leaves headroom for intermediate products such as
  discount factors raised to many periods.
* **Internal rounding: ROUND_HALF_EVEN.** This mode only applies when a result
  exceeds 34 significant digits (for example in division). Half-even is the
  IEEE 754 default and has no systematic upward bias when rounding is repeated.
  It is *not* a price-quotation rule: see the next point.
* **No implicit output rounding.** :func:`round_for_output` requires the caller to
  pass both decimal places and rounding mode explicitly. The challenge does not
  specify a quotation precision (REQUIREMENTS.md OPEN-F1), so this module does not
  invent one. Rounding happens only at the presentation boundary, never mid-calculation.
* **Trapped signals:** InvalidOperation, DivisionByZero, Overflow, Underflow and
  FloatOperation raise immediately instead of silently producing NaN, Infinity,
  zero or a float-contaminated value. Inexact and Rounded are not trapped,
  because division is inherently inexact. They are bounded by the precision instead.
* **Exponent range: +/-999,999.** This is the CPython default, stated explicitly
  so that it cannot drift.

Inputs
------
:func:`to_decimal` is the single entry point for external numbers. It accepts
``str``, ``int`` and ``Decimal``. It rejects ``float`` and ``bool``, NaN/Infinity,
non-ASCII digits, underscores, surrounding whitespace, and any value whose
significant digits exceed the precision. Too many digits is *rejected* rather
than rounded, because silently rounding an input is premature rounding.
Negative zero is normalised to positive zero so serialised outputs stay
byte-identical.

Thread / task safety
--------------------
:func:`financial_context` uses :func:`decimal.localcontext`, which is
context-variable based: each thread and each asyncio task gets its own context.
The process-wide default context is never modified.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import (
    ROUND_05UP,
    ROUND_CEILING,
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_DOWN,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    ROUND_UP,
    Context,
    Decimal,
    DecimalException,
    DivisionByZero,
    FloatOperation,
    InvalidOperation,
    Overflow,
    Underflow,
    localcontext,
)
from typing import Final

from engine.common.exceptions import NumericPolicyError

DECIMAL_PRECISION: Final[int] = 34
INTERNAL_ROUNDING: Final[str] = ROUND_HALF_EVEN
EXPONENT_MIN: Final[int] = -999_999
EXPONENT_MAX: Final[int] = 999_999
# Upper bound on numeric string length. A 34-digit value with a sign, a decimal
# point and an exponent fits easily. This stops a pathological input from costing
# parse time before validation rejects it.
MAX_NUMERIC_STRING_LENGTH: Final[int] = 100
MAX_OUTPUT_PLACES: Final[int] = DECIMAL_PRECISION

TRAPPED_SIGNALS: Final[tuple[type[DecimalException], ...]] = (
    InvalidOperation,
    DivisionByZero,
    Overflow,
    Underflow,
    FloatOperation,
)

ROUNDING_MODES: Final[frozenset[str]] = frozenset(
    {
        ROUND_HALF_EVEN,
        ROUND_HALF_UP,
        ROUND_HALF_DOWN,
        ROUND_UP,
        ROUND_DOWN,
        ROUND_CEILING,
        ROUND_FLOOR,
        ROUND_05UP,
    }
)

# ASCII-only on purpose: Decimal() would otherwise accept forms such as "1_000",
# " 1 ", "NaN" and non-ASCII digits like "١٢".
_STRICT_NUMERIC = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def new_financial_context() -> Context:
    """Return a fresh, independent Context configured with the engine policy.

    A new object is returned on every call so that no shared mutable template
    exists that one caller could change for everyone else.
    """
    return Context(
        prec=DECIMAL_PRECISION,
        rounding=INTERNAL_ROUNDING,
        Emin=EXPONENT_MIN,
        Emax=EXPONENT_MAX,
        capitals=1,
        clamp=0,
        flags=[],
        traps=list(TRAPPED_SIGNALS),
    )


@contextmanager
def financial_context() -> Iterator[Context]:
    """Run a block under the engine's decimal policy.

    Trapped decimal faults raised inside the block are re-raised as
    :class:`NumericPolicyError`, so callers handle a single error type.
    """
    with localcontext(new_financial_context()) as ctx:
        try:
            yield ctx
        except DecimalException as exc:
            raise NumericPolicyError(
                f"decimal arithmetic fault: {type(exc).__name__}", field="arithmetic"
            ) from exc


def to_decimal(value: object, *, field: str = "value") -> Decimal:
    """Convert an external numeric input to a validated, finite Decimal.

    The conversion is exact: no rounding is applied. Values the policy cannot
    represent exactly are rejected.
    """
    if isinstance(value, bool):
        raise NumericPolicyError("booleans are not numeric inputs", field=field)
    if isinstance(value, float):
        raise NumericPolicyError(
            "float inputs are rejected because binary floating point cannot represent most "
            "decimal fractions exactly; pass a string such as '0.1'",
            field=field,
        )
    if isinstance(value, Decimal):
        candidate = value
    elif isinstance(value, int):
        candidate = Decimal(value)
    elif isinstance(value, str):
        candidate = _parse_strict(value, field)
    else:
        raise NumericPolicyError(
            f"unsupported numeric type {type(value).__name__}; use str, int or Decimal",
            field=field,
        )
    return _validate_exact(candidate, field)


def ensure_finite(value: object, *, field: str = "value") -> Decimal:
    """Assert that a computed result is a finite Decimal (no NaN, no Infinity, no float).

    Unlike :func:`to_decimal`, this does not re-check the digit count, because
    computed values are already bounded by the context precision.
    """
    if not isinstance(value, Decimal):
        raise NumericPolicyError(
            f"expected Decimal result, got {type(value).__name__}", field=field
        )
    if not value.is_finite():
        raise NumericPolicyError("result is NaN or Infinity", field=field)
    return value


def round_for_output(
    value: Decimal, *, places: int, rounding: str, field: str = "value"
) -> Decimal:
    """Round a final value for presentation only.

    Both ``places`` and ``rounding`` are mandatory. Quotation precision is a
    market convention that the challenge does not define (OPEN-F1), so this
    function deliberately provides no default.
    """
    ensure_finite(value, field=field)
    if isinstance(places, bool) or not isinstance(places, int):
        raise NumericPolicyError("places must be an int", field=field)
    if not 0 <= places <= MAX_OUTPUT_PLACES:
        raise NumericPolicyError(
            f"places must be between 0 and {MAX_OUTPUT_PLACES}, got {places}", field=field
        )
    if rounding not in ROUNDING_MODES:
        raise NumericPolicyError(f"unknown rounding mode {rounding!r}", field=field)
    with financial_context():
        return value.quantize(Decimal(1).scaleb(-places), rounding=rounding)


def policy_summary() -> dict[str, object]:
    """Describe the active policy in a JSON-serialisable form (for health output)."""
    return {
        "precision_significant_digits": DECIMAL_PRECISION,
        "internal_rounding": INTERNAL_ROUNDING,
        "exponent_range": [EXPONENT_MIN, EXPONENT_MAX],
        "trapped_signals": sorted(signal.__name__ for signal in TRAPPED_SIGNALS),
        "float_inputs": "rejected",
        "output_rounding": "explicit places and mode required; no default",
    }


def _parse_strict(text: str, field: str) -> Decimal:
    if len(text) > MAX_NUMERIC_STRING_LENGTH:
        raise NumericPolicyError(
            f"numeric string longer than {MAX_NUMERIC_STRING_LENGTH} characters", field=field
        )
    if _STRICT_NUMERIC.fullmatch(text) is None:
        raise NumericPolicyError(f"malformed numeric string {text!r}", field=field)
    return Decimal(text)


def _validate_exact(candidate: Decimal, field: str) -> Decimal:
    if not candidate.is_finite():
        raise NumericPolicyError("NaN and Infinity are not permitted", field=field)
    if candidate.is_zero():
        # Normalise -0 to +0 (keeping the scale) so serialised output is stable.
        return candidate.copy_abs()
    # Trailing zeros do not add precision ("1.500" is exactly 1.5), so they are not counted.
    significant = len("".join(map(str, candidate.as_tuple().digits)).rstrip("0"))
    if significant > DECIMAL_PRECISION:
        raise NumericPolicyError(
            f"{significant} significant digits exceed the policy precision of "
            f"{DECIMAL_PRECISION}; refusing to round an input",
            field=field,
        )
    exponent = candidate.adjusted()
    if not EXPONENT_MIN <= exponent <= EXPONENT_MAX:
        raise NumericPolicyError(
            f"exponent {exponent} outside [{EXPONENT_MIN}, {EXPONENT_MAX}]", field=field
        )
    return candidate
