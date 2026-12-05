"""Tests for immutable, fingerprinted market-data snapshots."""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import re
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

import engine
from engine.bonds import DayCountConvention
from engine.common.exceptions import MarketDataValidationError, MissingMarketDataError
from engine.market_data import (
    FINGERPRINT_SCHEMA,
    Compounding,
    CurveNode,
    CurveValueType,
    MarketDataSnapshot,
    MarketQuote,
    QuoteType,
    RateObservation,
    Tenor,
    ValueUnit,
    YieldCurve,
    parse_snapshot,
)
from engine.market_data import snapshots as snapshots_module

VALUATION = date(2024, 6, 28)
CREATED = datetime(2024, 6, 28, 12, 0, tzinfo=UTC)
# The directory that holds the ``engine`` package this test process imported. Child
# processes are pointed at exactly this code, so the test depends neither on the
# caller's working directory nor on where the test file itself is located.
ENGINE_FILE = str(Path(engine.__file__).resolve())
SRC = str(Path(ENGINE_FILE).parent.parent)


def make_quote(instrument_id: str = "FRB-2029", **overrides: object) -> MarketQuote:
    kwargs: dict[str, object] = {
        "instrument_id": instrument_id,
        "quote_type": QuoteType.CLEAN_PRICE,
        "value": Decimal("101.25"),
        "unit": ValueUnit.PERCENT_OF_PAR,
        "currency": "INR",
        "observation_date": VALUATION,
        "source": "synthetic",
    }
    kwargs.update(overrides)
    return MarketQuote(**kwargs)  # type: ignore[arg-type]


def make_rate(tenor: str = "3M", **overrides: object) -> RateObservation:
    kwargs: dict[str, object] = {
        "rate_id": "REF-RATE",
        "tenor": Tenor.parse(tenor),
        "value": Decimal("0.0675"),
        "unit": ValueUnit.DECIMAL_FRACTION,
        "compounding": Compounding.SIMPLE,
        "day_count": DayCountConvention.ACT_360,
        "currency": "INR",
        "observation_date": VALUATION - timedelta(days=1),
        "source": "synthetic",
    }
    kwargs.update(overrides)
    return RateObservation(**kwargs)  # type: ignore[arg-type]


def make_curve(curve_id: str = "INR-ZERO", **overrides: object) -> YieldCurve:
    kwargs: dict[str, object] = {
        "curve_id": curve_id,
        "currency": "INR",
        "valuation_date": VALUATION,
        "value_type": CurveValueType.ZERO_RATE,
        "day_count": DayCountConvention.ACT_365_FIXED,
        "source": "synthetic",
        "unit": ValueUnit.DECIMAL_FRACTION,
        "compounding": Compounding.ANNUAL,
        "nodes": (
            CurveNode(date(2025, 6, 28), Decimal("0.068")),
            CurveNode(date(2029, 6, 28), Decimal("0.071")),
        ),
    }
    kwargs.update(overrides)
    return YieldCurve(**kwargs)  # type: ignore[arg-type]


def make_snapshot(**overrides: object) -> MarketDataSnapshot:
    kwargs: dict[str, object] = {
        "snapshot_id": "SNAP-1",
        "valuation_date": VALUATION,
        "created_at": CREATED,
        "max_observation_age_days": 5,
        "quotes": (make_quote("FRB-2029"), make_quote("ZCB-2027")),
        "rates": (make_rate("3M"), make_rate("6M", value=Decimal("0.069"))),
        "curves": (make_curve(),),
    }
    kwargs.update(overrides)
    return MarketDataSnapshot(**kwargs)  # type: ignore[arg-type]


def snapshot_fields(**overrides: object) -> frozenset[str]:
    with pytest.raises(MarketDataValidationError) as info:
        make_snapshot(**overrides)
    return info.value.fields


# ------------------------------------------------------------------------- creation & immutability


def test_valid_snapshot_has_a_sha256_fingerprint() -> None:
    snapshot = make_snapshot()
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", snapshot.fingerprint)
    assert snapshot.sources == ("synthetic",)


def test_snapshot_is_immutable() -> None:
    snapshot = make_snapshot()
    for field in ("quotes", "valuation_date", "fingerprint"):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(snapshot, field, None)
    assert isinstance(snapshot.quotes, tuple)
    with pytest.raises(AttributeError):
        snapshot.quotes.append(make_quote("NEW"))  # type: ignore[attr-defined]


