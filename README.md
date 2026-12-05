# BondForge: High-Precision Bond Pricing Engine

Yubi Engineering Campus Challenge, **Problem 1: High-Precision Bond Pricing Engine**.

> **Status: Phase 10 implemented (optional HTTP API over the evaluation pipeline), pending review.**
> Implemented so far: the pinned environment, the Decimal precision policy, validated immutable
> bond and term-sheet models, a term-sheet parser, validated market quotes, reference rates and
> yield curves, immutable fingerprinted market-data snapshots, day-count fractions, explicit
> business calendars with business-day adjustment, coupon schedule generation, contractual cash
> flows (coupons and redemption), accrued interest, curve-based dirty and clean prices, price
> elasticity of demand (arc elasticity, demand models, price scenarios), batch pricing with
> measured benchmarks, and an end-to-end CLI (`validate`, `evaluate`, `health`) that runs the
> whole pipeline on a versioned JSON input and writes a versioned JSON result, plus an optional
> FastAPI HTTP API that returns the same documents byte for byte.
>
> **Not implemented yet:** yield-based pricing, the yield solver, the frontend and CI.

## One command

```bash
make run
```

This builds the Docker image and evaluates the bundled **synthetic** sample
(`data/sample/evaluation.json`: 8 bonds on two curves and two calendars, 3 with demand inputs)
end to end: validation, snapshot, schedules, cash flows, batch pricing and demand analysis. The
JSON result goes to stdout and a one-line summary to stderr.

Without `make`, the equivalent is:

```bash
docker build -t bondforge:local . && docker run --rm bondforge:local
```

Other data, and the other commands, run in the same image:

```bash
docker run --rm -v "$PWD/my-input.json:/in.json:ro" bondforge:local evaluate /in.json
docker run --rm -v "$PWD/my-input.json:/in.json:ro" bondforge:local validate /in.json
docker run --rm bondforge:local health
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
make evaluate     # evaluate the synthetic sample locally without Docker (JSON on stdout)
make api          # serve the optional HTTP API on 127.0.0.1:8000 (no Docker)
make bench        # benchmark batch pricing, write benchmarks/results.json (several minutes)
make bench-check  # wall-clock check that batch pricing is at least 2x the reference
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
| `evaluate` | Local `evaluate` of `data/sample/evaluation.json` |
| `api` / `docker-api` | Serve the optional HTTP API locally / from the image (port 8000) |
| `bench` | Batch-pricing benchmark: reference vs optimised, parity, latency, memory |
| `bench-check` | Timing check (`pytest -m performance`); machine-dependent, so not part of `check` |
| `docker-build` / `docker-run` | Build the image / evaluate the sample inside it |
| `run` | `docker-build` + `docker-run` (the one command) |

## Reproducibility

- Python is constrained to `>=3.12,<3.13`. The image uses `python:3.12.12-slim-bookworm` pinned by digest.
- All dependencies are pinned exactly in `pyproject.toml` and locked with hashes in `uv.lock`.
  Docker installs with `uv sync --frozen`, which fails instead of re-resolving.
- The project runs from `src/` through an explicit import path (no build backend), so every
  installed package is covered by the lockfile.
- The engine, application layer and CLI use only the standard library. The only runtime
  dependencies are `fastapi`, `pydantic` and `uvicorn`, for the optional HTTP API. The dev tools
  are pytest, hypothesis, ruff, mypy and httpx2 (FastAPI's test client).

## Evaluation CLI (`validate`, `evaluate`)

```bash
PYTHONPATH=src uv run --frozen python -m cli.main evaluate INPUT.json [--output RESULT.json]
    [--bond ID ...] [--no-cash-flows] [--quiet]
PYTHONPATH=src uv run --frozen python -m cli.main validate INPUT.json [--output RESULT.json]
    [--bond ID ...] [--quiet]
