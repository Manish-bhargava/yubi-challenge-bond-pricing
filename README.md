# BondForge: High-Precision Bond Pricing Engine

Yubi Engineering Campus Challenge, **Problem 1: High-Precision Bond Pricing Engine**.

> **Status: Phase 2 complete (bond domain models).** Implemented so far: the pinned
> environment, the Decimal precision policy, validated immutable bond and term-sheet models,
> a term-sheet parser, and a containerised health check.
>
> **Not implemented yet:** market data, day-count fractions, holiday calendars and business-day
> adjustment, coupon schedules, cash flows, accrued interest, pricing and discounting, the yield
> solver, demand elasticity, batch pricing, the API and the frontend. The end-to-end run on
> sample evaluation data arrives in a later phase.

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
- The project runs from `src/` through an explicit import path (no build backend), so every
  installed package is covered by the lockfile.
- There are **no third-party runtime dependencies** yet. The dev tools are pytest, hypothesis, ruff and mypy.

## Architecture (current)

```
src/
  engine/                  financial engine: independent of HTTP, UI and databases
    common/
      precision.py         central Decimal policy                          [implemented]
      exceptions.py        structured error hierarchy                      [implemented]
    bonds/
      conventions.py       instrument / convention identifiers (no maths)  [implemented]
      models.py            immutable, validated TermSheet and Bond          [implemented]
      term_sheets.py       parse untrusted input into a Bond                [implemented]
    market_data/ schedules/ cashflows/ pricing/ demand/ batch/   empty, later phases
  cli/main.py              `health` command                                 [implemented]
  application/ api/ frontend/                                              empty, later phases
tests/unit/
  test_precision.py        Decimal policy (unit + property-based)
  test_exceptions.py       error serialisation: copy / deepcopy / pickle
  test_bond_models.py      direct model construction and invariants
  test_term_sheets.py      parsing untrusted term-sheet input
  test_cli_health.py       health command
```

### Exceptions (`src/engine/common/exceptions.py`)

| Exception | Raised when |
|-----------|-------------|
| `BondForgeError` | Base class for every deliberate engine error |
| `NumericPolicyError` | A number violates the precision policy, or decimal arithmetic faults. Has `.field` and `.reason`. |
| `TermSheetValidationError` | A term sheet is malformed or inconsistent. `.issues` lists every `ValidationIssue(field, message)` found. |
| `UnsupportedInstrumentError` | Subclass of the above: the instrument type or feature is recognised but not supported |

All of them survive `copy.copy`, `copy.deepcopy` and `pickle` with their structured fields
intact, so later phases can pass them between processes.

### Decimal precision policy (`src/engine/common/precision.py`)

- 34 significant digits (IEEE 754 decimal128). Internal rounding is ROUND_HALF_EVEN and applies only beyond 34 digits.
- Floats, booleans, NaN/Infinity and malformed or non-ASCII numeric strings are **rejected**. Inputs with more
  than 34 significant digits, or an exponent outside ±999,999, are rejected, not silently rounded.
- InvalidOperation, DivisionByZero, Overflow, Underflow and FloatOperation are trapped and raised as
  `NumericPolicyError`.
- Output rounding needs an explicit number of decimal places **and** an explicit rounding mode. There is no
  default, because the challenge does not specify a quotation precision.
- Each calculation runs in its own context (`financial_context()`). The global decimal context is never modified.
- Bond models apply the **same** policy whether they are built directly or through the parser.

## Bond domain (`src/engine/bonds/`)

### Supported and rejected instruments

| Instrument type | Status |
|-----------------|--------|
| `FIXED_RATE_BULLET` | Supported: fixed periodic coupon, all principal repaid at maturity |
| `ZERO_COUPON` | Supported: no coupons, a single redemption at maturity |
| `FLOATING_RATE`, `CALLABLE`, `PUTTABLE`, `AMORTIZING` | Rejected with `UnsupportedInstrumentError` (the matching feature keys `floating_index`, `call_schedule`, `put_schedule` and `amortization_schedule` are rejected too) |
| anything else | Rejected with `TermSheetValidationError` |

