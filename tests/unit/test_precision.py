"""Unit and property tests for the Decimal precision policy (engine.common.precision)."""

from __future__ import annotations

import decimal
import threading
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from engine.common.exceptions import BondForgeError, NumericPolicyError
from engine.common.precision import (
    DECIMAL_PRECISION,
    MAX_NUMERIC_STRING_LENGTH,
    ensure_finite,
    financial_context,
    new_financial_context,
    policy_summary,
    round_for_output,
    to_decimal,
)

# --------------------------------------------------------------------------- context


def test_context_has_documented_precision_rounding_and_traps() -> None:
    ctx = new_financial_context()
    assert ctx.prec == 34
    assert ctx.rounding == ROUND_HALF_EVEN
    assert ctx.Emin == -999_999
    assert ctx.Emax == 999_999
    for signal in (
        decimal.InvalidOperation,
        decimal.DivisionByZero,
        decimal.Overflow,
        decimal.Underflow,
        decimal.FloatOperation,
    ):
        assert ctx.traps[signal], signal
    assert not ctx.traps[decimal.Inexact]
    assert not ctx.traps[decimal.Rounded]
    assert not any(ctx.flags.values())


def test_each_call_returns_an_independent_context() -> None:
    first = new_financial_context()
    first.prec = 5
    assert new_financial_context().prec == DECIMAL_PRECISION


def test_financial_context_does_not_leak_into_global_context() -> None:
    before = decimal.getcontext().copy()
    with financial_context() as ctx:
        assert decimal.getcontext() is ctx
        assert decimal.getcontext().prec == DECIMAL_PRECISION
    after = decimal.getcontext()
    assert after.prec == before.prec
    assert after.rounding == before.rounding
    assert after.traps == before.traps


def test_division_uses_34_significant_digits() -> None:
    with financial_context():
        third = Decimal(1) / Decimal(3)
    assert third == Decimal("0." + "3" * 34)


def test_internal_rounding_is_half_even_at_the_34th_digit() -> None:
    # 2/3 = 0.666...6|66... -> last kept digit rounds up to 7.
    with financial_context():
        two_thirds = Decimal(2) / Decimal(3)
    assert str(two_thirds) == "0." + "6" * 33 + "7"


@pytest.mark.parametrize(
    ("operation", "description"),
    [
        (lambda: Decimal(1) / Decimal(0), "division by zero"),
        (lambda: Decimal(0) / Decimal(0), "0/0 invalid"),
        (lambda: Decimal("9e999999") * Decimal(10), "overflow"),
        (lambda: Decimal("1e-999999") / Decimal("1e100"), "underflow"),
        (lambda: Decimal(-1).sqrt(), "invalid sqrt"),
        (lambda: Decimal("1.5") < 1.5, "float comparison"),
        (lambda: Decimal(0.1), "float construction"),  # noqa: RUF032 (deliberate)
    ],
)
def test_arithmetic_faults_raise_numeric_policy_error(operation, description) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(NumericPolicyError), financial_context():
        operation()


def test_context_is_isolated_per_thread() -> None:
    observed: dict[str, int] = {}

    def worker() -> None:
        observed["prec_in_other_thread"] = decimal.getcontext().prec

    with financial_context() as ctx:
        ctx.prec = 7  # a local change must not affect any other thread
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()
    assert observed["prec_in_other_thread"] != 7


# --------------------------------------------------------------------------- to_decimal: accepted


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.1", Decimal("0.1")),
        ("100", Decimal("100")),
        ("-2.50", Decimal("-2.50")),
        ("+3", Decimal("3")),
        (".5", Decimal("0.5")),
        ("5.", Decimal("5")),
        ("1e-6", Decimal("0.000001")),
        ("1E+3", Decimal("1000")),
        (42, Decimal(42)),
        (-7, Decimal(-7)),
        (Decimal("1.234"), Decimal("1.234")),
    ],
)
def test_valid_inputs_convert_exactly(raw: object, expected: Decimal) -> None:
    result = to_decimal(raw)
    assert isinstance(result, Decimal)
    assert result == expected


def test_string_scale_is_preserved_no_premature_rounding() -> None:
    assert str(to_decimal("1.2345678901234567890")) == "1.2345678901234567890"
    assert str(to_decimal("2.500")) == "2.500"


def test_negative_zero_is_normalised_to_positive_zero() -> None:
    result = to_decimal("-0.00")
    assert not result.is_signed()
    assert str(result) == "0.00"
    assert not to_decimal(Decimal("-0")).is_signed()


def test_exactly_34_significant_digits_is_accepted() -> None:
    raw = "1." + "2" * 33
    assert str(to_decimal(raw)) == raw


def test_trailing_zeros_do_not_count_toward_precision() -> None:
    raw = "1." + "0" * 50
    assert to_decimal(raw) == Decimal(1)


# --------------------------------------------------------------------------- to_decimal: rejected


@pytest.mark.parametrize("raw", [0.1, 1.0, float("nan"), float("inf"), -0.0])
def test_float_inputs_are_rejected(raw: float) -> None:
    with pytest.raises(NumericPolicyError, match="float"):
        to_decimal(raw)


@pytest.mark.parametrize("raw", [True, False])
def test_booleans_are_rejected(raw: bool) -> None:
    with pytest.raises(NumericPolicyError, match="boolean"):
        to_decimal(raw)


@pytest.mark.parametrize(
    "raw",
    ["NaN", "nan", "sNaN", "Infinity", "-Infinity", "inf", Decimal("NaN"), Decimal("Infinity")],
)
def test_nan_and_infinity_are_rejected(raw: object) -> None:
    with pytest.raises(NumericPolicyError):
        to_decimal(raw)


