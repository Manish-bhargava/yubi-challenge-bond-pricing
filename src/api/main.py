"""BondForge HTTP API: a thin adapter over ``application.workflow``.

Routes
------
``GET  /health``            the CLI's health report (200, or 503 if a self-check fails)
``POST /api/v1/validate``   the CLI's ``validate`` on the request body
``POST /api/v1/evaluate``   the CLI's ``evaluate`` on the request body

The body is read as raw bytes and decoded by the same strict reader as the CLI
(decimals as strings, no floats, NaN or duplicate keys), never by FastAPI or
Pydantic, so a body like ``0.075`` can never become a binary float. Response
bodies are the CLI's exact bytes: for the same input and options the API and
the CLI return byte-identical documents.

Status codes: 200 a completed run (``ok``, ``partial``, ``valid`` or
``invalid_items``; item failures are in the body, CLI exit 0/1); 400 the input
document is unusable (the CLI's ``invalid_input`` document, CLI exit 3); 422 a
bad query parameter, including an unknown ``bond`` (CLI exit 2); 413 body over
:data:`MAX_BODY_BYTES`; 415 content type is not ``application/json``; 404/405
unknown route or method; 500 internal error (CLI exit 4; traceback logged only).

Every response carries ``X-Request-ID`` (a valid incoming one is echoed, otherwise
a UUID4 is generated). It is never written into a body, so bodies stay
deterministic. One log line per request goes to the ``bondforge.api`` logger;
bodies are never logged. There is no authentication: this is a local evaluation
service. Pricing is CPU-bound and runs in a worker thread so ``/health`` stays
responsive; parallel requests do not make pricing faster (the GIL).
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Final
from urllib.parse import quote

from fastapi import FastAPI, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from api.schemas import (
    ERROR_SCHEMA_VERSION,
    ErrorDocument,
    EvaluationResultDocument,
    HealthReport,
    InvalidInputDocument,
    ValidationResultDocument,
)
from application.health import build_health_report
from application.result_json import dumps
from application.workflow import Outcome, run

MAX_BODY_BYTES: Final = 10 * 1024 * 1024
REQUEST_ID_HEADER: Final = "X-Request-ID"
_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_QUERY: Final = {"validate": frozenset({"bond"}), "evaluate": frozenset({"bond", "cash_flows"})}
_STATUS: Final = {
    Outcome.OK: 200,
    Outcome.ITEM_FAILURES: 200,
    Outcome.INVALID_INPUT: 400,
    Outcome.UNKNOWN_BONDS: 422,
}
_JSON: Final = "application/json"

LOGGER = logging.getLogger("bondforge.api")


class _RequestError(Exception):
    """A problem with the HTTP request itself (not with the evaluation document)."""

    def __init__(self, status: int, field: str, message: str) -> None:
        super().__init__(message)
        self.status, self.field, self.message = status, field, message


def error_response(status: int, field: str, message: str) -> Response:
    document = {
        "schema_version": ERROR_SCHEMA_VERSION,
        "status": "error",
        "errors": [{"field": field, "message": message}],
    }
    return Response(dumps(document), status_code=status, media_type=_JSON)


def _request_id(request: Request) -> str:
    supplied = request.headers.get(REQUEST_ID_HEADER)
    if supplied is not None and _REQUEST_ID.fullmatch(supplied):
        return supplied
    return str(uuid.uuid4())


async def _trace(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Request id, one log line, and the last-resort 500 (so it also carries the id)."""
    request_id = _request_id(request)
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        LOGGER.exception("request_id=%s unhandled error", request_id)
        response = error_response(500, "server", "internal error (not an input problem)")
    response.headers[REQUEST_ID_HEADER] = request_id
    LOGGER.info(
        "request_id=%s method=%s path=%s status=%d duration_ms=%.1f",
        request_id,
        request.method,
        quote(request.url.path, safe="/"),  # percent-encoded: cannot forge log fields
        response.status_code,
        (time.perf_counter() - started) * 1000,
    )
    return response


async def _http_error(request: Request, error: Exception) -> Response:
    assert isinstance(error, StarletteHTTPException)
    return error_response(error.status_code, "request", str(error.detail))