def test_lists_are_frozen_into_tuples_so_callers_cannot_mutate_contents() -> None:
    quotes = [make_quote("FRB-2029")]
    snapshot = make_snapshot(quotes=quotes)
    quotes.append(make_quote("SNEAKY"))
    assert [q.instrument_id for q in snapshot.quotes] == ["FRB-2029"]


def test_building_a_new_snapshot_leaves_the_original_unchanged() -> None:
    original = make_snapshot()
    before = copy.deepcopy(original.to_dict())
    derived = make_snapshot(snapshot_id="SNAP-2", quotes=(*original.quotes, make_quote("NEW-BOND")))
    assert original.to_dict() == before
    assert len(original.quotes) == 2
    assert len(derived.quotes) == 3
    assert derived.fingerprint != original.fingerprint


def test_snapshot_is_hashable_and_equal_for_equal_content() -> None:
    assert make_snapshot() == make_snapshot()
    assert hash(make_snapshot()) == hash(make_snapshot())


# --------------------------------------------------------------------------- fingerprint


def test_fingerprint_is_independent_of_input_order() -> None:
    forward = make_snapshot()
    backward = make_snapshot(
        quotes=tuple(reversed(forward.quotes)), rates=tuple(reversed(forward.rates))
    )
    assert backward.fingerprint == forward.fingerprint
    assert backward == forward


def test_fingerprint_is_independent_of_dict_insertion_order() -> None:
    raw = make_snapshot().to_dict()
    reordered = {key: raw[key] for key in reversed(list(raw))}
    reordered["quotes"] = [dict(reversed(list(q.items()))) for q in raw["quotes"]]
    assert (
        parse_snapshot(reordered, max_observation_age_days=5).fingerprint
        == make_snapshot().fingerprint
    )


def test_fingerprint_ignores_labels_and_policy_but_not_content() -> None:
    base = make_snapshot().fingerprint
    assert make_snapshot(snapshot_id="OTHER").fingerprint == base
    assert make_snapshot(created_at=CREATED + timedelta(hours=1)).fingerprint == base
    assert make_snapshot(max_observation_age_days=None).fingerprint == base


def test_fingerprint_ignores_decimal_scale_and_timestamp_offset() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    a = make_snapshot(
        quotes=(
            make_quote(value=Decimal("101.25"), observed_at=datetime(2024, 6, 28, 10, tzinfo=UTC)),
        )
    )
    b = make_snapshot(
        quotes=(
            make_quote(
                value=Decimal("101.2500"), observed_at=datetime(2024, 6, 28, 15, 30, tzinfo=ist)
            ),
        )
    )
    assert a.fingerprint == b.fingerprint


@pytest.mark.parametrize(
    "change",
    [
        {"valuation_date": date(2024, 6, 29)},
        {"quotes": (make_quote("FRB-2029", value=Decimal("101.26")), make_quote("ZCB-2027"))},
        {"quotes": (make_quote("FRB-2029", source="vendor-b"), make_quote("ZCB-2027"))},
        {
            "quotes": (
                make_quote("FRB-2029", quote_type=QuoteType.DIRTY_PRICE),
                make_quote("ZCB-2027"),
            )
        },
        {"quotes": (make_quote("FRB-2029"),)},
        {"rates": (make_rate("3M", compounding=Compounding.ANNUAL),)},
        {"curves": (make_curve(nodes=(CurveNode(date(2025, 6, 28), Decimal("0.0681")),)),)},
        {"curves": (make_curve(day_count=DayCountConvention.ACT_360),)},
    ],
)
def test_fingerprint_changes_when_relevant_content_changes(change: dict[str, object]) -> None:
    if "valuation_date" in change:
        change = {**change, "curves": (make_curve(valuation_date=date(2024, 6, 29)),)}
    assert make_snapshot(**change).fingerprint != make_snapshot().fingerprint


def test_equivalent_rates_in_different_units_are_distinct_source_records() -> None:
    fraction = make_snapshot(
        rates=(make_rate(value=Decimal("0.05"), unit=ValueUnit.DECIMAL_FRACTION),)
    )
    percent = make_snapshot(rates=(make_rate(value=Decimal("5"), unit=ValueUnit.PERCENT),))
    assert fraction.fingerprint != percent.fingerprint