```

- `evaluate` validates the input, builds the snapshot and calendars, prices every valid item with
  `price_batch` (so each price is exactly what `price_bond` gives), then runs the optional demand
  analysis. `validate` does everything before pricing and prices nothing.
- `--bond ID` (repeatable) keeps only those bonds; input order and input indices are kept.
  `--no-cash-flows` leaves out the valued cash flows of each price. `--output` writes the JSON to
  a file (written to a temporary file, then renamed) and leaves stdout empty.
- **stdout carries only the JSON document. stderr carries every message for people**: a one-line
  summary, then one line per failed item or demand analysis (`--quiet` suppresses both; errors
  that make the file unusable are always shown).

### Exit codes

| Code | Meaning |
|---:|---|
| 0 | Every item priced (`validate`: every item valid) and every requested demand analysis succeeded |
| 1 | Completed with item or demand failures; the full JSON result is still written |
| 2 | Command-line usage error, including `--bond` naming a bond not in the input and an `--output` file that cannot be written |
| 3 | The input file cannot be used: unreadable, not strict JSON, or invalid as a whole. A JSON document with status `invalid_input` is still written |
| 4 | Internal error (a bug, not an input problem): traceback on stderr, no JSON |

### Input: `bondforge-evaluation/1`

One UTF-8 JSON object (no byte-order mark). `data/sample/evaluation.json` is a complete example.

```json
{
  "schema_version": "bondforge-evaluation/1",
  "description": "optional free text",
  "market_data": {"max_observation_age_days": 5, "snapshot": {"...": "a schema v2 snapshot"}},
  "calendars": [{"calendar_id": "WEEKENDS_ONLY", "weekend_days": ["SATURDAY", "SUNDAY"],
                 "holidays": [], "valid_from": "2000-01-01", "valid_until": "2100-12-31"}],
  "items": [{
    "term_sheet": {"bond_id": "...", "...": "the term-sheet format above"},
    "pricing": {"curve_id": "INR-DF-SYNTH", "settlement_date": "2024-01-15",
                "stub": "SHORT_INITIAL", "end_of_month": true},
    "demand": {"price_basis": "CLEAN_PRICE_PER_100", "quantity_unit": "FACE_AMOUNT",
               "observations": [{"price": "86.50", "quantity": "26000000",
                                 "observation_date": "2024-01-10", "source": "SYNTHETIC",
                                 "provenance": "ASSUMED"}],
               "model": {"type": "LINEAR", "intercept": "60000000", "slope": "400000"},
               "scenarios": {"price_changes": ["-0.02", "0.01"]}}
  }]
}
```

- `snapshot` is exactly the schema v2 snapshot that `parse_snapshot` accepts (a supplied
  fingerprint is checked against the content). `max_observation_age_days` is required: an
  integer, or `null` to disable the staleness check explicitly.
- Calendars: every key is required (`weekend_days` and `holidays` may be empty lists). Calendar
  ids must be unique.
- `pricing`: `curve_id` and `settlement_date` are required; there is no default settlement date.
  `stub` (a `StubConvention` name) and `end_of_month` are passed to the schedule generator only
  when given, so a schedule that needs either decision still fails with a clear message.
- `demand` is optional. `price_basis` and `quantity_unit` are required and apply to every
  observation and to the model. At least one of `observations` (2 or more) and `model` is
  required; `scenarios` needs `model`. The instrument is the item's bond.
- **Numbers:** decimal values are JSON strings (`"0.075"`). A JSON number with a fraction or an
  exponent, `NaN` and `Infinity` are rejected, because decoding them would go through binary
  floating point. Integers may be bare where the engine accepts integers. Duplicate keys and
  unknown keys are rejected everywhere.

**Whole-document errors** (exit 3, nothing priced): unreadable or non-strict JSON, wrong
`schema_version`, wrong structure, invalid market data or calendars, no items, or duplicate bond
ids. **Item errors** fail one item only, labelled with a stage:

| Stage | Cause | Effect |
|---|---|---|
| `term_sheet` | the term sheet is invalid or unsupported | item not priced |
| `pricing_input` | the `pricing` block is invalid | item not priced |
| `pricing` | the engine rejects the pricing (missing curve, settlement rules, schedule decision, ...) | item not priced |
| `demand_input` | the `demand` block is invalid | the price is kept; demand `failed` |
| `demand` | the engine rejects the analysis (e.g. linear demand gives a non-positive quantity) | the price is kept; demand `failed` |

An item reports the first pricing-side stage that failed. Demand inputs are checked whenever the
term sheet is valid, and analysed only for priced items.

### Output: `bondforge-result/1`

```json
{
  "schema_version": "bondforge-result/1", "command": "evaluate",
  "input_schema_version": "bondforge-evaluation/1", "input_sha256": "<sha256 of the input bytes>",
  "status": "ok | partial | invalid_input",
  "options": {"bonds": null, "cash_flows": true},
  "decimal_policy": {"...": "the active Decimal policy"},
  "snapshot": {"snapshot_id": "...", "fingerprint": "sha256:...", "valuation_date": "..."},
  "summary": {"items": 8, "priced": 8, "failed": 0, "demand_requested": 3,
              "demand_succeeded": 3, "demand_failed": 0, "demand_not_run_pricing_failed": 0},
  "items": [{"index": 0, "bond_id": "...", "status": "priced | failed",
             "price": {"currency": "INR", "curve_id": "...", "valuation_date": "...",
                       "settlement_date": "...", "settlement_discount_factor": "1",
                       "amounts": {"dirty_price": "...", "accrued_interest": "...", "clean_price": "..."},
                       "per_100_face": {"dirty_price": "...", "accrued_interest": "...", "clean_price": "..."},
                       "cash_flows": [{"sequence": 1, "type": "COUPON", "payment_date": "...",
                                       "amount": "...", "discount_factor": "...", "present_value": "..."}]},
             "failure": null,
             "demand": {"status": "ok | failed | not_run", "...": "see below"}}]
}
```

- `amounts` are in the bond's currency; `per_100_face` is per 100 of face value. Both satisfy
  `clean = dirty - accrued` exactly. `status` is `ok` when every item is priced and no requested
  demand analysis failed, otherwise `partial`; every item is always reported.
- **Every Decimal is a JSON string** in the project's canonical text (`canonical_decimal`: full
  precision, unrounded, no trailing zeros, `"0"` for zero). No authoritative value is ever a JSON
  float. No rounding or currency precision is applied, because the challenge does not define one.
- **Deterministic:** no timestamps, host names or paths; fixed key order. The same input gives
  byte-identical output (tested across processes and hash seeds).
- A failure is `{"stage", "error_type", "message", "issues": [{"field", "message"}]}`.
- `validate` writes the same header with `"command": "validate"`, status `valid` or
  `invalid_items`, and per item `status` `valid` / `invalid` with a separate demand status.
- An unusable file gives `{..., "status": "invalid_input", "errors": [{"field", "message"}]}`.

### Demand results and provenance

Demand is optional and separate from pricing. It never changes or removes a price.

| Demand `status` | When |
|---|---|
| `not_run`, reason `not_requested` | the item has no `demand` block (the bond is priced normally) |
| `not_run`, reason `pricing_failed` | the item could not be priced |
| `failed` | the demand inputs are invalid or the engine rejected the analysis (the price is kept) |
| `ok` | `arc_elasticities`, `model` and `scenarios` (each empty or `null` when not requested) |

Every label is the engine's, copied unchanged:

- **Observations** keep their supplied label, `OBSERVED` or `ASSUMED` (nothing else is accepted).
- **Arc elasticity** for each consecutive pair, in input order, is `OBSERVED` only when both
  observations are `OBSERVED`, otherwise `ASSUMED`.
- **Model parameters** are `ASSUMED`. The model is evaluated at the engine's clean price per 100
  face; that point is `MODEL_ESTIMATED`.
- **Scenarios** (relative price changes around that price) are `SCENARIO`.

Demand elasticity is not duration or convexity; neither is computed.

### Sample data, generated data and the regression fixture

- `data/sample/evaluation.json` and `data/sample/with_failures.json` are **synthetic**: the
  curves, calendars (including the `SYNTH_HOLIDAYS` dates), bonds and demand inputs are invented
  for illustration, and all demand inputs are labelled `ASSUMED`.
- `scripts/generate_sample_data.py --items N [--invalid-every K] [--demand-every K] -o FILE`
  writes deterministic synthetic inputs of any size from the Phase 8 workload, for out-of-sample
  and stress runs.
- `tests/regression/expected/sample_evaluation.json` is the reviewed output for the sample. It
  was accepted only after `tests/integration/test_sample_evaluation.py` verified every value
  against the Phase 2-8 public APIs and hand calculations. To make an intentional change,
  regenerate it and review the diff line by line before committing:

  ```bash
  PYTHONPATH=src uv run --frozen python -m cli.main evaluate data/sample/evaluation.json \
      --quiet --output tests/regression/expected/sample_evaluation.json
  git diff tests/regression/expected/sample_evaluation.json
  ```

## HTTP API (optional)

A thin FastAPI layer over the same use case as the CLI (`src/application/workflow.py`). It is
not part of `make run` and is never needed to evaluate the engine.

```bash
make api          # local:  http://127.0.0.1:8000   (docs at /docs, schema at /openapi.json)
make docker-api   # image:  http://127.0.0.1:8000
curl -s -X POST -H 'Content-Type: application/json' --data-binary @data/sample/evaluation.json \
     'http://127.0.0.1:8000/api/v1/evaluate?cash_flows=false'
