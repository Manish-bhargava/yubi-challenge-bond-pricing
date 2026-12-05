"""Pydantic models that document the API's response shapes in OpenAPI.

They describe; they do not produce. Every response body is written by
``application.result_json.dumps`` (or the health report's JSON), so the API's
bytes are exactly the CLI's. Tests validate real responses against these models
so the documentation cannot drift from what is sent. Decimal values are strings.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

ERROR_SCHEMA_VERSION = "bondforge-error/1"


class Issue(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    field: str
    message: str


class ErrorDocument(BaseModel):
    """An HTTP-level error: unknown route or method, bad query, body problems, bugs."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["bondforge-error/1"]
    status: Literal["error"]
    errors: list[Issue]


class InvalidInputDocument(BaseModel):
    """The document is unusable as a whole (the CLI's exit 3 document)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["bondforge-result/1"]
    command: Literal["validate", "evaluate"]
    input_schema_version: str
    input_sha256: str | None
    status: Literal["invalid_input"]
    errors: list[Issue]


class ValidationResultDocument(BaseModel):
    """A completed ``validate`` run (see the README for every field)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["bondforge-result/1"]
    command: Literal["validate"]
    input_schema_version: str
    input_sha256: str
    status: Literal["valid", "invalid_items"]
    options: dict[str, Any]
    snapshot: dict[str, str]
    summary: dict[str, int]
    items: list[dict[str, Any]]


class EvaluationResultDocument(BaseModel):
    """A completed ``evaluate`` run (see the README for every field)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["bondforge-result/1"]
    command: Literal["evaluate"]
    input_schema_version: str
    input_sha256: str
    status: Literal["ok", "partial"]
    options: dict[str, Any]
    decimal_policy: dict[str, Any]
    snapshot: dict[str, str]
    summary: dict[str, int]
    items: list[dict[str, Any]]


class HealthReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    service: Literal["bondforge"]
    phase: int
    status: Literal["ok", "failed"]
    python_version: str
    decimal_policy: dict[str, Any]
    self_checks: dict[str, bool]
    pricing_pipeline: str
