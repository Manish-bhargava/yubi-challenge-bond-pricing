"""Tests for the immutable bond models (direct, typed construction)."""

from __future__ import annotations

import dataclasses
from datetime import date, datetime
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from engine.bonds.conventions import (
    BusinessDayConvention,
    CouponFrequency,
    DayCountConvention,
    InstrumentType,
)
from engine.bonds.models import Bond, ConventionSet, TermSheet
from engine.common.exceptions import TermSheetValidationError

CONVENTIONS = ConventionSet(
    day_count=DayCountConvention.ACT_365_FIXED,
    business_day_convention=BusinessDayConvention.FOLLOWING,
    calendar="WEEKENDS_ONLY",
)


def fixed_terms(**overrides: object) -> dict[str, object]:
    terms: dict[str, object] = {
        "instrument_type": InstrumentType.FIXED_RATE_BULLET,
        "currency": "INR",
        "principal": Decimal("1000000"),
        "issue_date": date(2024, 1, 15),
        "maturity_date": date(2029, 1, 15),
        "conventions": CONVENTIONS,
        "redemption_percent": Decimal("100"),
        "coupon_rate": Decimal("0.075"),
        "coupon_frequency": CouponFrequency.SEMI_ANNUAL,
    }
    terms.update(overrides)
    return terms


def zero_terms(**overrides: object) -> dict[str, object]:
    terms = fixed_terms(
        instrument_type=InstrumentType.ZERO_COUPON, coupon_rate=None, coupon_frequency=None
    )
    terms.update(overrides)
    return terms


def issue_fields(terms: dict[str, object]) -> frozenset[str]:
    with pytest.raises(TermSheetValidationError) as info:
        TermSheet(**terms)  # type: ignore[arg-type]
    return info.value.fields


# --------------------------------------------------------------------------- valid construction


def test_valid_fixed_rate_bullet_keeps_exact_values() -> None:
    sheet = TermSheet(**fixed_terms())  # type: ignore[arg-type]
    assert sheet.instrument_type is InstrumentType.FIXED_RATE_BULLET
    assert sheet.coupon_rate == Decimal("0.075")
    assert sheet.coupon_frequency is CouponFrequency.SEMI_ANNUAL
    assert str(sheet.principal) == "1000000"


def test_valid_zero_coupon_has_no_coupon_terms() -> None:
    sheet = TermSheet(**zero_terms())  # type: ignore[arg-type]
    assert sheet.coupon_rate is None
    assert sheet.coupon_frequency is None
    bond = Bond(bond_id="ZCB-2029", term_sheet=sheet)
    assert bond.is_zero_coupon
    assert bond.instrument_type is InstrumentType.ZERO_COUPON


@pytest.mark.parametrize("frequency", list(CouponFrequency))
def test_every_declared_frequency_is_accepted(frequency: CouponFrequency) -> None:
    assert TermSheet(**fixed_terms(coupon_frequency=frequency)).coupon_frequency is frequency  # type: ignore[arg-type]


@pytest.mark.parametrize("rate", [Decimal("0.0001"), Decimal("1"), Decimal("1E-10")])
def test_extreme_but_valid_coupon_rates_are_accepted(rate: Decimal) -> None:
    assert TermSheet(**fixed_terms(coupon_rate=rate)).coupon_rate == rate  # type: ignore[arg-type]


def test_one_day_tenor_is_accepted() -> None:
    sheet = TermSheet(**fixed_terms(maturity_date=date(2024, 1, 16)))  # type: ignore[arg-type]
    assert (sheet.maturity_date - sheet.issue_date).days == 1


def test_extreme_but_valid_principal_is_accepted() -> None:
    assert TermSheet(**fixed_terms(principal=Decimal("1E+20"))).principal == Decimal("1E+20")  # type: ignore[arg-type]
    assert TermSheet(**fixed_terms(principal=Decimal("0.01"))).principal == Decimal("0.01")  # type: ignore[arg-type]


# --------------------------------------------------------------------------- invalid values


@pytest.mark.parametrize(
    "principal", [Decimal(0), Decimal("-0"), Decimal(-1), Decimal("NaN"), Decimal("Infinity")]
)
def test_non_positive_or_non_finite_principal_is_rejected(principal: Decimal) -> None:
    assert issue_fields(fixed_terms(principal=principal)) == {"principal"}


