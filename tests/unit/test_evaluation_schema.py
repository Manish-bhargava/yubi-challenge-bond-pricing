"""The evaluation input document: strict JSON, whole-document errors and per-item stages."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from application.errors import EvaluationInputError, json_type
from application.evaluation_schema import (
    INPUT_SCHEMA_VERSION,
    EvaluationInput,
    StageFailure,
    parse_document,
    read_document,
    select_bonds,
)
from engine.schedules import StubConvention

SAMPLE = json.loads(
    (Path(__file__).resolve().parents[2] / "data" / "sample" / "evaluation.json").read_text()
)


def sample() -> dict[str, Any]:
    return copy.deepcopy(SAMPLE)


def whole_document_fields(raw: object) -> set[str]:
    with pytest.raises(EvaluationInputError) as excinfo:
        parse_document(raw)
    return set(excinfo.value.fields)


# --------------------------------------------------------------------------- strict JSON


def test_valid_bytes_decode_to_the_same_object() -> None:
    assert read_document(json.dumps(SAMPLE).encode()) == SAMPLE


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b'{"a": 1.5}', 'write decimal values as strings, e.g. "1.5"'),
        (b'{"a": 1e5}', "1e5"),
        (b'{"a": 1.0}', "1.0"),
        (b'{"a": NaN}', "NaN"),
        (b'{"a": -Infinity}', "-Infinity"),
        (b'{"a": 1, "a": 2}', "has the key 'a' twice"),
        (b'{"a": 1', "is not valid JSON"),
        (b"", "is not valid JSON"),
        (b"\xef\xbb\xbf{}", "byte-order mark"),
        (b'{"a": "\xff"}', "not valid UTF-8"),
        (b"[" * 100_000 + b"]" * 100_000, "is not usable JSON"),
        (b'{"a": ' + b"9" * 5000 + b"}", "is not usable JSON"),
    ],
)
def test_unsafe_or_malformed_json_is_rejected(data: bytes, message: str) -> None:
    with pytest.raises(EvaluationInputError) as excinfo:
        read_document(data)
    assert excinfo.value.fields == {"input"}
    assert message in str(excinfo.value)


def test_integers_stay_integers() -> None:
    assert read_document(b'{"n": 5, "m": -0}') == {"n": 5, "m": 0}


# --------------------------------------------------------------------------- whole document


def test_sample_parses_into_items_in_input_order() -> None:
    document = parse_document(sample())
    assert isinstance(document, EvaluationInput)
    assert [item.index for item in document.items] == list(range(8))
    assert document.items[0].bond_id == "SYN-ZC-2026"
    assert all(item.failure is None for item in document.items)
    assert set(document.calendars) == {"WEEKENDS_ONLY", "SYNTH_HOLIDAYS"}
    assert document.snapshot.snapshot_id == "SYNTH-2024-01-15"


def test_schedule_options_reach_the_batch_item() -> None:
    items = {item.bond_id: item.batch_item for item in parse_document(sample()).items}
    assert items["SYN-FX-2031-STUB"].stub is StubConvention.SHORT_INITIAL  # type: ignore[union-attr]
    assert items["SYN-FX-2028-Q-EOM"].end_of_month is True  # type: ignore[union-attr]
    assert items["SYN-ZC-2026"].stub is None  # type: ignore[union-attr]
    assert items["SYN-ZC-2026"].end_of_month is None  # type: ignore[union-attr]


@pytest.mark.parametrize("raw", [[], "doc", None, 3])
def test_document_must_be_an_object(raw: object) -> None:
    assert whole_document_fields(raw) == {"input"}


@pytest.mark.parametrize("version", [None, "bondforge-evaluation/2", 1])
def test_wrong_schema_version_is_the_only_error_reported(version: object) -> None:
    raw = {"schema_version": version, "unexpected": True}
    assert whole_document_fields(raw) == {"schema_version"}


def test_missing_and_unknown_top_level_keys() -> None:
    raw = {"schema_version": INPUT_SCHEMA_VERSION, "extra": 1, "description": 5}
    assert whole_document_fields(raw) == {
        "extra",
        "description",
        "market_data",
        "calendars",
        "items",
    }


@pytest.mark.parametrize(
    ("change", "field"),
    [
        (lambda d: d.__setitem__("market_data", []), "market_data"),
        (
            lambda d: d["market_data"].pop("max_observation_age_days"),
            "market_data.max_observation_age_days",
        ),
        (
            lambda d: d["market_data"].__setitem__("max_observation_age_days", "5"),
            "market_data.max_observation_age_days",
        ),
        (lambda d: d["market_data"].__setitem__("snapshot", []), "market_data.snapshot"),
        (
            lambda d: d["market_data"]["snapshot"]["curves"][0]["nodes"][0].__setitem__(
                "value", "-1"
            ),
            "market_data.snapshot.curves[0].nodes[0].value",
        ),
        (
            lambda d: d["market_data"]["snapshot"].__setitem__("fingerprint", "sha256:" + "0" * 64),
            "market_data.snapshot.fingerprint",
        ),
        (lambda d: d.__setitem__("calendars", {}), "calendars"),
        (
            lambda d: d["calendars"][1].__setitem__("calendar_id", "WEEKENDS_ONLY"),
            "calendars[1].calendar_id",
        ),
        (lambda d: d["calendars"][0].__setitem__("holidays", ["bad"]), "calendars[0].holidays[0]"),
        (lambda d: d.__setitem__("items", []), "items"),
        (lambda d: d.__setitem__("items", {}), "items"),
        (lambda d: d["items"].append("item"), "items[8]"),
        (lambda d: d["items"][0].pop("pricing"), "items[0].pricing"),
        (lambda d: d["items"][0].__setitem__("notes", "x"), "items[0].notes"),
        (
            lambda d: d["items"][3]["term_sheet"].__setitem__("bond_id", "SYN-ZC-2026"),
            "items[3].term_sheet.bond_id",
        ),
    ],
)
def test_whole_document_errors(change: Any, field: str) -> None:
    raw = sample()
    change(raw)
    assert field in whole_document_fields(raw)


def test_whole_document_errors_are_reported_together() -> None:
    raw = sample()
    raw["calendars"] = "none"
    raw["items"] = []
    raw["market_data"]["max_observation_age_days"] = -1
    assert whole_document_fields(raw) == {
        "calendars",
        "items",
        "market_data.max_observation_age_days",
    }


# --------------------------------------------------------------------------- item stages


def item_after(change: Any, index: int = 0) -> Any:
    raw = sample()
    change(raw["items"][index])
    return parse_document(raw).items[index]


def test_bad_term_sheet_fails_only_that_item() -> None:
    raw = sample()
    raw["items"][1]["term_sheet"]["coupon_rate"] = "abc"
    document = parse_document(raw)
    failure = document.items[1].failure
    assert failure is not None
    assert failure.stage == "term_sheet"
    assert failure.failure.error_type == "TermSheetValidationError"
    assert {issue.field for issue in failure.failure.issues} == {"coupon_rate"}
    assert document.items[1].batch_item is None
    assert document.items[1].demand is None  # the instrument is unknown, so not checked
    assert all(item.failure is None for i, item in enumerate(document.items) if i != 1)


def test_unsupported_instrument_is_a_term_sheet_failure() -> None:
    item = item_after(lambda i: i["term_sheet"].__setitem__("call_schedule", []))
    assert item.failure.stage == "term_sheet"
    assert item.failure.failure.error_type == "UnsupportedInstrumentError"


@pytest.mark.parametrize(
    ("change", "fields"),
    [
        (lambda i: i.__setitem__("pricing", "INR-DF-SYNTH"), {"pricing"}),
        (lambda i: i["pricing"].pop("settlement_date"), {"settlement_date"}),
        (lambda i: i["pricing"].__setitem__("settlement_date", "2024-01-32"), {"settlement_date"}),
        (lambda i: i["pricing"].__setitem__("curve_id", 7), {"curve_id"}),
        (lambda i: i["pricing"].__setitem__("stub", "SHORT"), {"stub"}),
        (lambda i: i["pricing"].__setitem__("end_of_month", "yes"), {"end_of_month"}),
        (lambda i: i["pricing"].__setitem__("settle", "x"), {"settle"}),
    ],
)
def test_bad_pricing_block_is_a_pricing_input_failure(change: Any, fields: set[str]) -> None:
    item = item_after(change)
    assert item.batch_item is None
    assert item.failure.stage == "pricing_input"
    assert item.failure.failure.error_type == "PricingError"
    assert {issue.field for issue in item.failure.failure.issues} == fields
    assert item.demand is not None  # demand inputs are still checked: the bond is known


@pytest.mark.parametrize(
    ("change", "fields"),
    [
        (lambda d: d.__setitem__("demand", []), {"demand"}),
        (lambda d: d["demand"].pop("price_basis"), {"price_basis"}),
        (lambda d: d["demand"].__setitem__("quantity_unit", "BONDS"), {"quantity_unit"}),
        (lambda d: d["demand"].__setitem__("extra", 1), {"extra"}),
        (
            lambda d: d["demand"].__setitem__("observations", [d["demand"]["observations"][0]]),
            {"observations"},
        ),
        (
            lambda d: d["demand"]["observations"][1].__setitem__("provenance", "SCENARIO"),
            {"observations[1].provenance"},
        ),
        (
            lambda d: d["demand"]["observations"][0].__setitem__("price", "0"),
            {"observations[0].price"},
        ),
        (lambda d: d["demand"]["model"].__setitem__("slope", 1.5), {"model.slope"}),
        (lambda d: d["demand"]["model"].__setitem__("type", "QUAD"), {"model.type"}),
        (lambda d: d["demand"].__setitem__("scenarios", ["0.01"]), {"scenarios"}),
        (
            lambda d: d["demand"]["scenarios"].__setitem__("price_changes", ["x"]),
            {"scenarios.price_changes[0]"},
        ),
        (lambda d: d["demand"]["scenarios"].pop("price_changes"), {"scenarios.price_changes"}),
        (
            lambda d: (d["demand"].pop("observations"), d["demand"].pop("model")),
            {"demand", "scenarios"},
        ),
    ],
)
def test_bad_demand_block_fails_only_the_demand(change: Any, fields: set[str]) -> None:
    item = item_after(change)
    assert item.failure is None
    assert item.batch_item is not None  # the bond is still priced
    assert isinstance(item.demand, StageFailure)
    assert item.demand.stage == "demand_input"
    assert {issue.field for issue in item.demand.failure.issues} == fields


def test_no_demand_block_means_not_requested() -> None:
    item = parse_document(sample()).items[3]
    assert item.demand_requested is False
    assert item.demand is None


def test_demand_basis_and_unit_apply_to_every_record() -> None:
    request = parse_document(sample()).items[0].demand
    assert all(o.instrument_id == "SYN-ZC-2026" for o in request.observations)  # type: ignore[union-attr]
    assert request.model.instrument_id == "SYN-ZC-2026"  # type: ignore[union-attr]


# --------------------------------------------------------------------------- selection


def test_select_bonds_keeps_input_order_and_indices() -> None:
    document = parse_document(sample())
    selected = select_bonds(document, ["SYN-FX-2053-M", "SYN-ZC-2026"])
    assert [(i.index, i.bond_id) for i in selected.items] == [
        (0, "SYN-ZC-2026"),
        (5, "SYN-FX-2053-M"),
    ]


def test_select_bonds_rejects_unknown_ids() -> None:
    with pytest.raises(KeyError, match="NOPE, ZZZ"):
        select_bonds(parse_document(sample()), ["ZZZ", "SYN-ZC-2026", "NOPE"])


@pytest.mark.parametrize(
    ("value", "name"),
    [
        (None, "null"),
        (True, "boolean"),
        ("s", "string"),
        (1, "number"),
        ([], "array"),
        ({}, "object"),
        (1.5, "float"),
    ],
)
def test_json_type_names(value: object, name: str) -> None:
    assert json_type(value) == name


@pytest.mark.parametrize("term_sheet", ["BOND", {"bond_id": 5}])
def test_term_sheet_without_a_string_id_fails_that_item_with_no_id(term_sheet: object) -> None:
    raw = sample()
    raw["items"][2]["term_sheet"] = term_sheet
    item = parse_document(raw).items[2]
    assert item.bond_id is None
    assert item.failure is not None
    assert item.failure.stage == "term_sheet"
