"""The CLI end to end: exit codes, JSON-only stdout, --output, --bond, determinism."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import application.workflow as workflow
from cli.main import main

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "data" / "sample" / "evaluation.json"
FAILURES = ROOT / "data" / "sample" / "with_failures.json"


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def write(tmp_path: Path, document: object, name: str = "input.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(document))
    return path


# --------------------------------------------------------------------------- exit codes


def test_sample_evaluates_with_exit_0(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "evaluate", str(SAMPLE))
    result = json.loads(out)
    assert code == 0
    assert result["status"] == "ok"
    assert result["input_sha256"] == hashlib.sha256(SAMPLE.read_bytes()).hexdigest()
    assert "8 priced, 0 failed" in err


def test_item_failures_give_exit_1_with_complete_results(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, err = run(capsys, "evaluate", str(FAILURES))
    result = json.loads(out)
    assert code == 1
    assert result["status"] == "partial"
    assert len(result["items"]) == 8  # nothing is dropped
    assert "items[3] FAIL-MISSING-CURVE: pricing: missing curve: INR-NO-SUCH-CURVE" in err


def test_validate_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "validate", str(SAMPLE))
    assert (code, json.loads(out)["status"]) == (0, "valid")
    code, out, _ = run(capsys, "validate", str(FAILURES))
    assert (code, json.loads(out)["status"]) == (1, "invalid_items")


@pytest.mark.parametrize("command", ["evaluate", "validate"])
def test_unusable_input_gives_exit_3_and_a_json_error_document(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, command: str
) -> None:
    path = tmp_path / "bad.json"
    path.write_text('{"schema_version": "bondforge-evaluation/1", "x": 0.5}')
    code, out, err = run(capsys, command, str(path))
    result = json.loads(out)
    assert code == 3
    assert result["status"] == "invalid_input"
    assert result["command"] == command
    assert result["errors"][0]["field"] == "input"
    assert result["input_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert "is not a usable evaluation input" in err
    assert str(tmp_path) not in out  # no paths in the JSON


def test_unreadable_input_gives_exit_3(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code, out, err = run(capsys, "evaluate", str(tmp_path / "missing.json"))
    result = json.loads(out)
    assert code == 3
    assert result["input_sha256"] is None
    assert result["errors"] == [
        {"field": "input", "message": "cannot be read: No such file or directory"}
    ]
    assert "cannot read" in err
    code, out, _ = run(capsys, "evaluate", str(tmp_path))  # a directory
    assert code == 3


def test_usage_errors_give_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "evaluate", str(SAMPLE), "--bond", "NOT-THERE")
    assert (code, out) == (2, "")
    assert "NOT-THERE" in err
    with pytest.raises(SystemExit) as excinfo:
        main(["evaluate"])
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit) as excinfo:
        main(["validate", str(SAMPLE), "--no-cash-flows"])  # evaluate-only option
    assert excinfo.value.code == 2


def test_unwritable_output_gives_exit_2(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code, out, err = run(capsys, "evaluate", str(SAMPLE), "--output", str(tmp_path / "no" / "x"))
    assert (code, out) == (2, "")
    assert "cannot write" in err


def test_internal_errors_give_exit_4_and_no_json(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(document: object) -> object:
        raise ZeroDivisionError("a bug")

    monkeypatch.setattr(workflow, "evaluate", broken)
    code, out, err = run(capsys, "evaluate", str(SAMPLE))
    assert (code, out) == (4, "")
    assert "ZeroDivisionError: a bug" in err
    assert "internal error" in err


def test_help_documents_every_exit_code(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["evaluate", "--help"])
    out = capsys.readouterr().out
    for code in range(5):
        assert f"\n  {code}  " in out


# --------------------------------------------------------------------------- streams and files


def test_stdout_is_only_json_and_quiet_silences_the_summary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, err = run(capsys, "evaluate", str(FAILURES), "--quiet")
    assert code == 1
    json.loads(out)  # the whole stdout is one JSON document
    assert err == ""


def test_output_file_matches_stdout_and_leaves_stdout_empty(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _, stdout_text, _ = run(capsys, "evaluate", str(SAMPLE))
    target = tmp_path / "result.json"
    code, out, _ = run(capsys, "evaluate", str(SAMPLE), "--output", str(target))
    assert (code, out) == (0, "")
    assert target.read_text() == stdout_text
    assert [p.name for p in tmp_path.iterdir()] == ["result.json"]  # no temporary file left


def test_bond_filter_keeps_input_indices(capsys: pytest.CaptureFixture[str]) -> None:
    _, full, _ = run(capsys, "evaluate", str(SAMPLE))
    code, out, _ = run(
        capsys, "evaluate", str(SAMPLE), "--bond", "SYN-FX-2053-M", "--bond", "SYN-ZC-2026"
    )
    result = json.loads(out)
    assert code == 0
    assert result["options"]["bonds"] == ["SYN-FX-2053-M", "SYN-ZC-2026"]
    assert [(i["index"], i["bond_id"]) for i in result["items"]] == [
        (0, "SYN-ZC-2026"),
        (5, "SYN-FX-2053-M"),
    ]
    by_id = {i["bond_id"]: i for i in json.loads(full)["items"]}
    assert result["items"][1] == by_id["SYN-FX-2053-M"]  # identical to the full run


def test_no_cash_flows_changes_only_the_cash_flow_detail(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, full, _ = run(capsys, "evaluate", str(SAMPLE))
    _, slim, _ = run(capsys, "evaluate", str(SAMPLE), "--no-cash-flows")
    full_doc: Any = json.loads(full)
    for item in full_doc["items"]:
        del item["price"]["cash_flows"]
    full_doc["options"]["cash_flows"] = False
    assert json.loads(slim) == full_doc


def test_health_still_works(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "health")
    assert code == 0
    assert json.loads(out)["status"] == "ok"


# --------------------------------------------------------------------------- determinism


def test_output_is_byte_identical_across_processes_and_hash_seeds() -> None:
    import application
    import engine

    paths = os.pathsep.join(
        str(Path(str(module.__file__)).resolve().parents[1]) for module in (engine, application)
    )
    outputs = set()
    for seed in ("0", "1", "4242"):
        run_ = subprocess.run(
            [sys.executable, "-m", "cli.main", "evaluate", str(SAMPLE), "--quiet"],
            env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": paths},
            capture_output=True,
            check=False,
        )
        assert run_.returncode == 0, run_.stderr
        assert run_.stderr == b""
        outputs.add(run_.stdout)
    assert len(outputs) == 1


def test_atomic_write_removes_its_temporary_file_when_the_rename_fails(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(source: str, target: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("os.replace", refuse)
    code, out, err = run(capsys, "evaluate", str(SAMPLE), "--output", str(tmp_path / "r.json"))
    assert (code, out) == (2, "")
    assert "Permission denied" in err
    assert list(tmp_path.iterdir()) == []