```

| Route | Same as | Query parameters |
|---|---|---|
| `GET /health` | `health` | none |
| `POST /api/v1/validate` | `validate` | `bond` (repeatable) |
| `POST /api/v1/evaluate` | `evaluate` | `bond` (repeatable), `cash_flows=true\|false` |

- **The response body equals the CLI's stdout byte for byte** for the same input and options
  (tested on the sample, the failures sample and generated inputs).
- **The request body is read as raw bytes** and decoded by the CLI's strict reader, never by
  FastAPI or Pydantic, so decimals stay strings and JSON floats, NaN and duplicate keys are
  rejected. Unknown or repeated query parameters and values other than `true`/`false` are
  rejected too.

| Status | When | Body |
|---:|---|---|
| 200 | the run completed: `ok`, `partial`, `valid` or `invalid_items` (CLI exit 0 or 1) | the result document |
| 400 | the input document is unusable (CLI exit 3) | the `invalid_input` document |
| 413 | body over 10 MiB (checked while streaming, with or without `Content-Length`) | error document |
| 415 | content type is not `application/json` | error document |
| 422 | bad query parameter, including a `bond` not in the input (CLI exit 2) | error document |
| 404 / 405 | unknown route / method | error document |
| 500 | internal error (CLI exit 4); the traceback is logged, never returned | error document |
| 503 | `/health` only: a self-check failed (CLI `health` exit 1) | the health report |

- An error document is `{"schema_version": "bondforge-error/1", "status": "error",
  "errors": [{"field", "message"}]}`.
- **`X-Request-ID`** is on every response: a supplied value matching `[A-Za-z0-9._-]{1,64}` is
  echoed, otherwise a UUID4 is generated. It is never written into a body. Each request logs one
  line (`bondforge.api` logger, stderr) with the id, method, path, status and duration; bodies
  are never logged.
- **Limits:** no authentication (a local evaluation service; `make api` binds to 127.0.0.1).
  Pricing runs in a worker thread so `/health` stays responsive, but it is CPU-bound Python, so
  parallel requests do not make pricing faster.

## Architecture (current)

```
src/
  engine/                  financial engine: independent of HTTP, UI and databases
    common/
      precision.py         central Decimal policy                          [implemented]
      exceptions.py        structured error hierarchy                      [implemented]
      validation.py        shared field checks and input parsing helpers   [implemented]
    bonds/
      conventions.py       instrument / convention identifiers (no maths)  [implemented]
      models.py            immutable, validated TermSheet and Bond          [implemented]
      term_sheets.py       parse untrusted input into a Bond                [implemented]
    market_data/
      models.py            quotes, reference rates, tenors, units           [implemented]
      curves.py            yield curves (no interpolation or discounting)   [implemented]
      validation.py        checks across a whole snapshot                   [implemented]
      snapshots.py         immutable, fingerprinted MarketDataSnapshot      [implemented]
    schedules/
      day_count.py         year fractions (ACT/365F, ACT/360, 30/360 x2, ACT/ACT ICMA) [implemented]
      calendars.py         explicit business calendars, adjustment, parse_calendar [implemented]
      generator.py         coupon schedule generation                       [implemented]
    cashflows/
      models.py            immutable cash flows and currency-safe totals    [implemented]
      generator.py         coupon and redemption amounts                    [implemented]
      accruals.py          accrued interest and the settlement boundary     [implemented]
    pricing/
      discounting.py       discount factors from snapshot curves            [implemented]
      valuation.py         dirty, accrued and clean prices                  [implemented]
      yield_solver.py                                                       empty, later phase
    demand/
      models.py            observations, provenance labels, classification  [implemented]
      elasticity.py        midpoint arc elasticity                          [implemented]
      demand_curve.py      linear and constant-elasticity demand models     [implemented]
      scenarios.py         price-scenario analysis                          [implemented]
      linking.py           clean price per 100 from a pricing result        [implemented]
      parsing.py           demand observations / models / scenario changes from input [implemented]
    batch/
      pricing.py           batch pricing against one snapshot               [implemented]
  application/             the evaluation workflow (no financial formulas)  [implemented]
    evaluation_schema.py   input document: strict JSON, structure, item stages
    market_data_service.py snapshot (with explicit staleness limit) and calendars
    demand_service.py      optional demand inputs and analysis (Phase 7 functions only)
    pricing_service.py     price_batch, then demand; outcomes in input order
    result_json.py         versioned, deterministic JSON result documents
    errors.py              whole-document input error
    workflow.py            validate / evaluate use case shared by the CLI and the API
    health.py              health report shared by the CLI and the API
  cli/main.py              `health`, `validate`, `evaluate`; exit codes      [implemented]
  api/                     optional FastAPI layer (thin adapter, no formulas) [implemented]
    main.py                routes, request ids, limits, status codes, error documents
    schemas.py             Pydantic models documenting the responses (OpenAPI)
  frontend/                                                                empty, later phase
data/sample/
  evaluation.json          synthetic sample used by `make run`
  with_failures.json       synthetic sample with one designed failure per stage (tests)
