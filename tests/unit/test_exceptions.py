"""Regression tests: engine exceptions survive copy, deepcopy and pickle unchanged.

Audit finding (Phase 2): the default BaseException.__reduce__ rebuilt exceptions
from their formatted message only. TermSheetValidationError then crashed on
copy/pickle, and NumericPolicyError came back with a corrupted message
('value: coupon_rate: bad').
"""

from __future__ import annotations

import copy
import pickle
from collections.abc import Callable

import pytest

from engine.bonds import parse_bond
from engine.common.exceptions import (
    BondForgeError,
    CalendarError,
    CashFlowError,
    DayCountError,
    DemandError,
    DomainValidationError,
    MarketDataValidationError,
    MissingMarketDataError,
    NumericPolicyError,
    PricingError,
    ScheduleError,
    SettlementError,
    TermSheetValidationError,
    UnsupportedInstrumentError,
    ValidationIssue,
)
from engine.common.precision import to_decimal


def _pickle_with(protocol: int) -> Callable[[BaseException], BaseException]:
    def trip(exc: BaseException) -> BaseException:
        restored: BaseException = pickle.loads(pickle.dumps(exc, protocol=protocol))
        return restored

    return trip


ROUND_TRIPS: dict[str, Callable[[BaseException], BaseException]] = {
    "copy": copy.copy,
    "deepcopy": copy.deepcopy,
    **{
        f"pickle_protocol_{protocol}": _pickle_with(protocol)
        for protocol in range(pickle.HIGHEST_PROTOCOL + 1)
    },
}

round_trip = pytest.mark.parametrize("trip", list(ROUND_TRIPS.values()), ids=list(ROUND_TRIPS))


def _term_sheet_error() -> TermSheetValidationError:
    """A real error produced by the parser, not a hand-built one."""
    with pytest.raises(TermSheetValidationError) as info:
        parse_bond({"instrument_type": "ZERO_COUPON", "principal": "-1"})
    return info.value


def _unsupported_error() -> UnsupportedInstrumentError:
    with pytest.raises(UnsupportedInstrumentError) as info:
        parse_bond({"instrument_type": "CALLABLE", "call_schedule": []})
    return info.value


def _numeric_error() -> NumericPolicyError:
    with pytest.raises(NumericPolicyError) as info:
        to_decimal(0.1, field="coupon_rate")
    return info.value


@round_trip
def test_term_sheet_validation_error_round_trips(
    trip: Callable[[BaseException], BaseException],
) -> None:
    original = _term_sheet_error()
    restored = trip(original)
    assert type(restored) is TermSheetValidationError
    assert isinstance(restored, TermSheetValidationError)
    assert restored.issues == original.issues
    assert restored.fields == original.fields
    assert str(restored) == str(original)
    assert restored.args == original.args


@round_trip
def test_unsupported_instrument_error_keeps_its_subclass(
    trip: Callable[[BaseException], BaseException],
) -> None:
    original = _unsupported_error()
    restored = trip(original)
    assert type(restored) is UnsupportedInstrumentError
    assert isinstance(restored, UnsupportedInstrumentError)
    assert restored.issues == original.issues
    assert str(restored) == str(original)


@round_trip
def test_numeric_policy_error_keeps_message_and_field(
    trip: Callable[[BaseException], BaseException],
) -> None:
    original = _numeric_error()
    restored = trip(original)
    assert type(restored) is NumericPolicyError
    assert isinstance(restored, NumericPolicyError)
    assert restored.field == "coupon_rate"
    assert restored.reason == original.reason
    assert str(restored) == str(original)
    assert str(restored).startswith("coupon_rate: float inputs are rejected")
    assert restored.args == original.args


@round_trip
def test_extra_attributes_survive_round_trip(
    trip: Callable[[BaseException], BaseException],
) -> None:
    original = NumericPolicyError("bad", field="principal")
    original.request_id = "req-1"  # type: ignore[attr-defined]
    restored = trip(original)
    assert restored.request_id == "req-1"  # type: ignore[attr-defined]


def test_deepcopy_produces_independent_issue_tuples() -> None:
    original = _term_sheet_error()
    restored = copy.deepcopy(original)
    assert restored.issues == original.issues
    assert restored is not original