def test_fingerprint_matches_documented_algorithm() -> None:
    import hashlib

    snapshot = make_snapshot()
    payload = json.dumps(
        snapshot.content(canonical=True), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    expected = "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()
    assert snapshot.fingerprint == expected
    assert snapshot.content(canonical=True)["schema"] == FINGERPRINT_SCHEMA


def test_fingerprint_is_stable_across_processes_and_hash_seeds(tmp_path: Path) -> None:
    script = (
        "import json, sys\n"
        f"sys.path.insert(0, {SRC!r})\n"
        "import engine\n"
        "from engine.market_data import parse_snapshot\n"
        "raw = json.loads(sys.stdin.read())\n"
        "print(engine.__file__)\n"
        "print(parse_snapshot(raw, max_observation_age_days=5).fingerprint)\n"
    )
    payload = json.dumps(make_snapshot().to_dict())
    fingerprints = set()
    for seed in ("0", "1", "12345", "random"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        completed = subprocess.run(
            [sys.executable, "-I", "-c", script],
            input=payload,
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,  # an unrelated working directory: nothing may depend on it
            check=True,
            timeout=60,
        )
        child_engine, fingerprint = completed.stdout.strip().splitlines()
        # The child ran exactly the code under test, not another installed copy.
        assert str(Path(child_engine).resolve()) == ENGINE_FILE
        fingerprints.add(fingerprint)
    assert fingerprints == {make_snapshot().fingerprint}


# --------------------------------------------------------------------------- validation


def test_empty_snapshot_is_rejected() -> None:
    assert snapshot_fields(quotes=(), rates=(), curves=()) == {"snapshot"}


def test_duplicate_quotes_are_rejected() -> None:
    with pytest.raises(MarketDataValidationError, match="duplicate entry") as info:
        make_snapshot(quotes=(make_quote(), make_quote()))
    assert info.value.fields == {"quotes[FRB-2029/CLEAN_PRICE]"}


def test_conflicting_quotes_from_different_sources_are_rejected_not_resolved() -> None:
    with pytest.raises(MarketDataValidationError, match="conflicting entries"):
        make_snapshot(quotes=(make_quote(), make_quote(value=Decimal("99"), source="vendor-b")))


def test_conflicting_rates_and_duplicate_curves_are_rejected() -> None:
    fields = snapshot_fields(
        rates=(make_rate("3M"), make_rate("3M", value=Decimal("0.07"))),
        curves=(make_curve(), make_curve()),
    )
    assert fields == {"rates[REF-RATE/3M]", "curves[INR-ZERO]"}


def test_future_dated_observations_are_rejected_as_look_ahead() -> None:
    with pytest.raises(MarketDataValidationError, match="look-ahead"):
        make_snapshot(quotes=(make_quote(observation_date=VALUATION + timedelta(days=1)),))


@pytest.mark.parametrize(
    ("age", "limit", "stale"), [(5, 5, False), (6, 5, True), (1, 0, True), (0, 0, False)]
)
def test_staleness_uses_the_explicit_limit(age: int, limit: int, stale: bool) -> None:
    kwargs = {
        "rates": (make_rate(observation_date=VALUATION - timedelta(days=age)),),
        "max_observation_age_days": limit,
    }
    if stale:
        with pytest.raises(MarketDataValidationError, match="stale"):
            make_snapshot(**kwargs)
    else:
        assert make_snapshot(**kwargs).rates[0].observation_date == VALUATION - timedelta(days=age)


def test_staleness_check_can_only_be_disabled_explicitly() -> None:
    old = (make_rate(observation_date=date(2020, 1, 1)),)
    assert make_snapshot(rates=old, max_observation_age_days=None).rates == old
    with pytest.raises(TypeError):
        MarketDataSnapshot(snapshot_id="S", valuation_date=VALUATION, created_at=CREATED, rates=old)  # type: ignore[call-arg]


@pytest.mark.parametrize("limit", [-1, True, 1.5, "5"])
def test_invalid_staleness_limit_is_rejected(limit: object) -> None:
    assert snapshot_fields(max_observation_age_days=limit) == {"max_observation_age_days"}


def test_capture_after_snapshot_creation_is_rejected() -> None:
    late = make_quote(observed_at=CREATED + timedelta(seconds=1))
    assert snapshot_fields(quotes=(late,)) == {"quotes[FRB-2029/CLEAN_PRICE].observed_at"}


def test_curves_for_a_different_valuation_date_are_rejected() -> None:
    other = make_curve(valuation_date=date(2024, 6, 27))
    assert snapshot_fields(curves=(other,)) == {"curves[INR-ZERO].valuation_date"}


def test_mixed_currencies_across_instruments_are_allowed() -> None:
    snapshot = make_snapshot(
        quotes=(make_quote("INR-BOND"), make_quote("USD-BOND", currency="USD"))
    )
    assert {q.currency for q in snapshot.quotes} == {"INR", "USD"}


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"snapshot_id": ""}, "snapshot_id"),
        ({"valuation_date": datetime(2024, 6, 28)}, "valuation_date"),
        ({"created_at": datetime(2024, 6, 28, 12)}, "created_at"),
        ({"quotes": "not a tuple"}, "quotes"),
        ({"quotes": ({"instrument_id": "X"},)}, "quotes[0]"),
        ({"curves": (make_quote(),)}, "curves[0]"),
    ],
)
def test_invalid_snapshot_inputs(overrides: dict[str, object], field: str) -> None:
    assert snapshot_fields(**overrides) == {field}