def _options(request: Request, command: str) -> tuple[list[str] | None, bool]:
    params = request.query_params
    unknown = sorted(set(params.keys()) - _QUERY[command])
    if unknown:
        raise _RequestError(422, unknown[0], f"is not a {command} option")
    bonds = params.getlist("bond") or None
    if bonds is not None and not all(bonds):
        raise _RequestError(422, "bond", "must not be empty")
    flags = params.getlist("cash_flows")
    if len(flags) > 1:
        raise _RequestError(422, "cash_flows", "must be given at most once")
    if flags and flags[0] not in ("true", "false"):
        raise _RequestError(422, "cash_flows", "must be true or false")
    return bonds, not flags or flags[0] == "true"


async def _body(request: Request) -> bytes:
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type != _JSON:
        raise _RequestError(415, "content-type", f"must be {_JSON}")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise _RequestError(413, "body", f"is larger than {MAX_BODY_BYTES} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


async def _run_command(request: Request, command: str) -> Response:
    try:
        bonds, cash_flows = _options(request, command)
        data = await _body(request)
    except _RequestError as error:
        return error_response(error.status, error.field, error.message)
    result = await run_in_threadpool(run, command, data, bonds=bonds, include_cash_flows=cash_flows)
    if result.outcome is Outcome.UNKNOWN_BONDS:
        return error_response(422, "bond", f"names bonds not in the input: {result.unknown_bonds}")
    assert result.document is not None
    return Response(dumps(result.document), status_code=_STATUS[result.outcome], media_type=_JSON)


def _documented(model: type[Any], description: str) -> dict[str, Any]:
    return {"model": model, "description": description}


_INPUT_BODY: Final = {
    "requestBody": {
        "required": True,
        "content": {
            _JSON: {
                "schema": {
                    "type": "object",
                    "description": "A bondforge-evaluation/1 document (see the README). "
                    "Decimal values must be JSON strings; JSON floats, NaN, Infinity and "
                    "duplicate keys are rejected.",
                }
            }
        },
    }
}
_ERRORS: Final[dict[int | str, dict[str, Any]]] = {
    400: _documented(InvalidInputDocument, "The input document is unusable as a whole"),
    413: _documented(ErrorDocument, f"Body larger than {MAX_BODY_BYTES} bytes"),
    415: _documented(ErrorDocument, "Content type is not application/json"),
    422: _documented(ErrorDocument, "Bad query parameter, including an unknown bond"),
    500: _documented(ErrorDocument, "Internal error"),
}


def create_app() -> FastAPI:
    if not LOGGER.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
        LOGGER.addHandler(handler)
        LOGGER.setLevel(logging.INFO)
    app = FastAPI(
        title="BondForge API",
        version="1",
        description="Validate and evaluate bondforge-evaluation/1 documents. "
        "Every Decimal is a JSON string; responses equal the CLI's output byte for byte.",
    )
    app.middleware("http")(_trace)
    app.add_exception_handler(StarletteHTTPException, _http_error)

    @app.get(
        "/health",
        responses={
            200: _documented(HealthReport, "Every self-check passed"),
            503: _documented(HealthReport, "A self-check failed"),
        },
    )
    def health() -> Response:
        report = build_health_report()
        body = json.dumps(report, indent=2, sort_keys=True) + "\n"
        return Response(
            body, status_code=200 if report["status"] == "ok" else 503, media_type=_JSON
        )

    @app.post(
        "/api/v1/validate",
        openapi_extra=_INPUT_BODY,
        responses={200: _documented(ValidationResultDocument, "Validation completed"), **_ERRORS},
    )
    async def validate(request: Request) -> Response:
        """Check a document without pricing (query: repeatable ``bond``)."""
        return await _run_command(request, "validate")

    @app.post(
        "/api/v1/evaluate",
        openapi_extra=_INPUT_BODY,
        responses={200: _documented(EvaluationResultDocument, "Evaluation completed"), **_ERRORS},
    )
    async def evaluate(request: Request) -> Response:
        """Price every item and run demand analysis (query: ``bond``, ``cash_flows``)."""
        return await _run_command(request, "evaluate")

    return app


app = create_app()
