"""Whole-document input errors, and JSON type names for error messages."""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from engine.common.exceptions import DomainValidationError


class EvaluationInputError(DomainValidationError):
    """The evaluation input document as a whole cannot be used; nothing is priced."""

    _prefix: ClassVar[str] = "invalid evaluation input"


def json_type(value: object) -> str:
    """The JSON name of a decoded value's type."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, int):
        return "number"
    if isinstance(value, list):
        return "array"
    if isinstance(value, Mapping):
        return "object"
    return type(value).__name__