### Term-sheet input format

`engine.bonds.parse_bond(mapping)` takes a flat mapping, for example decoded JSON. Keys are
case-sensitive and unknown keys are rejected.

| Key | Required | Value |
|-----|----------|-------|
| `bond_id` | yes | 1–64 chars: letters, digits, `.` `_` `:` `-`, starting with a letter or digit |
| `instrument_type` | yes | `FIXED_RATE_BULLET` or `ZERO_COUPON` |
| `currency` | yes | three upper-case letters (ISO 4217 **format only**; membership in the ISO list is not checked) |
| `principal` | yes | numeric string or integer, greater than 0, in currency units |
| `issue_date` | yes | `YYYY-MM-DD` |
| `maturity_date` | yes | `YYYY-MM-DD`, strictly after `issue_date` |
| `coupon_rate` | fixed-rate only | annual rate as a **decimal fraction**: `"0.075"` = 7.5%. Must be > 0 and ≤ 1. Omit for zero-coupon. |
| `coupon_frequency` | fixed-rate only | `ANNUAL`, `SEMI_ANNUAL`, `QUARTERLY` or `MONTHLY`. Omit for zero-coupon. |
| `day_count` | yes | `ACT_365_FIXED`, `ACT_360`, `ACT_ACT_ICMA`, `THIRTY_360_BOND_BASIS` or `THIRTY_E_360` (`ACT_ACT_ICMA` is not allowed for zero-coupon) |
| `business_day_convention` | yes | `UNADJUSTED`, `FOLLOWING`, `MODIFIED_FOLLOWING` or `PRECEDING` |
| `calendar` | yes | upper-case identifier, for example `WEEKENDS_ONLY` |
| `redemption_percent` | no | **percentage number** of principal repaid at maturity: `"100"` = par, `"102.5"` = 102.5%. It is not a fraction, so `"1"` means 1%. Must be > 0, with no upper limit. Defaults to `"100"`. |

Numbers must be strings or integers. Floats are rejected. Every problem in the input is reported
together in a single `TermSheetValidationError`.

Example:

```json
{
  "bond_id": "FRB-2029",
  "instrument_type": "FIXED_RATE_BULLET",
  "currency": "INR",
  "principal": "1000000",
  "issue_date": "2024-01-15",
  "maturity_date": "2029-01-15",
  "coupon_rate": "0.075",
  "coupon_frequency": "SEMI_ANNUAL",
  "day_count": "ACT_365_FIXED",
  "business_day_convention": "FOLLOWING",
  "calendar": "WEEKENDS_ONLY"
}
```

### What is identifiers only, for now

Day-count, business-day and calendar values are validated **identifiers**. The day-count
fractions, holiday calendars and date adjustments behind them are implemented in a later phase.
Whether a calendar identifier actually exists is checked then too.

### Accepted ranges and project assumptions

- No minimum or maximum principal is imposed beyond "greater than 0" and the 34-digit precision
  policy. Dates may be anything Python's `date` supports (0001-01-01 to 9999-12-31).
- **Open item:** a calculation safety policy is needed before pricing is implemented. Extreme but
  valid inputs (for example principal `1E+999999`, or a maturity near 9999-12-31) could overflow
  later arithmetic. Such faults are trapped and raised, never silently wrong, but the acceptable
  ranges still have to be decided.
- These are **project assumptions for the current scope, not universal financial rules**:
  - negative coupon rates are rejected;
  - a fixed-rate bond with a zero coupon must be declared `ZERO_COUPON`;
  - coupon rates above 1 (100%) are rejected, to catch percent/fraction mix-ups;
  - the supported convention lists are a deliberate starting set, because the challenge specifies none.
