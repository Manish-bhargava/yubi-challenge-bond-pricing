# BondForge: High-Precision Bond Pricing Engine

Yubi Engineering Campus Challenge, **Problem 1: High-Precision Bond Pricing Engine**.

> **Status: Phase 1 (foundation).** The project skeleton, pinned environment, Decimal precision
> policy and a containerised health check are in place. Bond models, market data, day-count,
> schedules, cash flows, pricing and demand elasticity are **not implemented yet**. The
> end-to-end run on sample evaluation data arrives in a later phase.

## One command

```bash
make run
```

This builds the Docker image and runs it. For now the container prints a structured JSON health
check (Python version, active Decimal policy, self-check results). Later phases will replace it
with the full pricing run on sample data.

Without `make`, the equivalent is:

```bash
docker build -t bondforge:local . && docker run --rm bondforge:local
```

## Requirements

| Tool | Version | Needed for |
|------|---------|-----------|
| Docker | any recent engine | `make run` (the only requirement for the one-command path) |
| uv | 0.10.x | local development |
| Python | 3.12 (uv selects it from `requires-python`) | local development |
| make | any | convenience targets |

## Local development

```bash
make install      # uv sync --frozen: exact versions from uv.lock, dev tools included
make test         # pytest
make check        # lock-check + ruff lint + ruff format check + mypy --strict + pytest
make health       # run the health check locally without Docker
make help         # list every target
```

| Target | What it does |
|--------|--------------|
| `install` | Create `.venv` exactly from `uv.lock` |
| `lock-check` | Fail if `uv.lock` is out of date with `pyproject.toml` |
| `test` | Run the test suite |
| `lint` / `format-check` | ruff lint / format check |
| `typecheck` | mypy in strict mode |
| `check` | All of the above |
| `health` | Local health check |
| `docker-build` / `docker-run` | Build the image / run it |
| `run` | `docker-build` + `docker-run` |

## Reproducibility

- Python is constrained to `>=3.12,<3.13`. The image uses `python:3.12.12-slim-bookworm` pinned by digest.
- All dependencies are pinned exactly in `pyproject.toml` and locked with hashes in `uv.lock`.
  Docker installs with `uv sync --frozen`, which fails instead of re-resolving.
- The project runs from `src/` through an explicit import path (no build backend), so
  every installed package is covered by the lockfile.
- Phase 1 has **no third-party runtime dependencies**. The dev tools are pytest, hypothesis, ruff and mypy.

## Architecture (current)

```
src/
  engine/            financial engine: independent of HTTP, UI and databases
    common/
      precision.py   central Decimal policy (implemented)
      exceptions.py  structured error hierarchy (implemented: base + numeric policy)
  cli/main.py        `health` command (implemented)
  application/ api/ frontend/   empty placeholders for later phases
tests/unit/          precision policy + CLI health tests
```

### Decimal precision policy (`src/engine/common/precision.py`)

- 34 significant digits (IEEE 754 decimal128). Internal rounding is ROUND_HALF_EVEN and applies only beyond 34 digits.
- Floats, booleans, NaN/Infinity and malformed or non-ASCII numeric strings are **rejected**. Inputs with more
  than 34 significant digits are rejected, not silently rounded.
- InvalidOperation, DivisionByZero, Overflow, Underflow and FloatOperation are trapped and raised as
  `NumericPolicyError`.
- Output rounding needs an explicit number of decimal places **and** an explicit rounding mode. There is no
  default, because the challenge does not specify a quotation precision.
- Each calculation runs in its own context (`financial_context()`). The global decimal context is never modified.
