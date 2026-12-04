"""BondForge command-line interface.

Phase 1 provides only ``health``: a structured self-check proving that the
runtime, the import path and the Decimal precision policy work inside the
container. The pricing pipeline command is added in a later phase.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
from collections.abc import Callable, Sequence
from decimal import Decimal

from engine.common.exceptions import NumericPolicyError
from engine.common.precision import financial_context, policy_summary, to_decimal

PHASE = 1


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
        "pricing_pipeline": "not implemented yet (later phase)",
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bondforge", description="BondForge bond pricing engine")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("health", help="print a structured environment and precision self-check")
    args = parser.parse_args(argv)

    if args.command == "health":
        report = build_health_report()
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] == "ok" else 1
    parser.error(f"unknown command {args.command!r}")  # pragma: no cover  (argparse exits)
    return 2  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
