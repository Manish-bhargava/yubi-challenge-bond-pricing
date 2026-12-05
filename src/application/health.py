"""Structured environment and precision self-check, shared by the CLI and the API.

The checks are unchanged since Phase 1: exact Decimal addition, float input
rejected, and division by zero trapped by the financial context.
"""

from __future__ import annotations

import platform
from collections.abc import Callable
from decimal import Decimal
from typing import Final

from engine.common.exceptions import NumericPolicyError
from engine.common.precision import financial_context, policy_summary, to_decimal

PHASE: Final = 10
PRICING_PIPELINE: Final = "available: the validate and evaluate commands and the HTTP API"


def _check_exact_decimal_sum() -> bool:
    with financial_context():
        return to_decimal("0.1") + to_decimal("0.2") == Decimal("0.3")


def _check_float_rejected() -> bool:
    try:
        to_decimal(0.1)
    except NumericPolicyError:
        return True
    return False


def _check_division_by_zero_trapped() -> bool:
    try:
        with financial_context():
            _ = Decimal(1) / Decimal(0)
    except NumericPolicyError:
        return True
    return False


SELF_CHECKS: dict[str, Callable[[], bool]] = {
    "decimal_sum_exact": _check_exact_decimal_sum,
    "float_input_rejected": _check_float_rejected,
    "division_by_zero_trapped": _check_division_by_zero_trapped,
}


def build_health_report() -> dict[str, object]:
    checks = {name: check() for name, check in SELF_CHECKS.items()}
    return {
        "service": "bondforge",
        "phase": PHASE,
        "status": "ok" if all(checks.values()) else "failed",
        "python_version": platform.python_version(),
        "decimal_policy": policy_summary(),
        "self_checks": checks,
        "pricing_pipeline": PRICING_PIPELINE,
    }
