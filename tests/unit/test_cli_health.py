"""Smoke tests for the Phase 1 CLI health check."""

from __future__ import annotations

import json

import pytest

from cli.main import build_health_report, main


def test_health_report_passes_all_self_checks() -> None:
    report = build_health_report()
    assert report["status"] == "ok"
    assert all(report["self_checks"].values())  # type: ignore[attr-defined]
    assert report["python_version"].startswith("3.12.")  # type: ignore[attr-defined]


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