tests/unit/
  test_precision.py        Decimal policy (unit + property-based)
  test_exceptions.py       error serialisation: copy / deepcopy / pickle
  test_bond_models.py      direct model construction and invariants
  test_term_sheets.py      parsing untrusted term-sheet input
  test_cli_health.py       health command
  test_market_data_models.py  quotes, rates, tenors, units, timestamps
  test_curves.py           yield-curve validation
  test_snapshots.py        snapshots, fingerprint, round trips, consistency
  test_day_count.py        day-count fractions (hand-counted known answers + properties)
  test_calendars.py        calendars and business-day conventions
  test_schedules.py        schedule generation, stubs, end of month, adjustment, properties
  test_cashflows.py        coupons, redemption, generation, model checks, aggregation
  test_accrued_interest.py accrued interest, settlement boundary, properties
  test_discounting.py      discount factors, compounding, interpolation, rejected curves
  test_pricing.py          prices, settlement, market-data errors, invariants
  test_elasticity.py       arc elasticity, observations, provenance, classification
  test_demand_curve.py     linear and constant-elasticity models
  test_demand_scenarios.py price scenarios, link to pricing, module independence
  test_batch_pricing.py    batch contract, failures, order, exact parity with price_bond
  test_parse_calendar.py   calendar input parsing
  test_demand_parsing.py   demand input parsing
  test_evaluation_schema.py  strict JSON, whole-document errors, item stages, --bond selection
  test_result_json.py      Decimal text, provenance, demand independence, determinism
tests/api/
  test_api.py              byte parity with the CLI, strict input, status codes, request ids
tests/integration/
  test_cli.py              exit codes, JSON-only stdout, --output, --bond, hash-seed determinism
  test_sample_evaluation.py  sample verified against Phase 2-8 APIs and hand calculations
  test_out_of_sample.py    1,000 generated items equal price_batch; designed failure stages
tests/adversarial/
  test_cli_inputs.py       hostile inputs: always JSON and exit 1 or 3, never a crash or float
tests/regression/
  test_sample_regression.py  byte-for-byte check against expected/sample_evaluation.json
tests/performance/
  workloads.py             deterministic synthetic workloads (tests and benchmarks)
  test_batch_guards.py     curve converted once per batch, schedule once per item
  test_batch_timing.py     batch >= 2x reference (marker `performance`, `make bench-check`)
scripts/
  run_benchmarks.py        the benchmark behind `make bench`
  generate_sample_data.py  deterministic synthetic evaluation inputs of any size
benchmarks/
  results.json             the measured results quoted below
