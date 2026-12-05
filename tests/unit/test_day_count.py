"""Day-count fractions.

Expected values are hand-counted day numbers (shown in comments), not output
of the implementation. Decimal expectations use a locally built context
(34 digits, ROUND_HALF_EVEN), independent of the engine's helper.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from engine.bonds import CouponFrequency, DayCountConvention
from engine.common.exceptions import DayCountError
from engine.schedules import ReferencePeriod, year_fraction, year_fraction_exact

ACT365 = DayCountConvention.ACT_365_FIXED
ACT360 = DayCountConvention.ACT_360
BOND = DayCountConvention.THIRTY_360_BOND_BASIS
EURO = DayCountConvention.THIRTY_E_360
ICMA = DayCountConvention.ACT_ACT_ICMA
NON_ICMA = (ACT365, ACT360, BOND, EURO)

_CTX = Context(prec=34, rounding=ROUND_HALF_EVEN)


def expected_decimal(numerator: int, denominator: int) -> Decimal:
    return _CTX.divide(Decimal(numerator), Decimal(denominator))


def d(text: str) -> date:
    return date.fromisoformat(text)


def ref(start: str, end: str) -> ReferencePeriod:
    return ReferencePeriod(d(start), d(end))


# --------------------------------------------------------------------------- ACT/365F, ACT/360


@pytest.mark.parametrize(
    ("start", "end", "days"),
    [
        ("2023-01-01", "2023-07-01", 181),  # 31+28+31+30+31+30
        ("2024-01-01", "2024-07-01", 182),  # leap February: 31+29+31+30+31+30
        ("2024-01-01", "2025-01-01", 366),  # a whole leap year
        ("2023-01-01", "2024-01-01", 365),
        ("2023-12-15", "2024-01-15", 31),  # year boundary
        ("2024-02-28", "2024-03-01", 2),  # through 29 February
        ("2023-02-28", "2023-03-01", 1),
        ("2024-01-31", "2024-02-29", 29),  # month end to leap month end
    ],
)
def test_actual_conventions_count_actual_days(start: str, end: str, days: int) -> None:
    assert year_fraction_exact(ACT365, d(start), d(end)) == Fraction(days, 365)
    assert year_fraction_exact(ACT360, d(start), d(end)) == Fraction(days, 360)
    assert year_fraction(ACT365, d(start), d(end)) == expected_decimal(days, 365)
    assert year_fraction(ACT360, d(start), d(end)) == expected_decimal(days, 360)


def test_act_365_fixed_does_not_change_its_denominator_in_leap_years() -> None:
    assert year_fraction(ACT365, d("2024-01-01"), d("2025-01-01")) > 1
    assert year_fraction(ACT365, d("2023-01-01"), d("2024-01-01")) == 1


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("2023-01-01", "2023-06-30", "0.5"),  # 180 days
        ("2023-01-01", "2023-03-02", "0.1666666666666666666666666666666667"),  # 60/360
        ("2024-01-01", "2024-01-01", "0"),
    ],
)
def test_act_360_known_decimal_values(start: str, end: str, expected: str) -> None:
    assert year_fraction(ACT360, d(start), d(end)) == Decimal(expected)


# --------------------------------------------------------------------------- 30/360 variants


@pytest.mark.parametrize(
    ("start", "end", "bond_days", "euro_days"),
    [
        ("2007-01-15", "2007-01-30", 15, 15),
        ("2007-01-15", "2007-02-15", 30, 30),
        ("2007-01-15", "2007-07-15", 180, 180),
        ("2007-09-30", "2008-03-31", 180, 180),  # D1=30, so Bond Basis caps D2 too
        ("2007-09-30", "2007-10-31", 30, 30),
        ("2007-09-30", "2008-09-30", 360, 360),
        ("2007-01-31", "2007-02-28", 28, 28),  # no February rule in either
        ("2007-01-31", "2007-03-31", 60, 60),
        ("2007-08-31", "2008-02-28", 178, 178),
        ("2007-03-30", "2007-03-31", 0, 0),
        # The variants differ when D2 is 31 and D1 is below 30:
        ("2007-02-28", "2007-03-31", 33, 32),
        ("2008-02-29", "2008-03-31", 32, 31),
        ("2008-02-29", "2008-08-31", 182, 181),
        ("2007-01-01", "2007-01-31", 30, 29),
        ("2007-12-15", "2008-01-31", 46, 45),  # year boundary
    ],
)
def test_thirty_360_variants_follow_isda_2006(
    start: str, end: str, bond_days: int, euro_days: int
) -> None:
    assert year_fraction_exact(BOND, d(start), d(end)) == Fraction(bond_days, 360)
    assert year_fraction_exact(EURO, d(start), d(end)) == Fraction(euro_days, 360)


def test_thirty_360_variants_are_not_interchangeable() -> None:
    start, end = d("2008-02-29"), d("2008-08-31")
    assert year_fraction(BOND, start, end) != year_fraction(EURO, start, end)


def test_thirty_360_february_end_is_not_moved_to_the_30th() -> None:
    # 29 Feb 2024 -> 28 Feb 2025: 360*1 + 30*0 + (28 - 29) = 359 days (no February rule).
    for convention in (BOND, EURO):
        assert year_fraction(convention, d("2024-02-29"), d("2025-02-28")) == expected_decimal(
            359, 360
        )
        assert year_fraction(convention, d("2023-03-15"), d("2024-03-15")) == 1


# --------------------------------------------------------------------------- ACT/ACT ICMA


def test_icma_regular_semi_annual_period_is_one_half() -> None:
    period = ref("2024-01-15", "2024-07-15")  # 182 days
    fraction = year_fraction(
        ICMA,
        period.start,
        period.end,
        frequency=CouponFrequency.SEMI_ANNUAL,
        reference_periods=(period,),
    )
    assert fraction == Decimal("0.5")


def test_icma_partial_period() -> None:
    # 2024-01-15 to 2024-04-15 = 31 + 29 + 31 = 91 days; reference period 182 days.
    fraction = year_fraction_exact(
        ICMA,
        d("2024-01-15"),
        d("2024-04-15"),
        frequency=CouponFrequency.SEMI_ANNUAL,
        reference_periods=(ref("2024-01-15", "2024-07-15"),),
    )
    assert fraction == Fraction(91, 2 * 182) == Fraction(1, 4)


@pytest.mark.parametrize(
    ("year_start", "year_end", "accrual_end", "days", "year_days"),
    [
        ("2024-01-01", "2025-01-01", "2024-03-01", 60, 366),  # leap reference year
        ("2023-01-01", "2024-01-01", "2023-03-01", 59, 365),
    ],
)
def test_icma_uses_the_actual_length_of_the_reference_period(
    year_start: str, year_end: str, accrual_end: str, days: int, year_days: int
) -> None:
    fraction = year_fraction_exact(
        ICMA,
        d(year_start),
        d(accrual_end),
        frequency=CouponFrequency.ANNUAL,
        reference_periods=(ref(year_start, year_end),),
    )
    assert fraction == Fraction(days, year_days)


def test_icma_short_first_stub_uses_its_notional_period() -> None:
    # 2024-03-01 to 2024-07-15: 31+30+31+30+14 = 136 days; notional 2024-01-15..07-15 = 182.
    fraction = year_fraction_exact(
        ICMA,
        d("2024-03-01"),
        d("2024-07-15"),
        frequency=CouponFrequency.SEMI_ANNUAL,
        reference_periods=(ref("2024-01-15", "2024-07-15"),),
    )
    assert fraction == Fraction(136, 364)


def test_icma_long_first_stub_sums_its_notional_periods() -> None:
    # ICMA Rule 251 style long first coupon, annual:
    # 1999-02-01..1999-07-15 = 28+31+30+31+30+14 = 164 days of a 365-day notional period,
    # then 1999-07-15..2000-07-15, a full 366-day period.
    fraction = year_fraction_exact(
        ICMA,
        d("1999-02-01"),
        d("2000-07-15"),
        frequency=CouponFrequency.ANNUAL,
        reference_periods=(ref("1998-07-15", "1999-07-15"), ref("1999-07-15", "2000-07-15")),
    )
    assert fraction == Fraction(164, 365) + 1
    assert year_fraction(
        ICMA,
        d("1999-02-01"),
        d("2000-07-15"),
        frequency=CouponFrequency.ANNUAL,
        reference_periods=(ref("1998-07-15", "1999-07-15"), ref("1999-07-15", "2000-07-15")),
    ) == expected_decimal(529, 365)  # summed exactly, rounded once


def test_icma_is_not_an_act_365_or_act_366_approximation() -> None:
    period = ref("2024-01-01", "2025-01-01")
    icma = year_fraction(
        ICMA,
        period.start,
        period.end,
        frequency=CouponFrequency.ANNUAL,
        reference_periods=(period,),
    )
    assert icma == 1
    assert year_fraction(ACT365, period.start, period.end) != icma


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"reference_periods": ()}, "reference_periods"),
        ({"frequency": None}, "frequency"),
        ({"frequency": 2}, "frequency"),
        ({"reference_periods": [("2024-01-15", "2024-07-15")]}, "reference_periods[0]"),
        ({"reference_periods": "periods"}, "reference_periods"),
    ],
)
def test_icma_requires_frequency_and_reference_periods(
    kwargs: dict[str, object], field: str
) -> None:
    arguments: dict[str, object] = {
        "frequency": CouponFrequency.SEMI_ANNUAL,
        "reference_periods": (ref("2024-01-15", "2024-07-15"),),
    }
    arguments.update(kwargs)
    with pytest.raises(DayCountError) as info:
        year_fraction(ICMA, d("2024-01-15"), d("2024-04-15"), **arguments)  # type: ignore[arg-type]
    assert info.value.fields == {field}


def test_icma_reference_periods_must_cover_the_accrual_period() -> None:
    with pytest.raises(DayCountError, match="must cover the accrual period"):
        year_fraction(
            ICMA,
            d("2024-01-01"),
            d("2024-04-15"),
            frequency=CouponFrequency.SEMI_ANNUAL,
            reference_periods=(ref("2024-01-15", "2024-07-15"),),
        )


def test_icma_reference_periods_must_be_contiguous() -> None:
    with pytest.raises(DayCountError) as info:
        year_fraction(
            ICMA,
            d("2024-01-15"),
            d("2025-01-15"),
            frequency=CouponFrequency.SEMI_ANNUAL,
            reference_periods=(ref("2024-01-15", "2024-07-15"), ref("2024-07-16", "2025-01-15")),
        )
    assert info.value.fields == {"reference_periods[1]"}


@pytest.mark.parametrize(
    ("start", "end", "field"),
    [(date(2024, 7, 15), date(2024, 1, 15), "end"), (date(2024, 1, 1), date(2024, 1, 1), "end")],
)
def test_reference_period_must_have_positive_length(start: date, end: date, field: str) -> None:
    with pytest.raises(DayCountError) as info:
        ReferencePeriod(start, end)
    assert info.value.fields == {field}


def test_other_conventions_do_not_need_reference_periods() -> None:
    for convention in NON_ICMA:
        assert year_fraction(convention, d("2024-01-15"), d("2024-07-15")) > 0


@pytest.mark.parametrize("convention", NON_ICMA)
def test_other_conventions_ignore_frequency_and_reference_periods(
    convention: DayCountConvention,
) -> None:
    # Documented behaviour: only ACT/ACT ICMA uses these inputs. Deliberately
    # unrelated periods (they do not even cover the dates) must change nothing.
    start, end = d("2024-01-15"), d("2024-07-15")
    plain = year_fraction_exact(convention, start, end)
    with_extras = year_fraction_exact(
        convention,
        start,
        end,
        frequency=CouponFrequency.QUARTERLY,
        reference_periods=(ref("2000-01-01", "2000-02-01"),),
    )
    assert with_extras == plain


# --------------------------------------------------------------------------- invalid input


@pytest.mark.parametrize("convention", [*NON_ICMA, ICMA])
def test_same_day_period_is_zero(convention: DayCountConvention) -> None:
    day = d("2024-02-29")
    fraction = year_fraction(
        convention,
        day,
        day,
        frequency=CouponFrequency.ANNUAL,
        reference_periods=(ref("2024-01-01", "2025-01-01"),),
    )
    assert fraction == 0


@pytest.mark.parametrize("convention", NON_ICMA)
def test_reversed_dates_are_rejected(convention: DayCountConvention) -> None:
    with pytest.raises(DayCountError) as info:
        year_fraction(convention, d("2024-07-15"), d("2024-01-15"))
    assert info.value.fields == {"end"}


@pytest.mark.parametrize(
    ("start", "end", "fields"),
    [
        (datetime(2024, 1, 1, 9), date(2024, 7, 1), {"start"}),
        (date(2024, 1, 1), "2024-07-01", {"end"}),
        (None, None, {"start", "end"}),
    ],
)
def test_dates_must_be_plain_dates(start: object, end: object, fields: set[str]) -> None:
    with pytest.raises(DayCountError) as info:
        year_fraction(ACT365, start, end)  # type: ignore[arg-type]
    assert info.value.fields == fields


@pytest.mark.parametrize("convention", ["ACT_365_FIXED", None, 365, "ACT/365"])
def test_convention_must_be_the_enum_never_a_default(convention: object) -> None:
    with pytest.raises(DayCountError) as info:
        year_fraction(convention, d("2024-01-01"), d("2024-07-01"))  # type: ignore[arg-type]
    assert info.value.fields == {"convention"}


# --------------------------------------------------------------------------- precision & properties


def test_result_is_a_decimal_rounded_once_to_34_digits() -> None:
    value = year_fraction(ACT365, d("2024-01-01"), d("2024-07-01"))
    assert isinstance(value, Decimal)
    assert len(value.as_tuple().digits) == 34
    assert value == expected_decimal(182, 365)


_DATES = st.dates(min_value=date(1900, 1, 1), max_value=date(2150, 12, 31))


@given(_DATES, st.integers(0, 20000), st.integers(0, 20000))
def test_property_actual_conventions_are_exactly_additive(
    start: date, first: int, second: int
) -> None:
    middle, end = start + timedelta(days=first), start + timedelta(days=first + second)
    for convention in (ACT365, ACT360):
        assert year_fraction_exact(convention, start, middle) + year_fraction_exact(
            convention, middle, end
        ) == year_fraction_exact(convention, start, end)


@given(_DATES, st.integers(0, 20000), st.sampled_from(NON_ICMA))
def test_property_fractions_are_deterministic_non_negative_and_consistent(
    start: date, days: int, convention: DayCountConvention
) -> None:
    end = start + timedelta(days=days)
    first = year_fraction(convention, start, end)
    assert first == year_fraction(convention, start, end)
    assert first >= 0
    exact = year_fraction_exact(convention, start, end)
    assert first == expected_decimal(exact.numerator, exact.denominator)


@given(_DATES, st.integers(28, 400), st.sampled_from(list(CouponFrequency)))
def test_property_icma_full_reference_period_is_exactly_one_over_frequency(
    start: date, days: int, frequency: CouponFrequency
) -> None:
    period = ReferencePeriod(start, start + timedelta(days=days))
    fraction = year_fraction_exact(
        ICMA, period.start, period.end, frequency=frequency, reference_periods=(period,)
    )
    assert fraction == Fraction(1, int(frequency))


def test_unhandled_day_count_convention_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    import enum

    from engine.schedules import day_count as day_count_module

    members = {m.name: m.value for m in DayCountConvention} | {"ACT_365_L": "ACT_365_L"}
    Extended = enum.Enum("Extended", members)  # type: ignore[misc]  # noqa: N806

    monkeypatch.setattr(day_count_module, "DayCountConvention", Extended)
    with pytest.raises(DayCountError, match="no day-count implementation"):
        year_fraction(Extended["ACT_365_L"], d("2024-01-01"), d("2024-07-01"))  # type: ignore[arg-type]
