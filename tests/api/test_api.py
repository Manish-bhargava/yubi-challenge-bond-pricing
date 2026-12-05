"""The HTTP API: byte parity with the CLI, strict input, status codes, request ids."""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

import api.main as api_main
import application.workflow as workflow
from api.main import create_app
from api.schemas import (
    ErrorDocument,
    EvaluationResultDocument,
    HealthReport,
    InvalidInputDocument,
    ValidationResultDocument,
)
from cli.main import main

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "data" / "sample" / "evaluation.json"
FAILURES = ROOT / "data" / "sample" / "with_failures.json"
GOLDEN = ROOT / "tests" / "regression" / "expected" / "sample_evaluation.json"
JSON_HEADERS = {"content-type": "application/json"}
UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as test_client:
        yield test_client


def no_float(text: str) -> object:
    raise AssertionError(f"the response contains the JSON float {text}")


def body(response: Any) -> Any:
    return json.loads(response.content, parse_float=no_float)


def cli_stdout(*args: str) -> tuple[int, bytes]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = main(list(args))
    return code, out.getvalue().encode("ascii")


def post(client: TestClient, command: str, data: bytes, params: Any = None) -> Any:
    return client.post(f"/api/v1/{command}", content=data, headers=JSON_HEADERS, params=params)


def check_model(model: type[BaseModel], response: Any) -> None:
    model.model_validate(body(response))


# --------------------------------------------------------------------------- parity with the CLI


def test_sample_evaluation_equals_the_reviewed_golden_bytes(client: TestClient) -> None:
    response = post(client, "evaluate", SAMPLE.read_bytes())
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.content == GOLDEN.read_bytes()
    check_model(EvaluationResultDocument, response)


@pytest.mark.parametrize("path", [SAMPLE, FAILURES], ids=["sample", "with_failures"])
@pytest.mark.parametrize(
    ("command", "params", "cli_options"),
    [
        ("evaluate", None, []),
        ("evaluate", {"cash_flows": "false"}, ["--no-cash-flows"]),
        ("evaluate", {"cash_flows": "true"}, []),
        ("evaluate", [("bond", "SYN-ZC-2026"), ("bond", "SYN-ZC-2026")], ["--bond", "SYN-ZC-2026"]),
        ("validate", None, []),
        ("validate", {"bond": "SYN-ZC-2026"}, ["--bond", "SYN-ZC-2026"]),
    ],
)
def test_every_command_and_option_equals_the_cli_byte_for_byte(
    client: TestClient,
    path: Path,
    command: str,
    params: Any,
    cli_options: list[str],
) -> None:
    code, expected = cli_stdout(command, str(path), "--quiet", *cli_options)
    response = post(client, command, path.read_bytes(), params)
    assert response.status_code == 200
    assert code in (0, 1)
    assert response.content == expected
    model = EvaluationResultDocument if command == "evaluate" else ValidationResultDocument
    check_model(model, response)


def test_generated_out_of_sample_input_equals_the_cli(client: TestClient, tmp_path: Path) -> None:
    target = tmp_path / "generated.json"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "generate_sample_data.py"),
            "--items",
            "200",
            "--invalid-every",
            "40",
            "--demand-every",
            "7",
            "-o",
            str(target),
        ],
        check=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    _, expected = cli_stdout("evaluate", str(target), "--quiet")
    response = post(client, "evaluate", target.read_bytes())
    assert response.status_code == 200
    assert body(response)["status"] == "partial"
    assert response.content == expected


def test_status_reflects_partial_and_invalid_items(client: TestClient) -> None:
    assert body(post(client, "evaluate", FAILURES.read_bytes()))["status"] == "partial"
    assert body(post(client, "validate", FAILURES.read_bytes()))["status"] == "invalid_items"
    assert body(post(client, "validate", SAMPLE.read_bytes()))["status"] == "valid"