```

### Exceptions (`src/engine/common/exceptions.py`)

| Exception | Raised when |
|-----------|-------------|
| `BondForgeError` | Base class for every deliberate engine error |
| `NumericPolicyError` | A number violates the precision policy, or decimal arithmetic faults. Has `.field` and `.reason`. |
| `TermSheetValidationError` | A term sheet is malformed or inconsistent. `.issues` lists every `ValidationIssue(field, message)` found. |
| `UnsupportedInstrumentError` | Subclass of the above: the instrument type or feature is recognised but not supported |
| `MarketDataValidationError` | A quote, rate, curve or snapshot is malformed or inconsistent. `.issues` lists every problem. |
| `MissingMarketDataError` | A snapshot lookup found nothing. Has `.kind` and `.key`. Missing data is never substituted. |
| `DayCountError` | Invalid day-count input: reversed dates, wrong types, or missing ACT/ACT ICMA frequency or reference periods. |
| `CalendarError` | An invalid calendar, or a question about a weekday outside the calendar's declared coverage. |
| `ScheduleError` | A schedule cannot be generated without guessing (stub or end-of-month rule needed), or the result would be invalid. |
| `CashFlowError` | Cash flows cannot be built or summed: a schedule made for other terms, an invalid record, or mixed currencies. |
| `PricingError` | Pricing inputs are invalid: a curve in another currency, an unusable curve (ICMA time axis, nodes at the same curve time, SIMPLE rate with 1 + rt <= 0), or a date before the valuation date. |
| `DemandError` | Demand inputs are invalid: a non-positive price or quantity, equal prices (elasticity undefined), mixed instruments, price bases or quantity units, a model quantity that is not positive, or invalid scenario changes. |
| `SettlementError` | A settlement date outside the bond's life or before the valuation date, or one whose coupon entitlement is undefined. |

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
- Bond and market-data models apply the **same** policy whether they are built directly or through the parser.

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
| `business_day_convention` | yes | `UNADJUSTED`, `FOLLOWING`, `MODIFIED_FOLLOWING`, `PRECEDING` or `MODIFIED_PRECEDING` |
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

### Conventions behind the identifiers

Day-count, business-day and calendar values in a term sheet are validated identifiers. Their
calculations live in `src/engine/schedules/` (see below). A calendar identifier is resolved when a
schedule is generated: the caller supplies the `BusinessCalendar`, and its `calendar_id` must match.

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

## Market data (`src/engine/market_data/`)

Market data enters pricing only through an explicit, immutable `MarketDataSnapshot`.
`engine.market_data.parse_snapshot(mapping, max_observation_age_days=...)` builds one from
untrusted input; `snapshot.to_dict()` turns it back into JSON-ready data.

### What a snapshot holds

| Item | Key | Rules |
|------|-----|-------|
| `MarketQuote` | instrument id + quote type | `CLEAN_PRICE` / `DIRTY_PRICE` must be > 0 and in `PERCENT_OF_PAR`, with no compounding or day count. `YIELD_TO_MATURITY` needs a rate unit (`DECIMAL_FRACTION`, `PERCENT` or `BASIS_POINTS`), compounding and day count, and must be above -100%. |
| `RateObservation` | rate id + tenor (`1D`, `2W`, `3M`, `10Y`) | Rate unit, compounding and day count are required, never assumed. `12M` and `1Y` are different tenors. |
| `YieldCurve` | curve id | Nodes keyed by maturity **date**, stored sorted, each strictly after the valuation date; at least one node. Zero-rate curves need a unit and compounding; discount-factor curves must omit both. Discount factors must be > 0 (they may exceed 1). |

Every item also carries a currency (ISO 4217 format), an observation date and a source;
quotes and rates may carry an `observed_at` timestamp with an explicit offset.

### Snapshot validation

- Duplicate and conflicting entries are both rejected. When two sources disagree, nothing is chosen silently.
- An observation dated after the valuation date (look-ahead) is rejected.
- Staleness is checked only against the limit the caller passes. There is no default; `None` disables the check explicitly.
- An `observed_at` after the snapshot's `created_at` is rejected.
- Every curve must have the snapshot's valuation date.
- All quotes for one instrument must share a currency. All tenors of one reference rate must share
  currency, compounding and day count. Different instruments may use different currencies.
- Numbers must be strings or integers (floats are rejected); identifiers and units are kept exactly as given.

### Fingerprint

`snapshot.fingerprint` is `sha256:<hex>` over canonical JSON (sorted keys, no whitespace) of the
market-data content: every observation field and the valuation date. Decimals are written in
normalised plain notation (`100.00` and `1E+2` both become `100`; `-0` becomes `0`) and timestamps in
UTC, so equal content always gives the same fingerprint, in any input order and in any process.
`parse_snapshot` checks a supplied fingerprint against the content and rejects a mismatch.

The fingerprint deliberately excludes `snapshot_id`, `created_at` and the staleness limit. It
verifies content, not metadata, and it is a checksum, not a signature.

**Schema version and compatibility.** The fingerprint input includes the schema id
`bondforge.market-data-snapshot/v2`, so a change to the canonical encoding always changes the
version and the hash. v2 replaced v1's scientific decimal text (`1E+2`) with plain notation
(`100`) and maps `-0` to `0`. Consequences:

- Fingerprints are not comparable across versions: the same market data has a different v1 and v2 fingerprint.
- `parse_snapshot` rejects a snapshot that declares any other schema (including v1) instead of
  reinterpreting it. A stored v1 snapshot must be re-created from its source data, which yields a v2 fingerprint.
- A snapshot without a `schema` key is parsed under the current schema.
- No v1 snapshots were ever persisted by this project, so nothing existing is invalidated.

### Open market-data decisions

- **Valuation cutoff instant:** look-ahead is checked on the observation *date* only. Turning a
  valuation date into a cutoff instant needs a market timezone or close-time policy that the
  challenge does not define, so none is assumed yet.
- Source priority for conflicting quotes, the default staleness limit, curve interpolation and
  extrapolation, and tenor-to-date conversion are decided in later phases.

## Day counts, calendars and schedules (`src/engine/schedules/`)

### Day-count conventions (`year_fraction`)

Each fraction is computed exactly with integers (`fractions.Fraction`, no float) and converted
to `Decimal` once: 34 significant digits, ROUND_HALF_EVEN. `start == end` gives 0; `end < start`
is rejected. There is no default convention.
Only `ACT_ACT_ICMA` uses `frequency` and `reference_periods`; every other convention depends on
the two dates alone and ignores them if they are passed (tested).

| Convention | Formula | Notes |
|------------|---------|-------|
| `ACT_365_FIXED` | actual days / 365 | Denominator stays 365 in leap years (a leap year gives 366/365). |
| `ACT_360` | actual days / 360 | |
| `THIRTY_360_BOND_BASIS` | [360(Y2-Y1) + 30(M2-M1) + (D2-D1)] / 360 | ISDA 2006 s4.16(f): D1 = 31 becomes 30; D2 = 31 becomes 30 only if D1 is 30 or 31. No February rule. |
| `THIRTY_E_360` | same formula | ISDA 2006 s4.16(g): any 31 becomes 30. No February rule. |
| `ACT_ACT_ICMA` | sum of days(part) / (F x days(reference period)) | ICMA Rule 251. Needs the coupon frequency F and explicit reference periods. A long stub is split at reference-period boundaries. No ACT/365 or ACT/366 approximation. |

The two 30/360 variants differ, for example 2008-02-29 to 2008-08-31: Bond Basis 182 days, 30E/360 181.

### Business calendars (`BusinessCalendar`)

A calendar is built entirely from explicit inputs; no country's holidays are built in or downloaded.

- `weekend_days`: required set of `Weekday` values (may be empty, may not be all seven).
- `holidays`: explicit dates, stored as an immutable set (order and duplicates do not matter).
- `valid_from` / `valid_until`: the range for which the holiday list is complete. Asking whether a
  weekday outside this range is a business day raises `CalendarError`; weekends are known everywhere.

| Convention | Rule |
|------------|------|
| `UNADJUSTED` | keep the date (needs no calendar coverage) |
| `FOLLOWING` | first business day on or after |
| `MODIFIED_FOLLOWING` | following, unless that leaves the month, then preceding |
| `PRECEDING` | last business day on or before |
| `MODIFIED_PRECEDING` | preceding, unless that leaves the month, then following |

### Coupon schedules (`generate_schedule(bond, calendar, *, stub=None, end_of_month=None)`)

- Each period has its number, **unadjusted** accrual start and end (the contractual dates, never
  overwritten), the **adjusted** payment date, a period type (regular or stub), and the reference
  periods ACT/ACT ICMA needs.
- Dates are rolled from one anchor (`anchor +/- k x 12/frequency` months), so there is no drift;
  a day missing from a month becomes its last day (31 Jan + 1 month = 29 Feb 2024).
- Stubs: `SHORT_INITIAL` / `LONG_INITIAL` roll back from maturity, `SHORT_FINAL` / `LONG_FINAL`
  roll forward from issue. A long stub merges the remainder into the adjacent regular period.
- End-of-month: `True` puts every date on a month end when the anchor is a month end; `False`
  keeps the anchor's day number.
- **No guessing.** The term sheet does not yet carry a stub rule or an end-of-month flag, so they
  are arguments. Without `stub`, the dates must form whole regular periods; without
  `end_of_month`, both settings are tried. If a missing choice would change the schedule,
  `ScheduleError` names the argument that is needed.
- Payment dates must strictly increase. If business-day adjustment makes two payments coincide
  (for example a one-day stub over a weekend), the schedule is rejected rather than merged.
- Zero-coupon bonds have no coupon periods, only the adjusted redemption date.
- Coupon amounts, accrued interest and prices are not calculated here.

## Cash flows and accrued interest (`src/engine/cashflows/`)

Three quantities are kept apart: the **day-count fraction** (a property of two dates, see
above), the **contractual coupon amount** (what a period pays) and **accrued interest** (what has
been earned by settlement).

### Cash flows (`generate_cash_flows(bond, schedule)`)

The schedule from `generate_schedule` is passed in, so it is built once and reused.

| Payment | Amount | Dates |
|---------|--------|-------|
| Regular coupon | `principal x coupon_rate / frequency` | contractual coupon date and accrual period from the schedule; adjusted payment date |
| Stub coupon | `principal x coupon_rate x DCF(accrual_start, accrual_end)` | as above |
| Redemption | `principal x redemption_percent / 100` | contractual maturity; adjusted redemption payment date |

- A regular coupon does not change when its day-count fraction differs from `1/frequency`
  (a 30/360 Bond Basis half-year of 179 days still pays exactly half the annual coupon).
- A stub uses the bond's day count. Under ACT/ACT ICMA the fraction uses the schedule's
  reference periods, so a long stub adds up its notional periods.
- Zero-coupon bonds have the redemption only; no zero-valued coupons are created.
- Each `CashFlow` keeps its contractual date (and, for coupons, the unadjusted accrual period)
  next to its adjusted `payment_date`, plus bond id, currency, sequence, coupon rate, day count and
  period number/type. Flows are ordered by payment date, then coupon before redemption. The final
  coupon and the redemption may share a payment date as two separate records.
- A schedule generated for other terms (bond id, dates, frequency, business-day convention or
  calendar) is rejected.

### Accrued interest (`accrued_interest(bond, schedule, settlement_date, *, valuation_date=None)`)

```
accrued = principal x coupon_rate x DCF(accrual_start, settlement_date)
```

- `accrual_start` is the **unadjusted** start of the contractual period containing the
  settlement date. Adjusted payment dates never move it.
- The same formula is used for regular and stub periods. Under ACT/ACT ICMA (with reference
  periods) a regular period accrues `coupon x elapsed days / period days`. Under the other
  conventions accrual follows the day count, so just before a coupon date it can differ slightly
  from the fixed coupon (for example 178/360 against 1/2 in a 179-day Bond Basis half-year).
- Zero-coupon bonds report zero accrued interest. **This is a current limitation, not a general
  convention:** the engine has no accretion model (for example original-issue-discount
  accretion), so it neither accretes nor invents one.
- The returned `AccruedInterest` is validated when built: a coupon-bond result needs every period
  field and a settlement date inside its accrual period; a zero-coupon result has no period
  fields and zero amounts; amount and year fraction are both zero or both positive.

Settlement rules:

- It must satisfy `issue_date <= settlement_date < maturity_date`, and not be before
  `valuation_date` if one is given. Settlement on the issue date accrues zero.
- **Policy boundary.** There is no coupon-entitlement convention yet (no ex-coupon or record
  dates, and no rule for settling on a payment date). When settlement falls on or between a
  coupon's contractual date and its adjusted payment date (both included), the engine raises
  `SettlementError` instead of deciding who receives the coupon. This includes settling on any
  coupon date. The interval does not depend on which date comes first:

  | Business-day convention | Example coupon date | Payment | Rejected settlement dates |
  |-------------------------|---------------------|---------|---------------------------|
  | `UNADJUSTED` | Sat 2024-06-15 | 2024-06-15 | 2024-06-15 |
  | `FOLLOWING` / `MODIFIED_FOLLOWING` | Sat 2024-06-15 | Mon 2024-06-17 | 2024-06-15 to 2024-06-17 |
  | `PRECEDING` / `MODIFIED_PRECEDING` | Sat 2024-06-15 | Fri 2024-06-14 | 2024-06-14 to 2024-06-15 |
  | `MODIFIED_FOLLOWING` at month end | Sat 2024-08-31 | Fri 2024-08-30 | 2024-08-30 to 2024-08-31 |
  | `MODIFIED_PRECEDING` at month start | Sat 2024-06-01 | Mon 2024-06-03 | 2024-06-01 to 2024-06-03 |

  Outside these dates the contractual period applies. At maturity the two rules combine:
  settlement on or after contractual maturity is always rejected, including the days before a
  redemption paid later; and a redemption paid before maturity rejects settlement from its
  payment date onward.

### Precision and totals

- Amounts are positive `Decimal` values at 34 significant digits, computed with one division.
  They are **not** rounded to currency units: no such rule is defined, so rounding is left to
  presentation (`round_for_output`, which requires explicit places and mode).
- A result outside the decimal range raises `NumericPolicyError`; nothing is clamped.
- `Decimal` keeps the exponent produced by the arithmetic, so equal values can print differently
  (a coupon of `3.50`, a redemption of `100`). They are equal and hash equally. Anything that
  serialises, compares as text or fingerprints these amounts must use one canonical form. The
  snapshot code already has one (`canonical_decimal`: normalised, plain notation). Calculations
  never change precision to tidy the display.
- `aggregate(flows)` gives coupon, redemption and total amounts; `amounts_by_payment_date(flows)`
  sums per date without merging records. Flows from several bonds may be summed if they share a
  currency; different currencies are rejected (there is no conversion). An empty collection gives
  zero totals and no currency.

### Open decisions and limitations

- **Term-sheet fields for stubs and end-of-month.** The smallest compatible extension would be two
  optional term-sheet keys, `stub` and `end_of_month`, passed to the generator. Not added yet.
- **Explicit first and last coupon dates** are not supported unless separately approved; stubs
  are defined only by direction and length (short or long).
- **No minimum stub length.** None is introduced: very short stubs are kept, or rejected when
  adjustment makes two payments coincide. They are never merged silently.
- **Payment collisions** stay rejected.
- **Redemption after maturity.** Business-day adjustment can move the redemption payment date
  after the contractual maturity date (for example under `FOLLOWING`). The accrual period still
  ends on the contractual maturity date.
- **Ex-coupon and record dates** are not modelled.
- **Coupon entitlement around payment dates.** No settlement convention decides whether the
  buyer receives a coupon when settlement falls on or between its contractual date and its
  payment date, so accrued interest raises `SettlementError` there (see below).
- **Calendar data** for any real market is not included; calendars must be supplied as input.
- **Demand elasticity** (a later phase) is a separate concept from duration or convexity
  (price sensitivity to yield) and will not be derived from them.

## Pricing (`src/engine/pricing/`)

`price_bond(bond, schedule, snapshot, *, curve_id, settlement_date)` prices a bond from a curve
in a market-data snapshot. Only curve-based pricing exists; pricing from a yield is not
implemented.

### Discount factors (`DiscountCurve.from_yield_curve(curve)`)

- **Time** is the curve's own day-count year fraction from its valuation date. ACT/ACT ICMA is
  rejected as a curve time measure (it needs coupon reference periods).
- **Zero-rate nodes** become discount factors by their declared compounding. The rate is first
  converted exactly from its unit (decimal fraction, percent or basis points):

  | Compounding | Discount factor |
  |-------------|-----------------|
  | `SIMPLE` | `1 / (1 + r t)` (rejected if `1 + r t <= 0`) |
  | `ANNUAL`, `SEMI_ANNUAL`, `QUARTERLY`, `MONTHLY` | `(1 + r/m)^(-m t)`, m = 1, 2, 4, 12 |
  | `CONTINUOUS` | `exp(-r t)` |

  Discount-factor nodes are used as given; values above 1 (negative rates) are allowed.
- **Interpolation is log-linear on discount factors:** `ln DF` is linear in time between nodes
  (a constant forward rate per segment), starting from `DF = 1` on the valuation date. On a node
  date the node's own value is returned.
- **No extrapolation:** a payment after the last node raises `MissingMarketDataError`. Curves
  whose nodes do not increase in curve time (possible under 30/360) are rejected.

### Prices

```
DF_i     = DF(payment_i) / DF(settlement)        for every flow paid after settlement
PV_i     = amount_i x DF_i
dirty    = sum(PV_i)
clean    = dirty - accrued                       (accrued interest from Phase 5)
x_per_100 = x x 100 / principal                  (dirty, accrued; clean = dirty - accrued per 100)
```

- The dirty price is the amount paid on the settlement date: values are moved from the curve's
  valuation date to settlement. When settlement is the valuation date, `DF(settlement) = 1`.
- Settlement follows every Phase 5 rule unchanged: on or after issue, before maturity, not
  before the snapshot valuation date, and not on or between a coupon's contractual and payment
  dates. Each flow is discounted at its **adjusted** payment date.
- The curve is named explicitly and must be in the bond's currency.
- `DiscountCurve` and `CashFlowValuation` validate direct construction too (positive and
  increasing node times, `ln` consistent with each node, `PV = amount x DF`).
- `BondPrice` holds both units, the settlement discount factor, the value of each future cash
  flow and the snapshot id and fingerprint used. It checks on construction that the present
  values add up to the dirty price and that `clean = dirty - accrued` in both units.
- Zero-coupon bonds: the dirty price is the discounted redemption; clean equals dirty because
  accrued interest is zero (the current no-accretion limitation, see above).
- Nothing is rounded to currency units. `ln`, `exp` and fractional powers use the shared
  34-digit context and are deterministic; a value outside the decimal range raises
  `NumericPolicyError`.

### Pricing limitations

- No yield-based pricing, yield solver, duration or convexity.
- No interpolation choice other than log-linear on discount factors, and no extrapolation.
- No curve built from instruments (bootstrapping); curves are taken from the snapshot as given.
- Settlement on coupon dates stays unsupported until a coupon-entitlement convention is
  approved, so bonds cannot be priced for settlement on those dates.

## Price elasticity of demand (`src/engine/demand/`)

Price elasticity of demand measures how the **quantity of a bond that investors demand**
responds to the bond's price: `e = (dQ/Q) / (dP/P)`. It is an economic measure of demand. It
is not duration or convexity, which measure how the bond's *price* responds to its *yield*.
The demand package neither computes nor uses those, and pricing does not import it.

The assignment gives no demand data and no demand formula. The engine therefore does not infer
market demand: every input is supplied by the caller, and every output says where it came from.

### Conventions

- **Price basis:** clean price per 100 face (`PriceBasis.CLEAN_PRICE_PER_100`), stated on every
  observation and model. Different bases, quantity units or instruments are never combined.
  `demand_price(bond_price, basis)` takes the clean price per 100 from a pricing result.
- **Sign:** elasticity keeps its sign. Downward-sloping demand gives a negative value; a positive
  value is accepted and flagged `upward_sloping`.
- **Classification** uses the exact absolute value: `|e| > 1` elastic, `|e| = 1` unit elastic,
  `|e| < 1` inelastic (no tolerance).
- **Provenance labels:**

  | Label | Meaning |
  |-------|---------|
  | `OBSERVED` | supplied market demand observations |
  | `ASSUMED` | supplied assumptions: synthetic data and every model parameter |
  | `MODEL_ESTIMATED` | a demand model evaluated at a price |
  | `SCENARIO` | a model evaluated over hypothetical price changes |

  An observation may only be `OBSERVED` or `ASSUMED`. An arc elasticity is `OBSERVED` only when
  both of its observations are; otherwise `ASSUMED`. Scenario values are always `SCENARIO`.

### Formulas

| What | Formula |
|------|---------|
| Midpoint arc elasticity (`arc_elasticity`) | `((Q2 - Q1)(P1 + P2)) / ((P2 - P1)(Q1 + Q2))`, the same in either point order; equal prices are rejected |
| Linear demand (`LinearDemand`) | `Q = a - bP`, point elasticity `-bP / Q` |
| Constant elasticity (`ConstantElasticityDemand`) | `Q = A P^e`, point elasticity `e` at every price |
| Scenario (`price_scenarios`) | `P_i = P_0 (1 + c_i)`, with `Q(P_i)`, `(Q(P_i) - Q(P_0)) / Q(P_0)` and the point elasticity |

- Prices and observed quantities must be strictly positive.
- Linear demand allows either sign of `a` and `b`, but `Q` must be strictly positive at every
  price evaluated. A zero or negative quantity raises `DemandError`; it is never clamped. A
  scenario run reports every offending price change at once.
- Constant elasticity needs scale `A > 0`; `e` may be any sign.
- Model parameters are supplied by the caller and labelled `ASSUMED`. No parameters are
  estimated from data, and there is no regression.
- Everything uses the shared 34-digit decimal context; nothing is rounded.

### Demand limitations

- No observed demand data ships with the project; examples and tests use synthetic data
  labelled `ASSUMED`.
- No parameter estimation, goodness of fit or confidence measures.
- Only two models and one price basis. Elasticity is a property of the supplied model or the
  two supplied points; it says nothing about demand outside them.
- Arc elasticity combines exactly two observations; it does not order or select points from a
  larger set.

## Batch pricing (`src/engine/batch/`)

`price_batch(items, snapshot, calendars)` prices many bonds against one market-data snapshot.
Each `BatchItem` holds a validated `Bond`, the `curve_id` to price on, the `settlement_date`, and
optionally `stub` / `end_of_month` with the same meaning as in `generate_schedule`. `calendars`
maps calendar id to `BusinessCalendar`.

```python
result = price_batch(items, snapshot, {"WEEKENDS_ONLY": calendar})
result.succeeded, result.failed  # counts; succeeded + failed == len(items)
for item in result.items:  # same order as the input, item.index = 0..n-1
    if item.price is not None:  # a BondPrice, exactly as price_bond returns it
        print(item.bond_id, item.price.clean_price_per_100)
    else:  # an ItemFailure: error_type, message, issues
        print(item.bond_id, item.failure.error_type, item.failure.message)