# --------------------------------------------------------------------------- lookups


def test_lookups_return_exact_items() -> None:
    snapshot = make_snapshot()
    assert snapshot.quote("ZCB-2027", QuoteType.CLEAN_PRICE).instrument_id == "ZCB-2027"
    assert snapshot.rate("REF-RATE", Tenor.parse("6M")).value == Decimal("0.069")
    assert snapshot.curve("INR-ZERO").curve_id == "INR-ZERO"


@pytest.mark.parametrize(
    ("lookup", "kind"),
    [
        (lambda s: s.quote("FRB-2029", QuoteType.YIELD_TO_MATURITY), "quote"),
        (lambda s: s.quote("UNKNOWN", QuoteType.CLEAN_PRICE), "quote"),
        (lambda s: s.rate("REF-RATE", Tenor.parse("12M")), "rate"),
        (lambda s: s.rate("REF-RATE", Tenor.parse("1Y")), "rate"),
        (lambda s: s.curve("USD-ZERO"), "curve"),
    ],
)
def test_missing_data_raises_and_is_never_substituted(lookup, kind: str) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(MissingMarketDataError) as info:
        lookup(make_snapshot())
    assert info.value.kind == kind


# ------------------------------------------------------------------------- serialisation & parsing


def test_to_dict_is_json_and_round_trips_to_an_equal_snapshot() -> None:
    snapshot = make_snapshot(
        quotes=(
            make_quote(
                observed_at=datetime(
                    2024, 6, 28, 15, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))
                )
            ),
        )
    )
    data = json.loads(json.dumps(snapshot.to_dict()))
    restored = parse_snapshot(data, max_observation_age_days=5)
    assert restored == snapshot
    assert restored.fingerprint == snapshot.fingerprint
    assert (
        data["quotes"][0]["observed_at"] == "2024-06-28T15:30:00+05:30"
    )  # source offset preserved


def test_tampered_fingerprint_is_rejected() -> None:
    data = make_snapshot().to_dict()
    data["fingerprint"] = "sha256:" + "0" * 64
    with pytest.raises(MarketDataValidationError) as info:
        parse_snapshot(data, max_observation_age_days=5)
    assert info.value.fields == {"fingerprint"}


def test_tampered_content_is_detected_by_the_fingerprint() -> None:
    data = make_snapshot().to_dict()
    data["quotes"][0]["value"] = "101.30"
    with pytest.raises(MarketDataValidationError, match="does not match the content"):
        parse_snapshot(data, max_observation_age_days=5)


def test_unknown_schema_is_rejected() -> None:
    data = make_snapshot().to_dict()
    data["schema"] = "bondforge.market-data-snapshot/v0"
    with pytest.raises(MarketDataValidationError) as info:
        parse_snapshot(data, max_observation_age_days=5)
    assert "schema" in info.value.fields