@pytest.mark.parametrize(
    "raw",
    ["", " ", " 1", "1 ", "1_000", "1,000", "١٢", "0x10", "1e", "e5", "--1", "1.2.3", "+", "."],
)
def test_malformed_strings_are_rejected(raw: str) -> None:
    with pytest.raises(NumericPolicyError, match="malformed"):
        to_decimal(raw)


@pytest.mark.parametrize("raw", [None, [1], {"v": 1}, b"1", complex(1, 0)])
def test_unsupported_types_are_rejected(raw: object) -> None:
    with pytest.raises(NumericPolicyError, match="unsupported"):
        to_decimal(raw)


def test_more_than_34_significant_digits_is_rejected_not_rounded() -> None:
    with pytest.raises(NumericPolicyError, match="significant digits"):
        to_decimal("1." + "1" * 34)
    with pytest.raises(NumericPolicyError, match="significant digits"):
        to_decimal(10**34 + 1)


def test_overlong_strings_are_rejected_before_parsing() -> None:
    with pytest.raises(NumericPolicyError, match="longer than"):
        to_decimal("1" + "0" * MAX_NUMERIC_STRING_LENGTH)


@pytest.mark.parametrize("raw", ["1e1000000", "1e-1000000"])
def test_exponent_out_of_range_is_rejected(raw: str) -> None:
    with pytest.raises(NumericPolicyError, match="exponent"):
        to_decimal(raw)


def test_error_carries_field_name_and_is_a_bondforge_value_error() -> None:
    with pytest.raises(NumericPolicyError) as info:
        to_decimal(0.5, field="coupon_rate")
    assert info.value.field == "coupon_rate"
    assert str(info.value).startswith("coupon_rate:")
    assert isinstance(info.value, BondForgeError)
    assert isinstance(info.value, ValueError)


# --------------------------------------------------------------------------- ensure_finite


def test_ensure_finite_accepts_finite_decimal() -> None:
    assert ensure_finite(Decimal("1.5")) == Decimal("1.5")


@pytest.mark.parametrize("raw", [Decimal("NaN"), Decimal("-Infinity"), 1.5, 1, "1"])
def test_ensure_finite_rejects_non_finite_or_non_decimal(raw: object) -> None:
    with pytest.raises(NumericPolicyError):
        ensure_finite(raw)


# --------------------------------------------------------------------------- round_for_output


def test_round_for_output_requires_explicit_mode_and_applies_it() -> None:
    assert round_for_output(Decimal("2.345"), places=2, rounding=ROUND_HALF_EVEN) == Decimal("2.34")
    assert round_for_output(Decimal("2.345"), places=2, rounding=ROUND_HALF_UP) == Decimal("2.35")


def test_round_for_output_has_no_default_rounding_policy() -> None:
    with pytest.raises(TypeError):
        round_for_output(Decimal("1.5"), places=0)  # type: ignore[call-arg]


@pytest.mark.parametrize("places", [-1, DECIMAL_PRECISION + 1, True, 1.0])
def test_round_for_output_rejects_invalid_places(places: object) -> None:
    with pytest.raises(NumericPolicyError, match="places"):
        round_for_output(Decimal(1), places=places, rounding=ROUND_HALF_EVEN)  # type: ignore[arg-type]


def test_round_for_output_rejects_unknown_rounding_mode() -> None:
    with pytest.raises(NumericPolicyError, match="rounding"):
        round_for_output(Decimal(1), places=2, rounding="ROUND_NEAREST")


def test_round_for_output_rejects_result_exceeding_precision() -> None:
    with pytest.raises(NumericPolicyError):
        round_for_output(Decimal("1e30"), places=10, rounding=ROUND_HALF_EVEN)


def test_round_for_output_does_not_mutate_input() -> None:
    value = Decimal("1.23456")
    round_for_output(value, places=2, rounding=ROUND_HALF_EVEN)
    assert str(value) == "1.23456"


# --------------------------------------------------------------------------- summary


def test_policy_summary_reports_the_active_policy() -> None:
    summary = policy_summary()
    assert summary["precision_significant_digits"] == DECIMAL_PRECISION
    assert summary["internal_rounding"] == ROUND_HALF_EVEN
    assert summary["float_inputs"] == "rejected"


# --------------------------------------------------------------------------- properties


@given(st.integers(min_value=-(10**34) + 1, max_value=10**34 - 1))
def test_property_integers_within_precision_round_trip_exactly(value: int) -> None:
    assert to_decimal(value) == Decimal(value)
    assert to_decimal(str(value)) == Decimal(value)


@given(st.floats(allow_nan=True, allow_infinity=True))
def test_property_every_float_is_rejected(value: float) -> None:
    with pytest.raises(NumericPolicyError):
        to_decimal(value)


@given(
    st.decimals(
        allow_nan=False, allow_infinity=False, places=12, min_value=-(10**15), max_value=10**15
    )
)
def test_property_string_round_trip_is_exact_and_deterministic(value: Decimal) -> None:
    text = str(value)
    first = to_decimal(text)
    second = to_decimal(text)
    assert first == value
    assert str(first) == str(second)


@given(st.text(max_size=20))
def test_property_arbitrary_text_never_yields_non_finite_value(text: str) -> None:
    try:
        result = to_decimal(text)
    except NumericPolicyError:
        return
    assert result.is_finite()


@given(
    st.decimals(
        allow_nan=False, allow_infinity=False, places=8, min_value=-(10**6), max_value=10**6
    ),
    st.integers(min_value=0, max_value=8),
)
def test_property_output_rounding_is_within_half_unit(value: Decimal, places: int) -> None:
    rounded = round_for_output(value, places=places, rounding=ROUND_HALF_EVEN)
    assert abs(rounded - value) <= Decimal(1).scaleb(-places) / 2
    assert rounded.as_tuple().exponent == -places
