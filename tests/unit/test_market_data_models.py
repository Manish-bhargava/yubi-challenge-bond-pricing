"""Tests for market quotes, reference-rate observations, tenors and units."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum

import pytest
from hypothesis import given
from hypothesis import strategies as st

from engine.bonds import DayCountConvention
from engine.common.exceptions import MarketDataValidationError
from engine.market_data import (
    Compounding,
    MarketQuote,
    QuoteType,
    RateObservation,
    Tenor,
    TenorUnit,
    ValueUnit,
    parse_market_quote,
    parse_rate_observation,
    to_decimal_fraction,
)
from engine.market_data import models as market_data_models

_DROP = object()


def price_kwargs(**overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "instrument_id": "FRB-2029",
        "quote_type": QuoteType.CLEAN_PRICE,
        "value": Decimal("101.25"),
        "unit": ValueUnit.PERCENT_OF_PAR,
        "currency": "INR",
        "observation_date": date(2024, 6, 28),
        "source": "synthetic",
    }
    kwargs.update(overrides)
    return kwargs


def yield_kwargs(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "quote_type": QuoteType.YIELD_TO_MATURITY,
        "value": Decimal("7.10"),
        "unit": ValueUnit.PERCENT,
        "compounding": Compounding.SEMI_ANNUAL,
        "day_count": DayCountConvention.ACT_365_FIXED,
    }
    base.update(overrides)
    return price_kwargs(**base)


def rate_kwargs(**overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "rate_id": "REF-RATE",
        "tenor": Tenor(3, TenorUnit.MONTH),
        "value": Decimal("0.0675"),
        "unit": ValueUnit.DECIMAL_FRACTION,
        "compounding": Compounding.SIMPLE,
        "day_count": DayCountConvention.ACT_360,
        "currency": "INR",
        "observation_date": date(2024, 6, 27),
        "source": "synthetic",
    }
    kwargs.update(overrides)
    return kwargs


def quote_raw(**overrides: object) -> dict[str, object]:
    raw: dict[str, object] = {
        "instrument_id": "FRB-2029",
        "quote_type": "CLEAN_PRICE",
        "value": "101.25",
        "unit": "PERCENT_OF_PAR",
        "currency": "INR",
        "observation_date": "2024-06-28",
        "source": "synthetic",
    }
    raw.update(overrides)
    return {k: v for k, v in raw.items() if v is not _DROP}


def rate_raw(**overrides: object) -> dict[str, object]:
    raw: dict[str, object] = {
        "rate_id": "REF-RATE",
        "tenor": "3M",
        "value": "0.0675",
        "unit": "DECIMAL_FRACTION",
        "compounding": "SIMPLE",
        "day_count": "ACT_360",
        "currency": "INR",
        "observation_date": "2024-06-27",
        "source": "synthetic",
    }
    raw.update(overrides)
    return {k: v for k, v in raw.items() if v is not _DROP}


def quote_fields(**kwargs: object) -> frozenset[str]:
    with pytest.raises(MarketDataValidationError) as info:
        MarketQuote(**kwargs)  # type: ignore[arg-type]
    return info.value.fields


# --------------------------------------------------------------------------- valid quotes and rates


def test_valid_price_quote_keeps_value_and_unit_exactly() -> None:
    quote = MarketQuote(**price_kwargs())  # type: ignore[arg-type]
    assert quote.value == Decimal("101.25")
    assert quote.unit is ValueUnit.PERCENT_OF_PAR
    assert quote.key == ("FRB-2029", "CLEAN_PRICE")


def test_valid_yield_quote_requires_and_keeps_its_rate_basis() -> None:
    quote = MarketQuote(**yield_kwargs())  # type: ignore[arg-type]
    assert quote.compounding is Compounding.SEMI_ANNUAL
    assert quote.day_count is DayCountConvention.ACT_365_FIXED
    assert quote.unit is ValueUnit.PERCENT  # stored as given, never rewritten


def test_valid_rate_observation() -> None:
    rate = RateObservation(**rate_kwargs())  # type: ignore[arg-type]
    assert rate.key == ("REF-RATE", "3M")
    assert str(rate.tenor) == "3M"


@pytest.mark.parametrize("value", ["-0.005", "-0.9999", "0", "5"])
def test_negative_zero_and_large_yields_are_allowed(value: str) -> None:
    quote = MarketQuote(**yield_kwargs(value=Decimal(value), unit=ValueUnit.DECIMAL_FRACTION))  # type: ignore[arg-type]
    assert quote.value == Decimal(value)


def test_aware_timestamps_in_any_offset_are_accepted_and_compare_by_instant() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    a = MarketQuote(**price_kwargs(observed_at=datetime(2024, 6, 28, 15, 30, tzinfo=ist)))  # type: ignore[arg-type]
    b = MarketQuote(**price_kwargs(observed_at=datetime(2024, 6, 28, 10, 0, tzinfo=UTC)))  # type: ignore[arg-type]
    assert a == b


# --------------------------------------------------------------------------- invalid quotes


@pytest.mark.parametrize("field", ["instrument_id", "source"])
@pytest.mark.parametrize("value", ["", " FRB", "FRB ", None, 42])
def test_missing_or_malformed_identifiers_are_rejected(field: str, value: object) -> None:
    assert quote_fields(**price_kwargs(**{field: value})) == {field}


@pytest.mark.parametrize("value", [101.25, 101, "101.25", Decimal("NaN"), Decimal("Infinity")])
def test_price_value_must_be_a_finite_decimal(value: object) -> None:
    assert quote_fields(**price_kwargs(value=value)) == {"value"}


@pytest.mark.parametrize("value", ["0", "-1", "-0.01"])
def test_price_must_be_positive(value: str) -> None:
    assert quote_fields(**price_kwargs(value=Decimal(value))) == {"value"}


def test_more_than_34_significant_digits_is_rejected() -> None:
    assert quote_fields(**price_kwargs(value=Decimal("1." + "1" * 34))) == {"value"}


@pytest.mark.parametrize("unit", [ValueUnit.PERCENT, ValueUnit.DECIMAL_FRACTION, "PERCENT_OF_PAR"])
def test_price_quote_requires_percent_of_par_unit(unit: object) -> None:
    assert quote_fields(**price_kwargs(unit=unit)) == {"unit"}


@pytest.mark.parametrize("unit", [ValueUnit.PERCENT_OF_PAR, None, "PERCENT"])
def test_yield_quote_requires_a_rate_unit(unit: object) -> None:
    assert quote_fields(**yield_kwargs(unit=unit)) == {"unit"}


@pytest.mark.parametrize("field", ["compounding", "day_count"])
def test_yield_quote_requires_explicit_rate_basis(field: str) -> None:
    assert quote_fields(**yield_kwargs(**{field: None})) == {field}


@pytest.mark.parametrize(
    ("field", "value"),
    [("compounding", Compounding.ANNUAL), ("day_count", DayCountConvention.ACT_360)],
)
def test_price_quote_must_not_carry_rate_basis(field: str, value: object) -> None:
    assert quote_fields(**price_kwargs(**{field: value})) == {field}


@pytest.mark.parametrize(
    ("value", "unit"),
    [
        ("-1", ValueUnit.DECIMAL_FRACTION),
        ("-100", ValueUnit.PERCENT),
        ("-10000", ValueUnit.BASIS_POINTS),
        ("-150", ValueUnit.PERCENT),
    ],
)
def test_rates_at_or_below_minus_100_percent_are_rejected_in_every_unit(
    value: str, unit: ValueUnit
) -> None:
    assert quote_fields(**yield_kwargs(value=Decimal(value), unit=unit)) == {"value"}


@pytest.mark.parametrize("quote_type", ["CLEAN_PRICE", None, 1])
def test_quote_type_must_be_the_enum(quote_type: object) -> None:
    assert "quote_type" in quote_fields(**price_kwargs(quote_type=quote_type))


@pytest.mark.parametrize("currency", ["inr", "IN", "INRR", "", None])
def test_currency_follows_the_iso_format_policy(currency: object) -> None:
    assert quote_fields(**price_kwargs(currency=currency)) == {"currency"}


@pytest.mark.parametrize("value", [datetime(2024, 6, 28, 10), "2024-06-28", None])
def test_observation_date_must_be_a_plain_date(value: object) -> None:
    assert quote_fields(**price_kwargs(observation_date=value)) == {"observation_date"}


@pytest.mark.parametrize("value", [datetime(2024, 6, 28, 10, 0), date(2024, 6, 28), "2024"])
def test_observed_at_must_be_timezone_aware(value: object) -> None:
    assert quote_fields(**price_kwargs(observed_at=value)) == {"observed_at"}


def test_quotes_are_immutable() -> None:
    quote = MarketQuote(**price_kwargs())  # type: ignore[arg-type]
    with pytest.raises(dataclasses.FrozenInstanceError):
        quote.value = Decimal(1)  # type: ignore[misc]


# --------------------------------------------------------------------------- rates and tenors


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rate_id", ""),
        ("tenor", "3M"),
        ("value", 0.0675),
        ("unit", ValueUnit.PERCENT_OF_PAR),
        ("compounding", None),
        ("day_count", "ACT_360"),
        ("currency", "usd"),
        ("observation_date", None),
        ("source", ""),
    ],
)
def test_invalid_rate_observation_fields(field: str, value: object) -> None:
    with pytest.raises(MarketDataValidationError) as info:
        RateObservation(**rate_kwargs(**{field: value}))  # type: ignore[arg-type]
    assert info.value.fields == {field}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1D", (1, TenorUnit.DAY)),
        ("2W", (2, TenorUnit.WEEK)),
        ("18M", (18, TenorUnit.MONTH)),
        ("30Y", (30, TenorUnit.YEAR)),
        ("9999D", (9999, TenorUnit.DAY)),
    ],
)
def test_valid_tenors_parse_and_print_canonically(
    text: str, expected: tuple[int, TenorUnit]
) -> None:
    tenor = Tenor.parse(text)
    assert (tenor.count, tenor.unit) == expected
    assert str(tenor) == text


@pytest.mark.parametrize(
    "text", ["0M", "-1Y", "3X", "M3", "", "3m", " 3M", "03M", "10000D", "ON", "1.5Y", 3, None]
)
def test_invalid_tenors_are_rejected(text: object) -> None:
    with pytest.raises(MarketDataValidationError) as info:
        Tenor.parse(text)
    assert info.value.fields == {"tenor"}


@pytest.mark.parametrize("count", [0, -1, 10000, True, 1.0])
def test_tenor_count_is_validated_on_direct_construction(count: object) -> None:
    with pytest.raises(MarketDataValidationError):
        Tenor(count, TenorUnit.MONTH)  # type: ignore[arg-type]


def test_tenors_are_kept_as_written_12m_is_not_1y() -> None:
    assert Tenor.parse("12M") != Tenor.parse("1Y")


# --------------------------------------------------------------------------- units


@pytest.mark.parametrize(
    ("value", "unit", "fraction"),
    [
        ("0.05", ValueUnit.DECIMAL_FRACTION, "0.05"),
        ("5", ValueUnit.PERCENT, "0.05"),
        ("500", ValueUnit.BASIS_POINTS, "0.05"),
        ("7.125", ValueUnit.PERCENT, "0.07125"),
        ("-25", ValueUnit.BASIS_POINTS, "-0.0025"),
    ],
)
def test_rate_unit_conversion_is_exact(value: str, unit: ValueUnit, fraction: str) -> None:
    assert to_decimal_fraction(Decimal(value), unit) == Decimal(fraction)


def test_prices_are_never_converted_to_rates() -> None:
    with pytest.raises(ValueError, match="not a rate unit"):
        to_decimal_fraction(Decimal("101"), ValueUnit.PERCENT_OF_PAR)


# --------------------------------------------------------------------------- parsers


def test_parse_price_and_yield_quotes() -> None:
    assert parse_market_quote(quote_raw()) == MarketQuote(**price_kwargs())  # type: ignore[arg-type]
    parsed_yield = parse_market_quote(
        quote_raw(
            quote_type="YIELD_TO_MATURITY",
            value="7.10",
            unit="PERCENT",
            compounding="SEMI_ANNUAL",
            day_count="ACT_365_FIXED",
            observed_at="2024-06-28T15:30:00+05:30",
        )
    )
    assert parsed_yield.observed_at == datetime(2024, 6, 28, 10, 0, tzinfo=UTC)


def test_parse_rate_observation() -> None:
    assert parse_rate_observation(rate_raw()) == RateObservation(**rate_kwargs())  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"value": 101.25}, "value"),
        ({"value": "NaN"}, "value"),
        ({"unit": "PCT"}, "unit"),
        ({"quote_type": "MID_PRICE"}, "quote_type"),
        ({"observation_date": "2024-02-30"}, "observation_date"),
        ({"observed_at": "2024-06-28T10:00:00"}, "observed_at"),  # no offset
        ({"observed_at": "2024-06-28"}, "observed_at"),
        ({"instrument_id": _DROP}, "instrument_id"),
        ({"price_type": "x"}, "price_type"),  # unknown key catches typos
    ],
)
def test_quote_parser_rejects_bad_input(overrides: dict[str, object], field: str) -> None:
    with pytest.raises(MarketDataValidationError) as info:
        parse_market_quote(quote_raw(**overrides))
    assert info.value.fields == {field}


def test_yield_quote_without_basis_is_not_given_a_default() -> None:
    with pytest.raises(MarketDataValidationError) as info:
        parse_market_quote(quote_raw(quote_type="YIELD_TO_MATURITY", value="7.1", unit="PERCENT"))
    assert info.value.fields == {"compounding", "day_count"}


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"tenor": "3X"}, "tenor"),
        ({"tenor": _DROP}, "tenor"),
        ({"compounding": _DROP}, "compounding"),
    ],
)
def test_rate_parser_rejects_bad_input(overrides: dict[str, object], field: str) -> None:
    with pytest.raises(MarketDataValidationError) as info:
        parse_rate_observation(rate_raw(**overrides))
    assert info.value.fields == {field}


@pytest.mark.parametrize("raw", [None, [], "quote"])
def test_non_mapping_input_is_rejected(raw: object) -> None:
    with pytest.raises(MarketDataValidationError):
        parse_market_quote(raw)
    with pytest.raises(MarketDataValidationError):
        parse_rate_observation(raw)


def test_to_dict_round_trips_through_the_parser() -> None:
    quote = MarketQuote(**yield_kwargs(observed_at=datetime(2024, 6, 28, 10, tzinfo=UTC)))  # type: ignore[arg-type]
    assert parse_market_quote(quote.to_dict()) == quote
    rate = RateObservation(**rate_kwargs())  # type: ignore[arg-type]
    assert parse_rate_observation(rate.to_dict()) == rate


# --------------------------------------------------------------------- coverage of remaining paths


@pytest.mark.parametrize(
    "value", ["2024-06-28T25:00:00Z", "2024-02-30T10:00:00Z", "2024-06-28T10:61:00Z"]
)
def test_well_formed_but_impossible_timestamps_are_rejected(value: str) -> None:
    with pytest.raises(MarketDataValidationError, match="not a valid timestamp") as info:
        parse_market_quote(quote_raw(observed_at=value))
    assert info.value.fields == {"observed_at"}


def test_parser_accepts_aware_datetime_objects_and_rejects_naive_ones() -> None:
    aware = datetime(2024, 6, 28, 10, tzinfo=UTC)
    assert parse_market_quote(quote_raw(observed_at=aware)).observed_at == aware
    with pytest.raises(MarketDataValidationError) as info:
        parse_market_quote(quote_raw(observed_at=datetime(2024, 6, 28, 10)))
    assert info.value.fields == {"observed_at"}


def test_rate_with_capture_time_round_trips() -> None:
    rate = RateObservation(**rate_kwargs(observed_at=datetime(2024, 6, 27, 18, tzinfo=UTC)))  # type: ignore[arg-type]
    assert parse_rate_observation(rate.to_dict()) == rate


class _ExtendedQuoteType(Enum):
    CLEAN_PRICE = "CLEAN_PRICE"
    DIRTY_PRICE = "DIRTY_PRICE"
    YIELD_TO_MATURITY = "YIELD_TO_MATURITY"
    SPREAD = "SPREAD"


def test_unhandled_quote_type_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(market_data_models, "QuoteType", _ExtendedQuoteType)
    with pytest.raises(MarketDataValidationError, match="no validation rules"):
        MarketQuote(**price_kwargs(quote_type=_ExtendedQuoteType.SPREAD))  # type: ignore[arg-type]


# --------------------------------------------------------------------- canonical decimals (F1, F6)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0", "0"),
        ("0.00", "0"),
        ("-0", "0"),
        ("-0.00", "0"),
        ("0E+5", "0"),
        ("-0E-7", "0"),
        ("100", "100"),
        ("100.00", "100"),
        ("1E+2", "100"),
        ("1.5E+3", "1500"),
        ("2.50E+6", "2500000"),
        ("0.050", "0.05"),
        ("5E-3", "0.005"),
        ("1.20E-10", "0.00000000012"),
        ("-7.1000", "-7.1"),
        ("101.25", "101.25"),
        ("1E+100", "1" + "0" * 100),
        ("1E+101", "1E+101"),
        ("1E-101", "1E-101"),
    ],
)
def test_canonical_decimal_is_plain_scale_free_and_sign_of_zero_free(
    value: str, expected: str
) -> None:
    assert market_data_models.canonical_decimal(Decimal(value)) == expected


def test_canonical_decimal_does_not_change_the_stored_value() -> None:
    kwargs = yield_kwargs(value=Decimal("-0.00"), unit=ValueUnit.DECIMAL_FRACTION)
    quote = MarketQuote(**kwargs)  # type: ignore[arg-type]
    assert str(quote.value) == "-0.00"
    assert quote.to_dict(canonical=True)["value"] == "0"
    assert quote.to_dict()["value"] == "-0.00"


# Policy-valid inputs only: at most 34 significant digits (models reject more).
_POLICY_DECIMALS = st.builds(
    lambda sign, digits, exponent: Decimal((sign, tuple(int(c) for c in digits), exponent)),
    st.integers(0, 1),
    st.text("0123456789", min_size=1, max_size=34),
    st.integers(-60, 60),
)


@given(_POLICY_DECIMALS)
def test_property_canonical_decimal_round_trips_to_an_equal_value(value: Decimal) -> None:
    text = market_data_models.canonical_decimal(value)
    assert Decimal(text) == value
    assert "E" not in text
    assert market_data_models.canonical_decimal(Decimal(text)) == text


# --------------------------------------------------------------------- timestamp spelling (F5)


@pytest.mark.parametrize(
    "text",
    [
        "2024-06-28T10:00:00Z",
        "2024-06-28T10:00:00+00:00",
        "2024-06-28T10:00:00-00:00",
        "2024-06-28T15:30:00+05:30",
        "2024-06-28T06:00:00-04:00",
        "2024-06-28T10:00:00.123456Z",
    ],
)
def test_timestamp_spelling_survives_a_round_trip(text: str) -> None:
    quote = parse_market_quote(quote_raw(observed_at=text))
    assert quote.to_dict()["observed_at"] == text
    assert parse_market_quote(quote.to_dict()) == quote


def test_z_and_zero_offsets_are_the_same_instant_and_the_same_canonical_text() -> None:
    spellings = ["2024-06-28T10:00:00Z", "2024-06-28T10:00:00+00:00", "2024-06-28T15:30:00+05:30"]
    quotes = [parse_market_quote(quote_raw(observed_at=s)) for s in spellings]
    assert quotes[0] == quotes[1] == quotes[2]
    assert len({hash(q) for q in quotes}) == 1
    assert {q.to_dict(canonical=True)["observed_at"] for q in quotes} == {
        "2024-06-28T10:00:00+00:00"
    }


def test_directly_constructed_utc_timestamp_is_written_with_z() -> None:
    quote = MarketQuote(**price_kwargs(observed_at=datetime(2024, 6, 28, 10, tzinfo=UTC)))  # type: ignore[arg-type]
    assert quote.to_dict()["observed_at"] == "2024-06-28T10:00:00Z"