def test_parser_reports_nested_problems_with_paths() -> None:
    data = make_snapshot().to_dict()
    data["quotes"][1]["value"] = 101.25
    data["curves"][0]["nodes"][0]["maturity"] = "2025-02-30"
    data["rates"] = "none"
    with pytest.raises(MarketDataValidationError) as info:
        parse_snapshot(data, max_observation_age_days=5)
    assert info.value.fields == {"quotes[1].value", "curves[0].nodes[0].maturity", "rates"}


def test_parser_requires_explicit_staleness_policy() -> None:
    with pytest.raises(TypeError):
        parse_snapshot(make_snapshot().to_dict())  # type: ignore[call-arg]


@pytest.mark.parametrize("raw", [None, [], "snapshot"])
def test_parser_rejects_non_mapping(raw: object) -> None:
    with pytest.raises(MarketDataValidationError):
        parse_snapshot(raw, max_observation_age_days=None)


def test_parser_reports_non_mapping_items_by_index() -> None:
    data = make_snapshot().to_dict()
    data["quotes"] = ["oops"]
    with pytest.raises(MarketDataValidationError) as info:
        parse_snapshot(data, max_observation_age_days=5)
    assert info.value.fields == {"quotes[0]"}


def test_parser_treats_absent_collections_as_empty_not_invented() -> None:
    data = make_snapshot().to_dict()
    del data["quotes"], data["rates"], data["fingerprint"]
    snapshot = parse_snapshot(data, max_observation_age_days=5)
    assert snapshot.quotes == ()
    assert snapshot.rates == ()
    assert len(snapshot.curves) == 1


# --------------------------------------------------------------------- negative zero (F1)


@pytest.mark.parametrize("value", ["-0", "-0.00", "0", "0.00"])
def test_every_spelling_of_zero_gives_one_fingerprint(value: str) -> None:
    def zero_snapshot(text: str) -> MarketDataSnapshot:
        return make_snapshot(rates=(make_rate(value=Decimal(text)),))

    assert zero_snapshot(value).fingerprint == zero_snapshot("0").fingerprint
    assert zero_snapshot(value) == zero_snapshot("0")


@pytest.mark.parametrize("value", ["-0", "-0.00", "0", "0.00"])
def test_snapshot_with_zero_round_trips(value: str) -> None:
    snapshot = make_snapshot(
        rates=(make_rate(value=Decimal(value)),),
        curves=(make_curve(nodes=(CurveNode(date(2025, 6, 28), Decimal(value)),)),),
    )
    restored = parse_snapshot(
        json.loads(json.dumps(snapshot.to_dict())), max_observation_age_days=5
    )
    assert restored == snapshot
    assert restored.fingerprint == snapshot.fingerprint


def test_zero_nodes_with_different_signs_are_duplicates_not_conflicts() -> None:
    nodes = (
        CurveNode(date(2025, 6, 28), Decimal("0")),
        CurveNode(date(2025, 6, 28), Decimal("-0.00")),
    )
    with pytest.raises(MarketDataValidationError, match="duplicate node"):
        make_curve(nodes=nodes)


# --------------------------------------------------------------------- consistency (F2)


def test_one_bond_quoted_in_two_currencies_is_rejected() -> None:
    quotes = (
        make_quote("FRB-2029"),
        make_quote("FRB-2029", quote_type=QuoteType.DIRTY_PRICE, currency="USD"),
    )
    with pytest.raises(MarketDataValidationError) as info:
        make_snapshot(quotes=quotes)
    assert info.value.fields == {"quotes[FRB-2029].currency"}
    assert "CLEAN_PRICE=INR, DIRTY_PRICE=USD" in str(info.value)


def test_one_bond_with_several_quote_types_in_one_currency_is_accepted() -> None:
    quotes = (
        make_quote("FRB-2029"),
        make_quote("FRB-2029", quote_type=QuoteType.DIRTY_PRICE, value=Decimal("102.1")),
        make_quote(
            "FRB-2029",
            quote_type=QuoteType.YIELD_TO_MATURITY,
            value=Decimal("7.1"),
            unit=ValueUnit.PERCENT,
            compounding=Compounding.SEMI_ANNUAL,
            day_count=DayCountConvention.ACT_365_FIXED,
        ),
    )
    assert len(make_snapshot(quotes=quotes).quotes) == 3


