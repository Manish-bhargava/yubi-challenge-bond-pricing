"""Explicit identifiers for instrument types and market conventions.

This module only *names* conventions. It contains no calculations:

* day-count fractions are computed in ``engine.schedules.day_count``;
* business-day adjustment and holiday calendars are applied in
  ``engine.schedules.calendars``.

The challenge specification does not list any required convention. Every
identifier below is therefore a documented ASSUMPTION: a deliberate starting
set of common bond-market conventions. If an identifier does
not appear here, the term-sheet parser rejects it. Nothing falls back silently
to a default convention.

Enum *names* are the canonical external spelling (for example
``"ACT_365_FIXED"``). Parsing is exact and case-sensitive, so there is exactly
one accepted way to write each convention.
"""

from __future__ import annotations

import re
from enum import Enum, IntEnum, unique
from typing import Final


@unique
class InstrumentType(Enum):
    """Instrument types the engine supports (ASSUMPTION: the challenge sets no scope).

    FIXED_RATE_BULLET: a fixed coupon paid periodically, with all principal
    repaid at maturity.
    ZERO_COUPON: no coupons; a single redemption payment at maturity.
    """

    FIXED_RATE_BULLET = "FIXED_RATE_BULLET"
    ZERO_COUPON = "ZERO_COUPON"


# Instrument types that are recognised so they can be rejected with a precise
# message. They are deliberately not members of InstrumentType, so no
# downstream code ever has to handle them.
UNSUPPORTED_INSTRUMENT_TYPES: Final[frozenset[str]] = frozenset(
    {"FLOATING_RATE", "CALLABLE", "PUTTABLE", "AMORTIZING"}
)


@unique
class CouponFrequency(IntEnum):
    """Coupon payments per year (ASSUMPTION: the common fixed-income frequencies).

    The integer value is the number of periods per year. Using it in schedule
    arithmetic is a Phase 4 concern.
    """

    ANNUAL = 1
    SEMI_ANNUAL = 2
    QUARTERLY = 4
    MONTHLY = 12


@unique
class DayCountConvention(Enum):
    """Day-count convention identifiers (ASSUMPTION: the challenge names none).

    The fractions are implemented in ``engine.schedules.day_count``.
    The 30/360 variants are named separately because they are not interchangeable:

    * THIRTY_360_BOND_BASIS: 30/360 "Bond Basis" (ISDA 2006 s4.16(f)).
    * THIRTY_E_360: 30E/360 "Eurobond Basis" (ISDA 2006 s4.16(g)).
    * ACT_ACT_ICMA needs a coupon frequency (reference period), so it is not
      valid for zero-coupon bonds. That rule is enforced in models.py.
    """

    ACT_365_FIXED = "ACT_365_FIXED"
    ACT_360 = "ACT_360"
    ACT_ACT_ICMA = "ACT_ACT_ICMA"
    THIRTY_360_BOND_BASIS = "THIRTY_360_BOND_BASIS"
    THIRTY_E_360 = "THIRTY_E_360"


# Day-count conventions that are defined relative to a coupon period, so they
# need a coupon frequency.
FREQUENCY_DEPENDENT_DAY_COUNTS: Final[frozenset[DayCountConvention]] = frozenset(
    {DayCountConvention.ACT_ACT_ICMA}
)


@unique
class BusinessDayConvention(Enum):
    """How a payment date that falls on a non-business day is moved.

    Applied by ``engine.schedules.calendars.BusinessCalendar.adjust``:

    * UNADJUSTED: the date is kept, even if it is not a business day.
    * FOLLOWING: the first business day on or after the date.
    * MODIFIED_FOLLOWING: FOLLOWING, unless that lands in the next calendar
      month, in which case PRECEDING.
    * PRECEDING: the last business day on or before the date.
    * MODIFIED_PRECEDING: PRECEDING, unless that lands in the previous calendar
      month, in which case FOLLOWING.
    """

    UNADJUSTED = "UNADJUSTED"
    FOLLOWING = "FOLLOWING"
    MODIFIED_FOLLOWING = "MODIFIED_FOLLOWING"
    PRECEDING = "PRECEDING"
    MODIFIED_PRECEDING = "MODIFIED_PRECEDING"


# Calendar references are validated identifiers, not an enum. Holiday calendars
# are data (fixture-defined lists; the challenge supplies none), so new ones must be
# addable without code changes. Phase 4 resolves each reference against the
# registered calendars and rejects any it does not know. Here only the format is checked.
CALENDAR_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Z][A-Z0-9_]{0,31}")

# Currency policy (documented ASSUMPTION): an ISO 4217 *alphabetic code format*,
# exactly three upper-case ASCII letters. Membership in the ISO 4217 list is NOT
# checked: the engine makes no currency-specific assumptions (minor units,
# holidays), so a format check is enough to stop accidental free text. Lower-case
# input is rejected rather than upper-cased, so there is one canonical form.
CURRENCY_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Z]{3}")

# Bond identifiers: opaque, 1-64 characters, no whitespace. The format is not
# ISIN-specific, because the challenge supplies no identifier scheme.
BOND_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