# --------------------------------------------------------------------------- unusable documents


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xef\xbb\xbf{}",
        '{"d": "é"}'.encode("latin-1"),
        b'{"schema_version": "bondforge-evaluation/1", "x": 0.5}',
        b'{"schema_version": "bondforge-evaluation/1", "x": NaN}',
        b'{"schema_version": "bondforge-evaluation/1", "schema_version": "x"}',
        b"[" * 100_000 + b"]" * 100_000,
        b'{"n": 1' + b"0" * 5000 + b"}",
        b"[]",
    ],
)
@pytest.mark.parametrize("command", ["validate", "evaluate"])
def test_unusable_documents_give_400_with_the_cli_document(
    client: TestClient, tmp_path: Path, command: str, data: bytes
) -> None:
    path = tmp_path / "input.json"
    path.write_bytes(data)
    code, expected = cli_stdout(command, str(path))
    response = post(client, command, data)
    assert (code, response.status_code) == (3, 400)
    assert response.content == expected
    check_model(InvalidInputDocument, response)


# --------------------------------------------------------------------------- request errors


@pytest.mark.parametrize(
    ("command", "params", "field"),
    [
        ("evaluate", {"bond": "NOT-THERE"}, "bond"),
        ("evaluate", {"bond": ""}, "bond"),
        ("evaluate", {"cash_flows": "yes"}, "cash_flows"),
        ("evaluate", {"cash_flows": "1"}, "cash_flows"),
        ("evaluate", [("cash_flows", "true"), ("cash_flows", "false")], "cash_flows"),
        ("evaluate", {"cashflows": "false"}, "cashflows"),
        ("validate", {"cash_flows": "false"}, "cash_flows"),
    ],
)
def test_bad_query_parameters_give_422(
    client: TestClient, command: str, params: Any, field: str
) -> None:
    response = post(client, command, SAMPLE.read_bytes(), params)
    assert response.status_code == 422
    assert body(response)["errors"][0]["field"] == field
    check_model(ErrorDocument, response)


def test_unknown_bond_message_matches_the_cli(client: TestClient) -> None:
    response = post(client, "evaluate", SAMPLE.read_bytes(), [("bond", "B"), ("bond", "A")])
    assert body(response)["errors"] == [
        {"field": "bond", "message": "names bonds not in the input: A, B"}
    ]


@pytest.mark.parametrize(
    "content_type", [None, "text/plain", "application/xml", "multipart/form-data"]
)
def test_wrong_content_type_gives_415(client: TestClient, content_type: str | None) -> None:
    headers = {} if content_type is None else {"content-type": content_type}
    response = client.post("/api/v1/evaluate", content=SAMPLE.read_bytes(), headers=headers)
    assert response.status_code == 415
    check_model(ErrorDocument, response)


def test_json_with_a_charset_parameter_is_accepted(client: TestClient) -> None:
    response = client.post(
        "/api/v1/evaluate",
        content=SAMPLE.read_bytes(),
        headers={"content-type": "Application/JSON; charset=utf-8"},
    )
    assert response.status_code == 200


def test_oversized_bodies_give_413_declared_or_streamed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_main, "MAX_BODY_BYTES", 1000)
    declared = post(client, "evaluate", b" " * 1001)
    assert declared.status_code == 413
    check_model(ErrorDocument, declared)

    def chunks() -> Iterator[bytes]:  # no Content-Length: sent chunked
        for _ in range(5):
            yield b" " * 300

    streamed = client.post("/api/v1/evaluate", content=chunks(), headers=JSON_HEADERS)
    assert "content-length" not in streamed.request.headers
    assert streamed.status_code == 413
    assert post(client, "evaluate", b" " * 1000).status_code == 400  # at the limit: read


def test_unknown_routes_and_methods_use_the_error_document(client: TestClient) -> None:
    missing = client.get("/api/v1/price")
    wrong_method = client.get("/api/v1/evaluate")
    assert (missing.status_code, wrong_method.status_code) == (404, 405)
    for response in (missing, wrong_method):
        check_model(ErrorDocument, response)
        assert "x-request-id" in response.headers


def test_internal_errors_give_500_without_a_traceback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(document: object) -> object:
        raise ZeroDivisionError("a bug")

    monkeypatch.setattr(workflow, "evaluate", broken)
    response = post(client, "evaluate", SAMPLE.read_bytes(), None)
    request_id = response.headers["x-request-id"]
    assert response.status_code == 500
    assert body(response)["errors"] == [
        {"field": "server", "message": "internal error (not an input problem)"}
    ]
    assert b"Traceback" not in response.content
    assert b"ZeroDivisionError" not in response.content
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert request_id in errors[0].getMessage()
    assert errors[0].exc_info is not None


# --------------------------------------------------------------------------- request ids and logs