@pytest.mark.parametrize("principal", [1000.0, 1000, "1000"])
def test_principal_must_already_be_a_decimal(principal: object) -> None:
    assert issue_fields(fixed_terms(principal=principal)) == {"principal"}


@pytest.mark.parametrize(
    ("issue", "maturity"),
    [
        (date(2024, 1, 15), date(2024, 1, 15)),  # same day
        (date(2024, 1, 15), date(2024, 1, 14)),  # reversed
        (date(2030, 1, 1), date(2024, 1, 1)),
    ],
)
def test_maturity_must_be_strictly_after_issue(issue: date, maturity: date) -> None:
    assert issue_fields(fixed_terms(issue_date=issue, maturity_date=maturity)) == {"maturity_date"}


@pytest.mark.parametrize("bad", [datetime(2024, 1, 15, 9, 30), "2024-01-15", None])
def test_dates_must_be_plain_dates(bad: object) -> None:
    assert issue_fields(fixed_terms(issue_date=bad)) == {"issue_date"}


@pytest.mark.parametrize("field", ["coupon_rate", "coupon_frequency"])
def test_fixed_rate_bond_requires_coupon_terms(field: str) -> None:
    assert issue_fields(fixed_terms(**{field: None})) == {field}


@pytest.mark.parametrize(
    "rate", [Decimal(0), Decimal("-0.01"), Decimal("1.0001"), Decimal("7.5"), Decimal("NaN")]
)
def test_invalid_fixed_coupon_rate_is_rejected(rate: Decimal) -> None:
    assert issue_fields(fixed_terms(coupon_rate=rate)) == {"coupon_rate"}


def test_percent_entered_as_fraction_gets_an_explanatory_message() -> None:
    with pytest.raises(TermSheetValidationError, match=r"0\.075 means 7\.5%"):
        TermSheet(**fixed_terms(coupon_rate=Decimal("7.5")))  # type: ignore[arg-type]


@pytest.mark.parametrize("frequency", [2, "SEMI_ANNUAL", 0])
def test_coupon_frequency_must_be_the_enum(frequency: object) -> None:
    assert issue_fields(fixed_terms(coupon_frequency=frequency)) == {"coupon_frequency"}


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"coupon_rate": Decimal("0.05")}, {"coupon_rate"}),
        ({"coupon_frequency": CouponFrequency.ANNUAL}, {"coupon_frequency"}),
        (
            {"coupon_rate": Decimal(0), "coupon_frequency": CouponFrequency.ANNUAL},
            {"coupon_rate", "coupon_frequency"},
        ),
    ],
)
def test_zero_coupon_with_coupon_terms_is_rejected(
    overrides: dict[str, object], expected: set[str]
) -> None:
    assert issue_fields(zero_terms(**overrides)) == expected


def test_zero_coupon_rejects_frequency_dependent_day_count() -> None:
    icma = ConventionSet(
        day_count=DayCountConvention.ACT_ACT_ICMA,
        business_day_convention=BusinessDayConvention.FOLLOWING,
        calendar="WEEKENDS_ONLY",
    )
    assert issue_fields(zero_terms(conventions=icma)) == {"day_count"}
    # The same convention is fine for a coupon-paying bond.
    assert TermSheet(**fixed_terms(conventions=icma)).conventions is icma  # type: ignore[arg-type]


@pytest.mark.parametrize("currency", ["inr", "IN", "INRR", "US$", "", None, "\uff29\uff2e\uff32"])
# The last case is a fullwidth look-alike of "INR".
def test_currency_must_match_iso_4217_format(currency: object) -> None:
    assert issue_fields(fixed_terms(currency=currency)) == {"currency"}


@pytest.mark.parametrize("instrument", ["FIXED_RATE_BULLET", "FLOATING_RATE", None])
def test_instrument_type_must_be_the_enum(instrument: object) -> None:
    assert "instrument_type" in issue_fields(fixed_terms(instrument_type=instrument))


@pytest.mark.parametrize("redemption", [Decimal(0), Decimal(-100), Decimal("NaN")])
def test_redemption_percent_must_be_positive(redemption: Decimal) -> None:
    assert issue_fields(fixed_terms(redemption_percent=redemption)) == {"redemption_percent"}


def test_all_problems_are_reported_together() -> None:
    fields = issue_fields(
        fixed_terms(
            principal=Decimal(-1),
            currency="inr",
            maturity_date=date(2020, 1, 1),
            coupon_rate=None,
        )
    )
    assert fields == {"principal", "currency", "maturity_date", "coupon_rate"}


