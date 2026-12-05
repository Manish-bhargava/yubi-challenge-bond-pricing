"""Regression: the sample evaluation must stay byte-for-byte identical.

``tests/regression/expected/sample_evaluation.json`` is the CLI output for
``data/sample/evaluation.json``. It was accepted only after
``tests/integration/test_sample_evaluation.py`` verified every value against the
Phase 2-8 public APIs and hand calculations; that test runs in the same suite,
so the fixture can never drift away from the engine unnoticed.

An intentional change (to the engine, the output format or the sample) is made by
regenerating the file and reviewing the diff line by line before committing it::

    PYTHONPATH=src uv run --frozen python -m cli.main evaluate data/sample/evaluation.json \\
        --quiet --output tests/regression/expected/sample_evaluation.json
    git diff tests/regression/expected/sample_evaluation.json

Any difference that the change does not explain is a regression.
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

from cli.main import main

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = ROOT / "tests" / "regression" / "expected" / "sample_evaluation.json"


def test_sample_output_is_byte_identical_to_the_reviewed_fixture() -> None:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = main(["evaluate", str(ROOT / "data" / "sample" / "evaluation.json")])
    assert code == 0
    assert out.getvalue() == EXPECTED.read_text(encoding="ascii")