```

- **Batch-level errors** (`PricingError`, nothing priced): an empty or invalid item list, an
  item that is not a `BatchItem` (or has fields of the wrong type), **duplicate bond ids**, a
  snapshot of the wrong type, or calendars that are not a mapping of `BusinessCalendar` by id.
- **Per-item failures:** any engine error (`BondForgeError`) while pricing one item, for example
  an invalid settlement date, a missing curve or curve point, a schedule that needs a stub
  decision, or a calendar the batch was not given. It is recorded on that item with its type,
  message and field issues; the other items are priced. Nothing is skipped silently.
- **Programming errors** (anything that is not a `BondForgeError`) are not caught: they stop the
  batch.
- **Exact parity:** every item is priced by the same function as `price_bond`, so a result is
  exactly the standalone result (equal values and identical digits), and a failure is exactly the
  error `price_bond` raises. Tests check this without any tolerance.
- **What is reused:** each curve the batch uses is converted to discount factors once, from this
  snapshot only (a curve that cannot be converted is tried once and reported on each of its
  items). Nothing is cached between batches. There is no concurrency; items are priced in order.
- `price_batch_reference` does exactly the same work but converts the curve for every item, as a
  standalone `price_bond` call does. It exists to measure the optimisation and prove parity.

## Performance (measured)

From `make bench`, which writes `benchmarks/results.json`. These are the figures of one run on
one machine; other hardware will differ.

- **Environment:** Apple M2 (arm64), macOS-26.3-arm64-arm-64bit, Python 3.12.12. `uv.lock`
  SHA-256 `1546ee9ce0f99a4a…`.
- **Code measured:** `code_sha256` `4b04a29af1b5a038…` in the results file is a SHA-256 over every
  Python file under `src/engine` and `tests/performance/workloads.py` (path and bytes, in path
  order). It does not cover `scripts/run_benchmarks.py` or the tests. The run was made on the
  uncommitted Phase 8 work, so the file's `git_commit` is the parent commit and
  `git_worktree_clean` is false; the digest is what identifies the code that was measured. That
  digest equals the digest of the Phase 8 commit (`e78377c`). Phase 9 added input parsers under
  `src/engine` (no change to any pricing or demand calculation), so the digest of the current
  source is different; the figures below are the Phase 8 measurements and were not re-run.
- **Workload** (`tests/performance/workloads.py`, synthetic and deterministic): fixed-rate and
  zero-coupon bonds of 2 to 30 years mixing all coupon frequencies, day counts and business-day
  conventions; half on a 129-node zero curve, half on a 10-node discount-factor curve; every 50th
  item invalid on purpose. Settlement 2024-01-16.
- **Method:** `time.perf_counter_ns`; one warm-up run per batch size, then 5 timed runs (3 at
  10,000 items); median reported. Garbage collection enabled. Memory from a separate, untimed
  `tracemalloc` pass (Python allocations only).

Single-bond latency (`generate_schedule` + `price_bond`, 1000 bonds after
50 warm-up calls), in ms: p50 12.402, p95 19.2406, p99 26.0535, mean 9.2537,
min 0.563, max 28.746. The spread reflects the workload: bonds on the 129-node curve pay for
converting that curve on every call.

| Batch size | OK / failed | Runs | Optimised median (s) | Bonds/s | ms/bond | Reference median (s) | Bonds/s | Speed-up | Parity | Peak memory (MiB) | Valued cash flows |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|:--|---:|---:|
| 1 | 1 / 0 | 5 | 0.0122 | 81.9 | 12.2045 | 0.0122 | 81.8 | 1.0x | exact | 0.06 | 2 |
| 10 | 10 / 0 | 5 | 0.0194 | 516.7 | 1.9353 | 0.0696 | 143.7 | 3.59x | exact | 0.17 | 155 |
| 100 | 98 / 2 | 5 | 0.2894 | 345.5 | 2.8943 | 0.9091 | 110.0 | 3.14x | exact | 3.67 | 6,387 |
| 1,000 | 980 / 20 | 5 | 3.0038 | 332.9 | 3.0038 | 9.3407 | 107.1 | 3.11x | exact | 36.68 | 67,110 |
| 10,000 | 9,800 / 200 | 3 | 31.5905 | 316.6 | 3.159 | not run | – | – | – | 366.2 | 673,237 |

- **Parity:** at every size where the reference ran, the optimised and reference results were
  equal and had identical `repr`. The reference was not run at 10,000 items (about 9 ms per bond
  would make each run take about 90 s).
- **Scaling:** close to linear. Time per bond rises slightly from 2.89 ms (100 items) to 3.16 ms
  (10,000 items). The 10-item batch is cheaper per bond (1.94 ms) because its bonds happen to be
  shorter, with fewer cash flows (155 in total). A batch of 1 costs the same as a standalone call
  because there is nothing to share.
- **Speed-up:** about 3x on this workload (3.11x to 3.59x from 10 to 1,000 items). The only
  difference between the two paths is that the reference converts the curve again for every bond;
  a separate profile showed that conversion dominates a standalone call on the 129-node curve.
  What remains per bond is the schedule, the cash flows and one interpolated discount factor per
  cash flow, which is why the gain is not larger on this mixed workload.
- **Memory** grows linearly with batch size. From 100 bonds up, the peak is almost entirely the
  result kept afterwards (3.61 of 3.67 MiB at 100 bonds, 36.58 of 36.68 at 1,000, 365.69 of
  366.2 at 10,000); smaller batches have proportionally more working and measurement overhead
  (0.01 of 0.06 MiB at 1 bond, 0.11 of 0.17 at 10). At 10,000 bonds with 673,237 valued cash
  flows that is about 570 bytes of result per valued cash flow (total retained memory divided by
  that count). A summary-only result without
  per-cash-flow detail is the remedy if this becomes a limit; it is not implemented.
- **Checks:** `make bench-check` requires the batch to be at least 2x faster than the reference on
  50 bonds on the 129-node curve (best of 3 each, same process). The default test suite checks,
  without timing, that each curve is converted once per batch and each schedule generated once
  per item.