def test_request_id_is_generated_echoed_or_replaced_and_never_in_the_body(
    client: TestClient,
) -> None:
    generated = post(client, "evaluate", SAMPLE.read_bytes())
    assert UUID4.fullmatch(generated.headers["x-request-id"])
    echoed = client.post(
        "/api/v1/evaluate",
        content=SAMPLE.read_bytes(),
        headers={**JSON_HEADERS, "X-Request-ID": "client-42.a_b"},
    )
    assert echoed.headers["x-request-id"] == "client-42.a_b"
    for bad in ("x" * 65, "has space", "semi;colon"):
        replaced = client.get("/health", headers={"X-Request-ID": bad})
        assert UUID4.fullmatch(replaced.headers["x-request-id"])
    assert generated.content == echoed.content  # bodies are deterministic
    assert b"client-42" not in echoed.content
    assert generated.headers["x-request-id"].encode() not in generated.content


def test_one_log_line_per_request_without_the_body(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="bondforge.api")
    response = post(client, "evaluate", SAMPLE.read_bytes())
    lines = [r.getMessage() for r in caplog.records if r.name == "bondforge.api"]
    assert len(lines) == 1
    assert lines[0].startswith(f"request_id={response.headers['x-request-id']} method=POST")
    assert "path=/api/v1/evaluate status=200" in lines[0]
    assert "SYN-" not in lines[0]


def test_a_path_cannot_forge_log_fields(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="bondforge.api")
    response = client.get(
        "/x%20request_id=forged%20status=200%20method=GET%20duration_ms=1",
        headers={"X-Request-ID": "real-id"},
    )
    lines = [r.getMessage() for r in caplog.records if r.name == "bondforge.api"]
    assert response.status_code == 404
    assert len(lines) == 1
    line = lines[0]
    fields = dict(token.split("=", 1) for token in line.split(" "))
    assert list(fields) == ["request_id", "method", "path", "status", "duration_ms"]
    assert fields["request_id"] == "real-id"
    assert fields["status"] == "404"
    assert fields["method"] == "GET"
    assert (
        fields["path"] == "/x%20request_id%3Dforged%20status%3D200%20method%3DGET%20duration_ms%3D1"
    )
    assert line.count("request_id=") == 1
    assert line.count("status=") == 1


@pytest.mark.parametrize(
    ("path", "logged"),
    [
        ("/api/v1/evaluate", "/api/v1/evaluate"),
        ("/a%0Ab", "/ab"),  # the URL parser already drops newlines
        ("/a%3Bb%22c", "/a%3Bb%22c"),
        ("/%C3%BC", "/%C3%BC"),
    ],
)
def test_logged_paths_are_percent_encoded(
    client: TestClient, caplog: pytest.LogCaptureFixture, path: str, logged: str
) -> None:
    caplog.set_level(logging.INFO, logger="bondforge.api")
    client.get(path)
    (line,) = [r.getMessage() for r in caplog.records if r.name == "bondforge.api"]
    assert f" path={logged} status=" in line
    assert len(line.split(" ")) == 5


# --------------------------------------------------------------------------- health and docs


def test_health_equals_the_cli_report(client: TestClient) -> None:
    code, expected = cli_stdout("health")
    response = client.get("/health")
    assert (code, response.status_code) == (0, 200)
    assert response.content == expected
    check_model(HealthReport, response)
    assert body(response)["phase"] == 10


def test_failing_health_gives_503(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import application.health as health

    monkeypatch.setattr(health, "to_decimal", lambda value: value)
    response = client.get("/health")
    assert response.status_code == 503
    assert body(response)["status"] == "failed"


def test_openapi_documents_exactly_the_three_routes(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    assert set(schema["paths"]) == {"/health", "/api/v1/validate", "/api/v1/evaluate"}
    for command in ("validate", "evaluate"):
        operation = schema["paths"][f"/api/v1/{command}"]["post"]
        assert "application/json" in operation["requestBody"]["content"]
        assert {"200", "400", "413", "415", "422", "500"} <= set(operation["responses"])


# --------------------------------------------------------------------------- layering


def test_engine_application_and_cli_never_import_the_web_stack() -> None:
    code = (
        "import sys, engine.batch, engine.demand, application.workflow, cli.main\n"
        "loaded = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'fastapi', 'pydantic', 'starlette', 'uvicorn', 'api', 'httpx2'})\n"
        "print(loaded)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    assert result.stdout.strip() == "[]"
