"""Tests for parsing untrusted term-sheet input (engine.bonds.term_sheets)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest

from engine.bonds import (
    BusinessDayConvention,
    CouponFrequency,
    DayCountConvention,
    InstrumentType,
    parse_bond,
)
from engine.common.exceptions import TermSheetValidationError, UnsupportedInstrumentError


def fixed_raw(**overrides: object) -> dict[str, object]:
    raw: dict[str, object] = {
        "bond_id": "FRB-2029",
        "instrument_type": "FIXED_RATE_BULLET",
        "currency": "INR",
        "principal": "1000000",
        "issue_date": "2024-01-15",
        "maturity_date": "2029-01-15",
        "coupon_rate": "0.075",
        "coupon_frequency": "SEMI_ANNUAL",
        "day_count": "ACT_365_FIXED",
        "business_day_convention": "FOLLOWING",
        "calendar": "WEEKENDS_ONLY",
    }
    raw.update(overrides)
    return {k: v for k, v in raw.items() if v is not _DROP}


_DROP = object()


def zero_raw(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "bond_id": "ZCB-2029",
        "instrument_type": "ZERO_COUPON",
        "coupon_rate": _DROP,
        "coupon_frequency": _DROP,
    }
    base.update(overrides)
    return fixed_raw(**base)


def issue_fields(raw: object) -> frozenset[str]:
    with pytest.raises(TermSheetValidationError) as info:
        parse_bond(raw)
    return info.value.fields


# --------------------------------------------------------------------------- valid


def test_parses_fixed_rate_bullet_with_exact_decimals() -> None:
    bond = parse_bond(fixed_raw())
    sheet = bond.term_sheet
    assert bond.bond_id == "FRB-2029"
    assert sheet.instrument_type is InstrumentType.FIXED_RATE_BULLET
    assert sheet.principal == Decimal("1000000")
    assert sheet.coupon_rate == Decimal("0.075")
    assert sheet.coupon_frequency is CouponFrequency.SEMI_ANNUAL
    assert sheet.issue_date == date(2024, 1, 15)
    assert sheet.conventions.day_count is DayCountConvention.ACT_365_FIXED
    assert sheet.conventions.business_day_convention is BusinessDayConvention.FOLLOWING
    assert sheet.conventions.calendar == "WEEKENDS_ONLY"


def test_parses_zero_coupon() -> None:
    bond = parse_bond(zero_raw())
    assert bond.is_zero_coupon
    assert bond.term_sheet.coupon_rate is None


def test_redemption_defaults_to_par_and_is_stored_explicitly() -> None:
    assert parse_bond(fixed_raw()).term_sheet.redemption_percent == Decimal("100")
    assert parse_bond(fixed_raw(redemption_percent="102.5")).term_sheet.redemption_percent == (
        Decimal("102.5")
    )


def test_parses_from_decoded_json_and_accepts_integer_principal() -> None:
    payload = json.dumps(fixed_raw(principal=500))
    assert parse_bond(json.loads(payload)).term_sheet.principal == Decimal(500)


def test_accepts_python_date_objects() -> None:
    bond = parse_bond(fixed_raw(issue_date=date(2024, 1, 15)))
    assert bond.term_sheet.issue_date == date(2024, 1, 15)


def test_parsing_is_deterministic() -> None:
    assert parse_bond(fixed_raw()) == parse_bond(fixed_raw())


def test_input_mapping_is_not_mutated() -> None:
    raw = fixed_raw()
    snapshot = dict(raw)
    parse_bond(raw)
    assert raw == snapshot


# --------------------------------------------------------------------- unsupported instruments


@pytest.mark.parametrize("instrument", ["FLOATING_RATE", "CALLABLE", "PUTTABLE", "AMORTIZING"])
def test_known_unsupported_instruments_are_rejected_explicitly(instrument: str) -> None:
    with pytest.raises(UnsupportedInstrumentError, match="recognised but not supported") as info:
        parse_bond(fixed_raw(instrument_type=instrument))
    assert info.value.fields == {"instrument_type"}


@pytest.mark.parametrize(
    ("feature_key", "feature"),
    [
        ("floating_index", "FLOATING_RATE"),
        ("call_schedule", "CALLABLE"),
        ("put_schedule", "PUTTABLE"),
        ("amortization_schedule", "AMORTIZING"),
    ],
)
def test_unsupported_features_on_a_supported_type_are_rejected(
    feature_key: str, feature: str
) -> None:
    with pytest.raises(UnsupportedInstrumentError, match=feature):
        parse_bond(fixed_raw(**{feature_key: [{"date": "2026-01-15", "price": "101"}]}))


@pytest.mark.parametrize("instrument", ["PERPETUAL", "fixed_rate_bullet", "", 1, None])
def test_unknown_instrument_types_are_invalid(instrument: object) -> None:
    with pytest.raises(TermSheetValidationError) as info:
        parse_bond(fixed_raw(instrument_type=instrument))
    assert not isinstance(info.value, UnsupportedInstrumentError)
    assert "instrument_type" in info.value.fields


# --------------------------------------------------------------------------- numeric policy


@pytest.mark.parametrize(
    "principal", [1000000.0, "1e6.5", "NaN", "Infinity", "1_000", " 100", True, "", None]
)
def test_principal_must_satisfy_decimal_policy(principal: object) -> None:
    assert issue_fields(fixed_raw(principal=principal)) == {"principal"}


@pytest.mark.parametrize("rate", [0.075, "7.5%", "abc", "0", "-0.01", "1.5"])
def test_invalid_coupon_rate_inputs(rate: object) -> None:
    assert issue_fields(fixed_raw(coupon_rate=rate)) == {"coupon_rate"}


@pytest.mark.parametrize("principal", ["0", "-1", "-0.00"])
def test_non_positive_principal_strings_are_rejected(principal: str) -> None:
    assert issue_fields(fixed_raw(principal=principal)) == {"principal"}


# --------------------------------------------------------------------------- dates


@pytest.mark.parametrize(
    "value",
    ["2024-02-30", "2023-02-29", "15-01-2024", "2024/01/15", "20240115", "2024-1-5", 20240115],
)
def test_malformed_or_impossible_dates_are_rejected(value: object) -> None:
    assert issue_fields(fixed_raw(issue_date=value)) == {"issue_date"}


def test_leap_day_is_a_valid_date() -> None:
    assert parse_bond(fixed_raw(issue_date="2024-02-29")).term_sheet.issue_date == date(2024, 2, 29)


def test_maturity_not_after_issue_is_rejected() -> None:
    assert issue_fields(fixed_raw(maturity_date="2024-01-15")) == {"maturity_date"}


# --------------------------------------------------------------------------- coupon consistency


@pytest.mark.parametrize("missing", ["coupon_rate", "coupon_frequency"])
def test_fixed_rate_missing_coupon_information(missing: str) -> None:
    assert issue_fields(fixed_raw(**{missing: _DROP})) == {missing}


@pytest.mark.parametrize("frequency", ["WEEKLY", "semi_annual", 2, "2", "", None])
def test_invalid_coupon_frequency(frequency: object) -> None:
    assert issue_fields(fixed_raw(coupon_frequency=frequency)) == {"coupon_frequency"}


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"coupon_rate": "0.05"}, {"coupon_rate"}),
        ({"coupon_rate": "0"}, {"coupon_rate"}),
        ({"coupon_frequency": "ANNUAL"}, {"coupon_frequency"}),
        (
            {"coupon_rate": "0.05", "coupon_frequency": "ANNUAL"},
            {"coupon_rate", "coupon_frequency"},
        ),
        ({"day_count": "ACT_ACT_ICMA"}, {"day_count"}),
    ],
)
def test_inconsistent_zero_coupon_term_sheets(extra: dict[str, object], expected: set[str]) -> None:
    assert issue_fields(zero_raw(**extra)) == expected


# --------------------------------------------------------------------------- structure


def test_missing_required_fields_are_each_reported() -> None:
    fields = issue_fields({"instrument_type": "ZERO_COUPON"})
    assert fields == {
        "bond_id",
        "currency",
        "principal",
        "issue_date",
        "maturity_date",
        "day_count",
        "business_day_convention",
        "calendar",
    }


def test_unknown_fields_are_rejected_to_catch_typos() -> None:
    assert issue_fields(fixed_raw(coupon_rte="0.05")) == {"coupon_rte"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("day_count", "ACT/365"),
        ("day_count", "act_365_fixed"),
        ("day_count", "ACT_ACT_ISDA"),
        ("business_day_convention", "NEAREST"),
        ("calendar", "weekends only"),
        ("currency", "inr"),
        ("bond_id", ""),
    ],
)
def test_invalid_convention_and_identity_values(field: str, value: object) -> None:
    assert issue_fields(fixed_raw(**{field: value})) == {field}


@pytest.mark.parametrize("raw", [None, [], "bond", 42])
def test_non_mapping_input_is_rejected(raw: object) -> None:
    assert issue_fields(raw) == {"term_sheet"}


def test_every_problem_is_reported_in_one_error_without_duplicates() -> None:
    with pytest.raises(TermSheetValidationError) as info:
        parse_bond(
            fixed_raw(
                bond_id="",
                principal="-5",
                currency="usd",
                maturity_date="2020-01-01",
                coupon_frequency="WEEKLY",
                day_count="ACT/365",
                calendar="bad calendar",
                surprise="x",
            )
        )
    fields = [issue.field for issue in info.value.issues]
    assert set(fields) == {
        "bond_id",
        "principal",
        "currency",
        "maturity_date",
        "coupon_frequency",
        "day_count",
        "calendar",
        "surprise",
    }
    assert len(fields) == len(set(fields)), f"duplicate issues: {fields}"
