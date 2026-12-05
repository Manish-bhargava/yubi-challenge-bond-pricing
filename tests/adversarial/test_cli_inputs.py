"""Hostile and malformed inputs: the CLI always answers with a JSON document and a
documented exit code (1 or 3), and never crashes (exit 4) or writes a float."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from cli.main import main

SAMPLE: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[2] / "data" / "sample" / "evaluation.json").read_text()
)


def run_bytes(data: bytes, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, Any]:
    path = tmp_path / "input.json"
    path.write_bytes(data)
    code = main(["evaluate", str(path), "--quiet"])
    out = capsys.readouterr().out
    return code, json.loads(out, parse_float=_no_float)


def _no_float(text: str) -> object:
    raise AssertionError(f"the output contains the JSON float {text}")


def mutated(change: Any) -> bytes:
    document = copy.deepcopy(SAMPLE)
    change(document)
    return json.dumps(document).encode()


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"   ",
        b"\xef\xbb\xbf" + json.dumps(SAMPLE).encode(),  # byte-order mark
        '{"schema_version": "bondforge-evaluation/1", "d": "é"}'.encode("latin-1"),
        b"null",
        b"[]",
        b'"bondforge-evaluation/1"',
        b"{" * 50_000,
        b"[" * 100_000 + b"]" * 100_000,
        b'{"schema_version": "bondforge-evaluation/1", "n": 1' + b"0" * 5000 + b"}",
        b'{"schema_version": "bondforge-evaluation/1", "n": Infinity}',
        b'{"schema_version": "bondforge-evaluation/1", "n": 1e400}',
        b'{"schema_version": "bondforge-evaluation/1", "schema_version": "x"}',
        json.dumps(SAMPLE).encode()[:-10],  # truncated
        mutated(lambda d: d["items"][0]["term_sheet"].__setitem__("principal", 1000.0)),
        mutated(
            lambda d: d["market_data"]["snapshot"]["curves"][0]["nodes"].append(
                {"maturity": "2025-01-15", "value": "0.9"}
            )
        ),  # conflicting node
        mutated(lambda d: d.__setitem__("items", [d["items"][0]] * 3)),  # duplicate bond ids
        mutated(lambda d: d["calendars"].clear() or d.__setitem__("calendars", None)),
    ],
)
def test_unusable_documents_exit_3_with_an_error_document(
    data: bytes, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, result = run_bytes(data, tmp_path, capsys)
    assert code == 3
    assert result["status"] == "invalid_input"
    assert result["errors"]


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["items"][0]["term_sheet"].__setitem__("principal", "1E+999999"),
        lambda d: d["items"][0]["term_sheet"].__setitem__("principal", "1" * 40),
        lambda d: d["items"][0]["term_sheet"].__setitem__("principal", "0"),
        lambda d: d["items"][0]["term_sheet"].__setitem__("maturity_date", "2023-01-01"),
        lambda d: d["items"][0]["term_sheet"].__setitem__("maturity_date", "9999-12-31"),
        lambda d: d["items"][0]["term_sheet"].__setitem__("calendar", "NOT_SUPPLIED"),
        lambda d: d["items"][0]["term_sheet"].__setitem__("day_count", "ACT/365"),
        lambda d: d["items"][0]["term_sheet"].__setitem__("bond_id", "x" * 500),
        lambda d: d["items"][0]["pricing"].__setitem__("settlement_date", "2026-01-15"),
        lambda d: d["items"][0]["pricing"].__setitem__("settlement_date", "0001-01-01"),
        lambda d: d["items"][0]["pricing"].__setitem__("curve_id", ""),
        lambda d: d["items"][5]["term_sheet"].__setitem__(
            "maturity_date", "2060-06-05"
        ),  # past curve
        lambda d: d["items"][0]["demand"]["model"].__setitem__("slope", "1E+999999"),
        lambda d: d["items"][0]["demand"]["scenarios"].__setitem__("price_changes", ["-1"]),
        lambda d: d["items"][0]["demand"]["scenarios"].__setitem__("price_changes", ["0.1", "0.1"]),
        lambda d: d["items"][1]["demand"]["model"].__setitem__(
            "elasticity_parameter", "1000000"
        ),  # overflow
        lambda d: d["items"][0]["demand"]["observations"][0].__setitem__("observation_date", None),
    ],
)
def test_bad_items_fail_individually_with_exit_1(
    change: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, result = run_bytes(mutated(change), tmp_path, capsys)
    assert code == 1
    assert result["status"] == "partial"
    assert len(result["items"]) == len(SAMPLE["items"])
    assert result["summary"]["priced"] + result["summary"]["failed"] == len(SAMPLE["items"])
    problems = [i for i in result["items"] if i["failure"] or i["demand"]["status"] == "failed"]
    assert len(problems) == 1


def test_extreme_but_valid_face_value_prices(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = mutated(lambda d: d["items"][0]["term_sheet"].__setitem__("principal", "1" + "0" * 30))
    code, result = run_bytes(data, tmp_path, capsys)
    assert code == 0
    assert result["items"][0]["price"]["per_100_face"]["clean_price"] == "87.4"


def test_a_curve_in_another_currency_fails_each_bond_on_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A snapshot may hold curves in several currencies; pricing never mixes them.
    data = mutated(
        lambda d: d["market_data"]["snapshot"]["curves"][1].__setitem__("currency", "USD")
    )
    code, result = run_bytes(data, tmp_path, capsys)
    on_zero_curve = {
        raw["term_sheet"]["bond_id"]
        for raw in SAMPLE["items"]
        if raw["pricing"]["curve_id"] == "INR-ZERO-SYNTH"
    }
    failed = {i["bond_id"] for i in result["items"] if i["failure"]}
    assert code == 1
    assert failed == on_zero_curve
    assert all(
        "currencies are never mixed" in i["failure"]["message"]
        for i in result["items"]
        if i["failure"]
    )
