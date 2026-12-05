"""Smoke tests for the CLI health check (its checks are unchanged since Phase 1)."""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest

from cli.main import build_health_report, main


def test_health_report_passes_all_self_checks() -> None:
    report = build_health_report()
    assert report["status"] == "ok"
    assert all(report["self_checks"].values())  # type: ignore[attr-defined]
    assert report["python_version"].startswith("3.12.")  # type: ignore[attr-defined]
    assert report["phase"] == 10
    assert report["pricing_pipeline"] == (
        "available: the validate and evaluate commands and the HTTP API"
    )
    assert set(report["self_checks"]) == {  # type: ignore[call-overload]
        "decimal_sum_exact",
        "float_input_rejected",
        "division_by_zero_trapped",
    }


def test_health_command_prints_valid_json_and_exits_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["health"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["service"] == "bondforge"
    assert payload["decimal_policy"]["precision_significant_digits"] == 34


def test_health_output_is_deterministic(capsys: pytest.CaptureFixture[str]) -> None:
    main(["health"])
    first = capsys.readouterr().out
    main(["health"])
    assert capsys.readouterr().out == first


def test_missing_command_exits_with_usage_error() -> None:
    with pytest.raises(SystemExit) as info:
        main([])
    assert info.value.code == 2


def test_a_failing_self_check_makes_health_fail_with_exit_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import contextlib
    import decimal

    import application.health as health

    @contextlib.contextmanager
    def untrapped() -> Iterator[decimal.Context]:
        with decimal.localcontext(decimal.Context(traps=[])) as context:
            yield context

    monkeypatch.setattr(health, "to_decimal", lambda value: value)  # floats would get through
    monkeypatch.setattr(health, "financial_context", untrapped)  # division by zero not trapped
    report = build_health_report()
    assert report["status"] == "failed"
    assert report["self_checks"] == {
        "decimal_sum_exact": False,
        "float_input_rejected": False,
        "division_by_zero_trapped": False,
    }
    assert main(["health"]) == 1
    capsys.readouterr()
