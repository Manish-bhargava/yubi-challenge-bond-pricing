"""BondForge command-line interface.

Commands
--------
``health``                 structured environment and precision self-check.
``validate INPUT``         check an evaluation input document without pricing.
``evaluate INPUT``         price every item and run the optional demand analysis.

stdout carries only the JSON result document (or nothing, with ``--output``).
Every message for people goes to stderr. The JSON formats and the input schema
are documented in ``application.result_json`` and ``application.evaluation_schema``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from application.evaluation_schema import EvaluationInput
from application.health import PHASE, SELF_CHECKS, build_health_report
from application.result_json import Json, dumps
from application.workflow import Outcome, run, unreadable_input

__all__ = ["PHASE", "SELF_CHECKS", "build_health_report", "main"]

EXIT_OK: Final = 0
EXIT_ITEM_FAILURES: Final = 1
EXIT_USAGE: Final = 2
EXIT_INVALID_INPUT: Final = 3
EXIT_INTERNAL_ERROR: Final = 4

EXIT_CODES_HELP: Final = """\
exit codes:
  0  success: every item priced (validate: valid) and every requested demand analysis succeeded
  1  completed with item or demand failures; the full JSON result is still written
  2  command-line usage error (including --bond naming an unknown bond, or an
     --output file that cannot be written)
  3  the input file cannot be used (unreadable, not strict JSON, or invalid as a
     whole); a JSON document with status "invalid_input" is still written
  4  internal error (a bug, not an input problem): traceback on stderr, no JSON
"""


# --------------------------------------------------------------------------- commands


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "health":
        report = build_health_report()
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] == "ok" else 1
    try:
        return _run(args)
    except Exception:  # the process boundary: any non-engine error is a bug
        traceback.print_exc(file=sys.stderr)
        print(
            "bondforge: internal error (not an input problem); no result written", file=sys.stderr
        )
        return EXIT_INTERNAL_ERROR


_EXIT_CODES: Final = {
    Outcome.OK: EXIT_OK,
    Outcome.ITEM_FAILURES: EXIT_ITEM_FAILURES,
    Outcome.INVALID_INPUT: EXIT_INVALID_INPUT,
    Outcome.UNKNOWN_BONDS: EXIT_USAGE,
}


def _run(args: argparse.Namespace) -> int:
    command: str = args.command
    try:
        data = Path(args.input).read_bytes()
    except OSError as error:
        _say(f"bondforge: cannot read {args.input}: {error.strerror or error}")
        reason = error.strerror or type(error).__name__
        return _emit(args, unreadable_input(command, reason), EXIT_INVALID_INPUT)
    result = run(
        command,
        data,
        bonds=getattr(args, "bond", None),
        include_cash_flows=not getattr(args, "no_cash_flows", False),
    )
    code = _EXIT_CODES[result.outcome]
    if result.outcome is Outcome.UNKNOWN_BONDS:
        _say(f"bondforge: --bond names bonds not in the input: {result.unknown_bonds}")
        return code
    assert result.document is not None
    if result.outcome is Outcome.INVALID_INPUT:
        _say(f"bondforge: {args.input} is not a usable evaluation input:")
        for issue in result.issues:
            _say(f"  {issue.field}: {issue.message}")
    elif not args.quiet:
        assert result.parsed is not None
        _summarise(result.document, result.parsed)
    return _emit(args, result.document, code)


def _emit(args: argparse.Namespace, result: Json, code: int) -> int:
    text = dumps(result)
    if args.output is None:
        sys.stdout.write(text)
        return code
    try:
        _write_atomically(Path(args.output), text)
    except OSError as error:
        _say(f"bondforge: cannot write {args.output}: {error.strerror or error}")
        return EXIT_USAGE
    return code


def _write_atomically(path: Path, text: str) -> None:
    """Write to a temporary file next to ``path``, then rename it into place."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _summarise(result: Json, document: EvaluationInput) -> None:
    summary = result["summary"]
    if result["command"] == "validate":
        _say(
            f"validated {summary['items']} items: {summary['valid']} valid, "
            f"{summary['invalid']} invalid; demand inputs: {summary['demand_valid']} valid, "
            f"{summary['demand_invalid']} invalid"
        )
    else:
        _say(
            f"evaluated {summary['items']} items against snapshot "
            f"{document.snapshot.snapshot_id}: {summary['priced']} priced, "
            f"{summary['failed']} failed; demand: {summary['demand_succeeded']} ok, "
            f"{summary['demand_failed']} failed, "
            f"{summary['demand_not_run_pricing_failed']} not run (pricing failed)"
        )
    for item in result["items"]:
        label = f"items[{item['index']}] {item['bond_id']}"
        for failure in (item["failure"], item["demand"].get("failure")):
            if failure is not None:
                _say(f"  {label}: {failure['stage']}: {failure['message']}")


def _say(message: str) -> None:
    print(message, file=sys.stderr)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bondforge",
        description="BondForge bond pricing engine",
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("health", help="print a structured environment and precision self-check")
    for name, summary in (
        ("validate", "check an evaluation input document without pricing"),
        ("evaluate", "price every item and run the optional demand analysis"),
    ):
        command = commands.add_parser(
            name,
            help=summary,
            description=summary,
            epilog=EXIT_CODES_HELP,
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        command.add_argument("input", help="evaluation input file (bondforge-evaluation/1 JSON)")
        command.add_argument(
            "--output", help="write the JSON result to this file instead of stdout"
        )
        command.add_argument(
            "--bond",
            action="append",
            metavar="ID",
            help="only this bond (repeatable); input order and indices are kept",
        )
        command.add_argument(
            "--quiet",
            action="store_true",
            help="no summary or item-failure lines on stderr (input errors are still shown)",
        )
        if name == "evaluate":
            command.add_argument(
                "--no-cash-flows",
                action="store_true",
                help="leave out the valued cash flows of each price",
            )
    return parser


if __name__ == "__main__":  # pragma: no cover - run as a script
    sys.exit(main())
