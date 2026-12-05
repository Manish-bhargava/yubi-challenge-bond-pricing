"""The shared validate/evaluate use case behind the CLI and the API."""

from __future__ import annotations

from pathlib import Path

import pytest

from application.workflow import Outcome, normalise_bonds, run

SAMPLE = Path(__file__).resolve().parents[2] / "data" / "sample" / "evaluation.json"


def test_only_validate_and_evaluate_are_commands() -> None:
    with pytest.raises(ValueError, match="unknown command 'price'"):
        run("price", b"{}")


def test_bond_selection_is_sorted_unique_and_empty_means_all() -> None:
    assert normalise_bonds(None) is None
    assert normalise_bonds([]) is None
    assert normalise_bonds(["B", "A", "B"]) == ["A", "B"]


def test_outcomes() -> None:
    data = SAMPLE.read_bytes()
    assert run("evaluate", data).outcome is Outcome.OK
    assert run("validate", data).outcome is Outcome.OK
    assert run("evaluate", b"{").outcome is Outcome.INVALID_INPUT
    unknown = run("evaluate", data, bonds=["NOPE"])
    assert (unknown.outcome, unknown.document, unknown.unknown_bonds) == (
        Outcome.UNKNOWN_BONDS,
        None,
        "NOPE",
    )
