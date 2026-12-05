"""Out-of-sample data: generated inputs through the CLI equal the batch engine exactly.

``scripts/generate_sample_data.py`` writes the Phase 8 benchmark workload (bonds
the sample does not contain) as an evaluation input. The CLI result for every
item must be exactly what :func:`~engine.batch.price_batch` gives for the same
workload, and every deliberate failure must carry the engine's own error.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import workloads

from cli.main import main
from engine.batch import price_batch
from engine.bonds import parse_bond
from engine.market_data.models import canonical_decimal

ROOT = Path(__file__).resolve().parents[2]


def load_generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "generate_sample_data", ROOT / "scripts" / "generate_sample_data.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    saved = list(sys.path)
    try:
        spec.loader.exec_module(module)
    finally:
        # The script puts the repository's src/ first on sys.path for standalone use.
        # Undo that, so later imports in this session still load the code under test.
        sys.path[:] = saved
    return module


GENERATOR = load_generator()


def evaluate_file(path: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any]]:
    code = main(["evaluate", str(path), "--quiet"])
    return code, json.loads(capsys.readouterr().out)


def test_generated_term_sheets_parse_back_to_the_same_bonds() -> None:
    for index in range(0, 600, 7):
        bond = workloads.item(index).bond
        assert parse_bond(GENERATOR.term_sheet_dict(bond)) == bond


def test_generator_is_deterministic(tmp_path: Path) -> None:
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    GENERATOR.main(["--items", "25", "--demand-every", "4", "-o", str(first)])
    GENERATOR.main(["--items", "25", "--demand-every", "4", "-o", str(second)])
    assert first.read_bytes() == second.read_bytes()
    assert "SYNTHETIC" in json.loads(first.read_text())["description"]
    with pytest.raises(ValueError, match="at least 1"):
        GENERATOR.build(0)


def test_1000_generated_items_equal_the_batch_engine(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    size, invalid_every = 1000, 50
    path = tmp_path / "generated.json"
    GENERATOR.main(
        [
            "--items",
            str(size),
            "--invalid-every",
            str(invalid_every),
            "--demand-every",
            "10",
            "-o",
            str(path),
        ]
    )
    code, result = evaluate_file(path, capsys)
    expected = price_batch(
        workloads.items(size, invalid_every=invalid_every),
        workloads.snapshot(),
        workloads.CALENDARS,
    )
    assert code == 1  # the deliberate failures
    assert result["summary"]["priced"] == expected.succeeded == 980
    assert result["summary"]["failed"] == expected.failed == 20
    assert result["snapshot"]["fingerprint"] == workloads.snapshot().fingerprint
    for written, outcome in zip(result["items"], expected.items, strict=True):
        assert written["index"] == outcome.index
        assert written["bond_id"] == outcome.bond_id
        if outcome.price is None:
            assert outcome.failure is not None
            assert written["failure"]["stage"] == "pricing"
            assert written["failure"]["error_type"] == outcome.failure.error_type
            assert written["failure"]["message"] == outcome.failure.message
            continue
        price = written["price"]
        assert price["amounts"]["dirty_price"] == canonical_decimal(outcome.price.dirty_price)
        assert price["per_100_face"]["clean_price"] == canonical_decimal(
            outcome.price.clean_price_per_100
        )
        assert [f["present_value"] for f in price["cash_flows"]] == [
            canonical_decimal(v.present_value) for v in outcome.price.cash_flows
        ]
    demand = [i["demand"] for i in result["items"] if i["index"] % 10 == 0]
    assert {d["status"] for d in demand} <= {"ok", "not_run"}
    assert all(d["scenarios"]["provenance"] == "SCENARIO" for d in demand if d["status"] == "ok")


def test_failure_sample_reports_each_designed_stage(capsys: pytest.CaptureFixture[str]) -> None:
    code, result = evaluate_file(ROOT / "data" / "sample" / "with_failures.json", capsys)
    stages = {
        i["bond_id"]: (
            i["status"],
            i["failure"] and i["failure"]["stage"],
            i["demand"]["status"],
            i["demand"].get("reason") or (i["demand"].get("failure") or {}).get("stage"),
        )
        for i in result["items"]
    }
    assert code == 1
    assert stages == {
        "SYN-ZC-2026": ("priced", None, "ok", None),
        "FAIL-TERM-SHEET": ("failed", "term_sheet", "not_run", "pricing_failed"),
        "FAIL-PRICING-INPUT": ("failed", "pricing_input", "not_run", "pricing_failed"),
        "FAIL-MISSING-CURVE": ("failed", "pricing", "not_run", "pricing_failed"),
        "FAIL-SETTLEMENT": ("failed", "pricing", "not_run", "pricing_failed"),
        "FAIL-EOM-UNDECIDED": ("failed", "pricing", "not_run", "not_requested"),
        "PRICED-DEMAND-INPUT-INVALID": ("priced", None, "failed", "demand_input"),
        "PRICED-DEMAND-QUANTITY-NEGATIVE": ("priced", None, "failed", "demand"),
    }
    # A demand failure leaves the price exactly as it is without demand inputs.
    by_id = {i["bond_id"]: i for i in result["items"]}
    assert (
        by_id["PRICED-DEMAND-QUANTITY-NEGATIVE"]["price"]["per_100_face"]
        == by_id["SYN-ZC-2026"]["price"]["per_100_face"]
    )