# --------------------------------------------------------------------------- conventions & bond


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"day_count": "ACT_365_FIXED"}, "day_count"),
        ({"business_day_convention": "FOLLOWING"}, "business_day_convention"),
        ({"calendar": "weekends_only"}, "calendar"),
        ({"calendar": ""}, "calendar"),
        ({"calendar": "A" * 33}, "calendar"),
    ],
)
def test_convention_set_validates_each_reference(overrides: dict[str, object], field: str) -> None:
    values: dict[str, object] = {
        "day_count": DayCountConvention.ACT_360,
        "business_day_convention": BusinessDayConvention.MODIFIED_FOLLOWING,
        "calendar": "WEEKENDS_ONLY",
    }
    values.update(overrides)
    with pytest.raises(TermSheetValidationError) as info:
        ConventionSet(**values)  # type: ignore[arg-type]
    assert info.value.fields == {field}


@pytest.mark.parametrize("bond_id", ["", " ABC", "ABC ", "-ABC", "A" * 65, None, 123])
def test_invalid_bond_ids_are_rejected(bond_id: object) -> None:
    sheet = TermSheet(**fixed_terms())  # type: ignore[arg-type]
    with pytest.raises(TermSheetValidationError) as info:
        Bond(bond_id=bond_id, term_sheet=sheet)  # type: ignore[arg-type]
    assert info.value.fields == {"bond_id"}


@pytest.mark.parametrize("bond_id", ["INE002A08427", "GSEC-2033", "a.b_c:d-1", "X" * 64])
def test_valid_bond_ids_are_accepted(bond_id: str) -> None:
    assert Bond(bond_id=bond_id, term_sheet=TermSheet(**fixed_terms())).bond_id == bond_id  # type: ignore[arg-type]


def test_bond_requires_a_term_sheet() -> None:
    with pytest.raises(TermSheetValidationError) as info:
        Bond(bond_id="B1", term_sheet={"principal": "100"})  # type: ignore[arg-type]
    assert info.value.fields == {"term_sheet"}


# --------------------------------------------------------------------------- immutability


def test_models_are_immutable() -> None:
    sheet = TermSheet(**fixed_terms())  # type: ignore[arg-type]
    bond = Bond(bond_id="B1", term_sheet=sheet)
    with pytest.raises(dataclasses.FrozenInstanceError):
        sheet.principal = Decimal(1)  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        bond.bond_id = "B2"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        CONVENTIONS.calendar = "OTHER"  # type: ignore[misc]


def test_models_have_no_instance_dict_for_attribute_injection() -> None:
    sheet = TermSheet(**fixed_terms())  # type: ignore[arg-type]
    with pytest.raises((AttributeError, TypeError)):
        sheet.extra = 1  # type: ignore[attr-defined]


def test_replace_revalidates_so_invalid_copies_cannot_be_made() -> None:
    sheet = TermSheet(**fixed_terms())  # type: ignore[arg-type]
    with pytest.raises(TermSheetValidationError):
        dataclasses.replace(sheet, principal=Decimal(-5))


def test_equal_terms_give_equal_hashable_models() -> None:
    first = Bond(bond_id="B1", term_sheet=TermSheet(**fixed_terms()))  # type: ignore[arg-type]
    second = Bond(bond_id="B1", term_sheet=TermSheet(**fixed_terms()))  # type: ignore[arg-type]
    assert first == second
    assert hash(first) == hash(second)
    assert len({first, second}) == 1


# --------------------------------------------------------------------------- properties

valid_dates = st.dates(min_value=date(1900, 1, 1), max_value=date(2200, 12, 31))


@given(issue=valid_dates, maturity=valid_dates)
def test_property_date_order_alone_decides_validity(issue: date, maturity: date) -> None:
    terms = fixed_terms(issue_date=issue, maturity_date=maturity)
    if maturity > issue:
        assert TermSheet(**terms).maturity_date == maturity  # type: ignore[arg-type]
    else:
        assert issue_fields(terms) == {"maturity_date"}


@given(st.decimals(min_value=Decimal("-1E6"), max_value=Decimal("1E12"), allow_nan=False, places=4))
def test_property_principal_validity_matches_sign(principal: Decimal) -> None:
    terms = fixed_terms(principal=principal)
    if principal > 0:
        assert TermSheet(**terms).principal == principal  # type: ignore[arg-type]
    else:
        assert issue_fields(terms) == {"principal"}