def test_different_bonds_may_use_different_currencies() -> None:
    quotes = (
        make_quote("INR-BOND"),
        make_quote("USD-BOND", currency="USD"),
        make_quote("EUR-BOND", currency="EUR"),
    )
    assert sorted(q.currency for q in make_snapshot(quotes=quotes).quotes) == ["EUR", "INR", "USD"]


def test_different_reference_rates_may_use_different_currencies_and_conventions() -> None:
    rates = (
        make_rate("3M"),
        make_rate(
            "3M",
            rate_id="USD-REF",
            currency="USD",
            day_count=DayCountConvention.ACT_365_FIXED,
            compounding=Compounding.ANNUAL,
        ),
    )
    assert len(make_snapshot(rates=rates).rates) == 2


@pytest.mark.parametrize(
    ("override", "field", "listing"),
    [
        ({"currency": "USD"}, "currency", "3M=INR, 6M=USD"),
        ({"compounding": Compounding.ANNUAL}, "compounding", "3M=SIMPLE, 6M=ANNUAL"),
        (
            {"day_count": DayCountConvention.ACT_365_FIXED},
            "day_count",
            "3M=ACT_360, 6M=ACT_365_FIXED",
        ),
    ],
)
def test_one_reference_rate_must_keep_one_basis_across_tenors(
    override: dict[str, object], field: str, listing: str
) -> None:
    with pytest.raises(MarketDataValidationError) as info:
        make_snapshot(rates=(make_rate("3M"), make_rate("6M", **override)))
    assert info.value.fields == {f"rates[REF-RATE].{field}"}
    assert listing in str(info.value)


def test_every_inconsistent_rate_field_is_reported_together() -> None:
    odd = make_rate(
        "6M",
        currency="USD",
        compounding=Compounding.ANNUAL,
        day_count=DayCountConvention.ACT_365_FIXED,
    )
    assert snapshot_fields(rates=(make_rate("3M"), odd)) == {
        "rates[REF-RATE].currency",
        "rates[REF-RATE].compounding",
        "rates[REF-RATE].day_count",
    }


def test_unit_and_source_may_differ_between_tenors_of_one_rate() -> None:
    rates = (
        make_rate("3M"),
        make_rate("6M", value=Decimal("6.9"), unit=ValueUnit.PERCENT, source="vendor-b"),
    )
    assert len(make_snapshot(rates=rates).rates) == 2


def test_consistency_is_checked_when_parsing_too() -> None:
    data = make_snapshot().to_dict()
    data["rates"][1]["currency"] = "USD"
    del data["fingerprint"]
    with pytest.raises(MarketDataValidationError) as info:
        parse_snapshot(data, max_observation_age_days=5)
    assert info.value.fields == {"rates[REF-RATE].currency"}


# --------------------------------------------------------------------- fingerprint type (F4)


@pytest.mark.parametrize(
    "claimed", [5, 0, 1.5, None, True, ["sha256:x"], {"sha256": "x"}, b"sha256:00"]
)
def test_non_string_fingerprint_is_a_type_error_not_a_mismatch(claimed: object) -> None:
    data = make_snapshot().to_dict()
    data["fingerprint"] = claimed
    with pytest.raises(MarketDataValidationError) as info:
        parse_snapshot(data, max_observation_age_days=5)
    assert info.value.fields == {"fingerprint"}
    assert "must be a string" in str(info.value)
    assert "does not match" not in str(info.value)


@pytest.mark.parametrize(
    "claimed", ["", "abc", "sha256:", "sha256:" + "A" * 64, "md5:" + "0" * 64, "sha256:" + "0" * 63]
)
def test_malformed_fingerprint_string_is_reported_as_malformed(claimed: str) -> None:
    data = make_snapshot().to_dict()
    data["fingerprint"] = claimed
    with pytest.raises(MarketDataValidationError, match="must have the form") as info:
        parse_snapshot(data, max_observation_age_days=5)
    assert info.value.fields == {"fingerprint"}


def test_malformed_fingerprint_is_reported_alongside_content_errors() -> None:
    data = make_snapshot().to_dict()
    data["fingerprint"] = None
    data["quotes"][0]["value"] = 1.5
    with pytest.raises(MarketDataValidationError) as info:
        parse_snapshot(data, max_observation_age_days=5)
    assert info.value.fields == {"fingerprint", "quotes[0].value"}


