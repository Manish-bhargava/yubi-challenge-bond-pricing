"""The validate and evaluate use cases, shared by the CLI and the HTTP API.

Both front ends hand over the raw input bytes and the options; this module
decodes them strictly, selects bonds, runs the command and builds the result
document. The front ends only map :class:`Outcome` to an exit code or an HTTP
status and write ``result_json.dumps(result.document)``, so the two produce
byte-identical documents for the same input and options.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum

from application.errors import EvaluationInputError
from application.evaluation_schema import (
    EvaluationInput,
    parse_document,
    read_document,
    select_bonds,
)
from application.pricing_service import evaluate
from application.result_json import (
    Json,
    evaluation_document,
    invalid_input_document,
    validation_document,
)
from engine.common.exceptions import ValidationIssue

COMMANDS = ("validate", "evaluate")


class Outcome(Enum):
    """How a run ended; each front end maps this to its own codes."""

    OK = "ok"  # every item priced or valid, every requested demand analysis ok
    ITEM_FAILURES = "item_failures"  # completed; some items or demand analyses failed
    INVALID_INPUT = "invalid_input"  # the document is unusable as a whole
    UNKNOWN_BONDS = "unknown_bonds"  # a requested bond id is not in the input


@dataclass(frozen=True, slots=True)
class WorkflowResult:
    outcome: Outcome
    document: Json | None  # None only for UNKNOWN_BONDS
    parsed: EvaluationInput | None = None  # the parsed input, when the run got that far
    issues: tuple[ValidationIssue, ...] = ()  # INVALID_INPUT: why the input is unusable
    unknown_bonds: str | None = None  # UNKNOWN_BONDS: the ids, comma separated


def normalise_bonds(bonds: Iterable[str] | None) -> list[str] | None:
    """Selected bond ids as reported in the result: sorted, without duplicates."""
    if bonds is None:
        return None
    unique = sorted(set(bonds))
    return unique or None


def run(
    command: str,
    data: bytes,
    *,
    bonds: Iterable[str] | None = None,
    include_cash_flows: bool = True,
) -> WorkflowResult:
    """Run ``validate`` or ``evaluate`` on raw input bytes."""
    if command not in COMMANDS:
        raise ValueError(f"unknown command {command!r}")
    selected = normalise_bonds(bonds)
    digest = hashlib.sha256(data).hexdigest()
    try:
        document = parse_document(read_document(data))
    except EvaluationInputError as error:
        return WorkflowResult(
            Outcome.INVALID_INPUT,
            invalid_input_document(command, error.issues, input_sha256=digest),
            issues=error.issues,
        )
    if selected is not None:
        try:
            document = select_bonds(document, selected)
        except KeyError as error:
            return WorkflowResult(
                Outcome.UNKNOWN_BONDS, None, document, unknown_bonds=error.args[0]
            )
    if command == "validate":
        result = validation_document(document, input_sha256=digest, bonds=selected)
        ok = result["status"] == "valid"
    else:
        result = evaluation_document(
            evaluate(document),
            input_sha256=digest,
            bonds=selected,
            include_cash_flows=include_cash_flows,
        )
        ok = result["status"] == "ok"
    return WorkflowResult(Outcome.OK if ok else Outcome.ITEM_FAILURES, result, document)


def unreadable_input(command: str, reason: str) -> Json:
    """The ``invalid_input`` document for input that could not be read at all."""
    issue = ValidationIssue("input", f"cannot be read: {reason}")
    return invalid_input_document(command, (issue,), input_sha256=None)