def test_validation_issue_is_picklable_and_hashable() -> None:
    issue = ValidationIssue("principal", "must be positive")
    assert pickle.loads(pickle.dumps(issue)) == issue
    assert hash(copy.deepcopy(issue)) == hash(issue)


def test_errors_keep_their_catchable_base_classes() -> None:
    restored = pickle.loads(pickle.dumps(_unsupported_error()))
    assert isinstance(restored, BondForgeError)
    assert isinstance(restored, ValueError)


def test_term_sheet_error_requires_at_least_one_issue() -> None:
    with pytest.raises(ValueError, match="at least one issue"):
        TermSheetValidationError([])


@round_trip
def test_market_data_errors_round_trip(trip: Callable[[BaseException], BaseException]) -> None:
    validation = MarketDataValidationError([ValidationIssue("quotes[0].value", "bad")])
    restored = trip(validation)
    assert type(restored) is MarketDataValidationError
    assert restored.issues == validation.issues
    assert str(restored) == str(validation) == "invalid market data: quotes[0].value: bad"

    missing = MissingMarketDataError("curve", "INR-ZERO")
    restored_missing = trip(missing)
    assert type(restored_missing) is MissingMarketDataError
    assert (restored_missing.kind, restored_missing.key) == ("curve", "INR-ZERO")
    assert str(restored_missing) == "missing curve: INR-ZERO"
    assert isinstance(restored_missing, LookupError)


def test_term_sheet_and_market_data_errors_share_a_base_but_stay_distinct() -> None:
    assert issubclass(TermSheetValidationError, DomainValidationError)
    assert issubclass(MarketDataValidationError, DomainValidationError)
    assert not issubclass(MarketDataValidationError, TermSheetValidationError)


@round_trip
@pytest.mark.parametrize(
    ("error_type", "prefix"),
    [
        (DayCountError, "invalid day-count input"),
        (CalendarError, "invalid calendar input"),
        (ScheduleError, "invalid schedule input"),
    ],
)
def test_phase_4_errors_round_trip(
    trip: Callable[[BaseException], BaseException],
    error_type: type[DomainValidationError],
    prefix: str,
) -> None:
    error = error_type([ValidationIssue("stub", "an explicit stub rule is required")])
    restored = trip(error)
    assert type(restored) is error_type
    assert isinstance(restored, DomainValidationError)
    assert isinstance(restored, ValueError)
    assert restored.issues == error.issues
    assert str(restored) == f"{prefix}: stub: an explicit stub rule is required"


@round_trip
@pytest.mark.parametrize(
    ("error_type", "prefix"),
    [
        (CashFlowError, "invalid cash-flow input"),
        (SettlementError, "invalid settlement"),
    ],
)
def test_phase_5_errors_round_trip(
    trip: Callable[[BaseException], BaseException],
    error_type: type[DomainValidationError],
    prefix: str,
) -> None:
    error = error_type([ValidationIssue("settlement_date", "is before the issue date")])
    restored = trip(error)
    assert type(restored) is error_type
    assert isinstance(restored, DomainValidationError)
    assert isinstance(restored, ValueError)
    assert restored.issues == error.issues
    assert str(restored) == f"{prefix}: settlement_date: is before the issue date"


@round_trip
def test_phase_6_pricing_error_round_trips(trip: Callable[[BaseException], BaseException]) -> None:
    error = PricingError([ValidationIssue("curve.currency", "currencies are never mixed")])
    restored = trip(error)
    assert type(restored) is PricingError
    assert isinstance(restored, DomainValidationError)
    assert restored.issues == error.issues
    assert str(restored) == "invalid pricing input: curve.currency: currencies are never mixed"


@round_trip
def test_phase_7_demand_error_round_trips(trip: Callable[[BaseException], BaseException]) -> None:
    error = DemandError([ValidationIssue("second.price", "elasticity is undefined")])
    restored = trip(error)
    assert type(restored) is DemandError
    assert isinstance(restored, DomainValidationError)
    assert restored.issues == error.issues
    assert str(restored) == "invalid demand input: second.price: elasticity is undefined"