# --------------------------------------------------------------------- timestamps (F5)


@pytest.mark.parametrize(
    "created_at", ["2024-06-28T12:00:00Z", "2024-06-28T12:00:00+00:00", "2024-06-28T17:30:00+05:30"]
)
def test_snapshot_keeps_the_created_at_spelling(created_at: str) -> None:
    data = make_snapshot().to_dict()
    data["created_at"] = created_at
    snapshot = parse_snapshot(data, max_observation_age_days=5)
    assert snapshot.to_dict()["created_at"] == created_at
    assert snapshot.created_at == CREATED
    assert snapshot.fingerprint == make_snapshot().fingerprint


def test_capture_time_check_still_compares_instants_across_spellings() -> None:
    data = make_snapshot().to_dict()
    data["created_at"] = "2024-06-28T12:00:00+00:00"
    data["quotes"][0]["observed_at"] = "2024-06-28T17:30:01+05:30"  # 12:00:01Z, one second late
    del data["fingerprint"]
    with pytest.raises(MarketDataValidationError) as info:
        parse_snapshot(data, max_observation_age_days=5)
    assert info.value.fields == {"quotes[FRB-2029/CLEAN_PRICE].observed_at"}


# --------------------------------------------------------------------- decimal text (F6)


def test_canonical_json_uses_plain_decimal_notation() -> None:
    snapshot = make_snapshot(quotes=(make_quote(value=Decimal("100.00")),), rates=(), curves=())
    quote = snapshot.content(canonical=True)["quotes"][0]
    assert quote["value"] == "100"
    assert (
        make_snapshot(quotes=(make_quote(value=Decimal("1E+2")),), rates=(), curves=()).fingerprint
        == snapshot.fingerprint
    )


# --------------------------------------------------------------------- scope (F8)


def test_edited_metadata_still_parses_because_only_content_is_fingerprinted() -> None:
    data = make_snapshot().to_dict()
    data["snapshot_id"] = "RENAMED"
    data["created_at"] = "2024-06-28T13:00:00Z"
    snapshot = parse_snapshot(data, max_observation_age_days=None)
    assert snapshot.snapshot_id == "RENAMED"
    assert snapshot.fingerprint == data["fingerprint"]


# --------------------------------------------------------------------- look-ahead (F3, deferred)


def test_capture_after_valuation_date_but_before_creation_is_currently_accepted() -> None:
    """Pins the deferred F3 behaviour: there is no valuation cutoff instant yet."""
    late = make_quote(observed_at=datetime(2024, 6, 29, 9, tzinfo=UTC))
    snapshot = make_snapshot(created_at=datetime(2024, 6, 30, tzinfo=UTC), quotes=(late,))
    assert snapshot.quotes[0].observed_at == datetime(2024, 6, 29, 9, tzinfo=UTC)


# --------------------------------------------------------------------- schema version (v2)


def test_schema_version_is_v2_and_is_part_of_the_hashed_content() -> None:
    assert FINGERPRINT_SCHEMA == "bondforge.market-data-snapshot/v2"
    content = make_snapshot().content(canonical=True)
    assert content["schema"] == FINGERPRINT_SCHEMA
    assert make_snapshot().to_dict()["schema"] == FINGERPRINT_SCHEMA


def test_changing_the_schema_version_changes_the_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = make_snapshot().fingerprint
    monkeypatch.setattr(snapshots_module, "FINGERPRINT_SCHEMA", "bondforge.market-data-snapshot/v1")
    assert make_snapshot().fingerprint != current


@pytest.mark.parametrize("schema", ["bondforge.market-data-snapshot/v1", "", 2, None])
def test_snapshots_declaring_another_schema_are_rejected_not_reinterpreted(schema: object) -> None:
    data = make_snapshot().to_dict()
    data["schema"] = schema
    with pytest.raises(MarketDataValidationError) as info:
        parse_snapshot(data, max_observation_age_days=5)
    assert "schema" in info.value.fields
    assert "unsupported schema" in str(info.value)


def test_snapshot_without_a_schema_key_is_parsed_under_the_current_schema() -> None:
    data = make_snapshot().to_dict()
    del data["schema"]
    assert parse_snapshot(data, max_observation_age_days=5).fingerprint == data["fingerprint"]
