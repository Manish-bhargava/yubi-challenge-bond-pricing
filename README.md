# BondForge: High-Precision Bond Pricing Engine

Yubi Engineering Campus Challenge, **Problem 1: High-Precision Bond Pricing Engine**.

BondForge prices fixed-rate and zero-coupon bonds deterministically and exactly from explicit
market data, term sheets, day-count conventions and coupon schedules, many bonds per run, and
analyses the price elasticity of investor demand. It runs as a CLI, in Docker with one command,
and optionally as an HTTP API that returns the same bytes.

| Document | Contents |
|---|---|
| [README.md](README.md) | this page: running, commands, API, tests, structure |
| [ARCHITECTURE.md](ARCHITECTURE.md) | layers, data flow, request lifecycle, design decisions, diagrams |
| [ENGINE_REFERENCE.md](ENGINE_REFERENCE.md) | every convention, formula, validation rule and limitation; measured performance |
| [SUBMISSION.md](SUBMISSION.md) | the challenge submission write-up |

## Capabilities

- **Market data:** validated quotes, reference rates and yield curves in an immutable,
  SHA-256-fingerprinted snapshot; duplicate, conflicting, look-ahead, stale (against an explicit
  limit) and mixed-currency data are rejected.
- **Term sheets:** strict parsing into immutable fixed-rate bullet and zero-coupon bonds;
  floating, callable, puttable and amortising features are recognised and rejected explicitly.
- **Day counts:** ACT/365F, ACT/360, 30/360 Bond Basis, 30E/360 and ACT/ACT ICMA, computed as
  exact fractions.
- **Schedules:** explicit business calendars, five business-day conventions, short and long
  stubs, an end-of-month rule.
- **Cash flows and accrued interest:** coupons, redemption and accrued interest at settlement.
- **Pricing:** discount factors from zero-rate curves (declared compounding, log-linear
  interpolation), dirty, accrued and clean prices with `clean = dirty - accrued` exact in the
  34-digit Decimal context.
- **Demand:** midpoint arc elasticity, linear and constant-elasticity demand models and price
  scenarios, each value labelled `OBSERVED`, `ASSUMED`, `MODEL_ESTIMATED` or `SCENARIO`.
- **Batch:** many bonds against one snapshot, each curve converted once, results exactly equal to
  single-bond pricing; about 3x faster than the per-bond path in the recorded benchmark.

## Key design decisions

- **Exact arithmetic:** `Decimal` with 34 significant digits and ROUND_HALF_EVEN; floats are
  rejected at every entry point and every decimal output is a JSON string. Output is not rounded,
  because the challenge defines no quotation precision.
- **Nothing is guessed:** no default conventions, settlement dates, staleness limits, stubs or
  end-of-month decisions. A missing decision is an explicit error.
- **Deterministic:** the same input bytes give the same output bytes, across processes and hash
  seeds.
- **Failure isolation:** a bad item fails alone, labelled with the stage that rejected it.
- **Modular monolith:** a pure engine, an application layer shared by the CLI and the API, and
  thin adapters. No database, queue or network dependency.

## One command

```bash
make run
```

This builds the Docker image and evaluates the bundled **synthetic** sample
(`data/sample/evaluation.json`: 8 bonds on two curves and two calendars, 3 with demand inputs)
end to end: validation, snapshot, schedules, cash flows, batch pricing and demand analysis. The
JSON result goes to stdout and a one-line summary to stderr. Measured on an Apple M2: a
`--no-cache` build plus the sample run took 10–17 s across four runs (base images already
downloaded; their first download depends on the network and was not measured), well inside the
3-minute limit.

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

## Architectural execution flow

The full design, with diagrams, is in [ARCHITECTURE.md](ARCHITECTURE.md).

```
input JSON (bondforge-evaluation/1)        CLI: cli/main.py        HTTP: api/main.py
          |                                       \                    /
          v                                        v                  v
application/workflow.py  -- one use case for both front ends --------------------------
  1. strict decode            evaluation_schema.read_document   (no floats, NaN, duplicate keys)
  2. structure + items        evaluation_schema.parse_document  (term sheets, pricing inputs, demand inputs)
  3. market data              market_data_service -> engine.market_data.parse_snapshot
                              (validated, immutable, fingerprinted snapshot; calendars)
  4. pricing                  pricing_service -> engine.batch.price_batch, per item:
                                schedule (engine.schedules)  -> cash flows + accrued (engine.cashflows)
                                -> discount factors + dirty/clean (engine.pricing)
  5. demand (optional)        demand_service -> engine.demand (arc elasticity, models, scenarios)
  6. result document          result_json (versioned, every Decimal a canonical string)
          |
          v
stdout / --output file (CLI, exit code 0-4)   or   HTTP response (same bytes, status code)
```

`src/engine` has no I/O and no web dependency; `application` turns documents into engine calls;
`cli` and `api` are thin adapters. A failure in one item stops only that item (with its stage);
an unusable document stops the run with an `invalid_input` document.

## Requirements

| Tool | Version | Needed for |
|------|---------|-----------|
| Docker | any recent engine | `make run` (the only requirement for the one-command path) |
| uv | 0.10.x | local development |
| Python | 3.12 (uv selects it from `requires-python`) | local development |
| make | any | convenience targets |

## Installation and dependencies

```bash
make install      # uv sync --frozen: exact versions from uv.lock, dev tools included
make lock-check   # uv lock --check: fail if uv.lock is out of date with pyproject.toml
```

- Python is constrained to `>=3.12,<3.13`. The image uses `python:3.12.12-slim-bookworm` and
  `uv` 0.10.0, both pinned by digest.
- All dependencies are pinned exactly in `pyproject.toml` and locked with hashes in `uv.lock`.
  `uv sync --frozen` fails instead of re-resolving.
- The project runs from `src/` through an explicit import path (no build backend), so every
  installed package is covered by the lockfile.
- The engine, application layer and CLI use only the standard library. The only runtime
  dependencies are `fastapi`, `pydantic` and `uvicorn`, for the optional HTTP API. The dev tools
  are pytest, hypothesis, ruff, mypy and httpx2 (FastAPI's test client).

## Make targets

| Target | What it does |
|--------|--------------|
| `run` | `docker-build` + `docker-run`: the one command |
| `docker-build` / `docker-run` | Build the image / evaluate the sample inside it |
| `docker-api` / `api` | Serve the optional HTTP API from the image / locally, on 127.0.0.1:8000 |
| `evaluate` / `health` | Evaluate the sample / run the health check locally, without Docker |
| `install` / `lock-check` | Create `.venv` exactly from `uv.lock` / check the lockfile |
| `test` / `lint` / `format-check` / `typecheck` | pytest / ruff lint / ruff format check / mypy strict |
| `check` | `lock-check`, `lint`, `format-check`, `typecheck` and `test` |
| `bench` | Batch-pricing benchmark: reference vs optimised, parity, latency, memory (several minutes); writes `benchmarks/results.json` |
| `bench-check` | Timing check (`pytest -m performance`); machine-dependent, so not part of `check` |
| `help` | List every target |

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
    "term_sheet": {"bond_id": "...", "...": "see ENGINE_REFERENCE.md"},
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
  `clean = dirty - accrued` exactly in the 34-digit Decimal context. `status` is `ok` when every
  item is priced and no requested demand analysis failed, otherwise `partial`; every item is
  always reported.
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
Example (the sample, without cash flows; the response is abridged here):

```bash
curl -si -X POST -H 'Content-Type: application/json' -H 'X-Request-ID: demo-1' \
     --data-binary @data/sample/evaluation.json \
     'http://127.0.0.1:8000/api/v1/evaluate?cash_flows=false'
```

```text
HTTP/1.1 200 OK
content-type: application/json
x-request-id: demo-1

{
  "schema_version": "bondforge-result/1",
  "command": "evaluate",
  ...
  "status": "ok",
  ...
}
```

- **Limits:** no authentication (a local evaluation service; `make api` binds to 127.0.0.1).
  Pricing runs in a worker thread so `/health` stays responsive, but it is CPU-bound Python, so
  parallel requests do not make pricing faster.

## Testing, coverage and benchmarks

```bash
make check         # lock check, lint, format check, strict typing, full test suite
make bench-check   # batch pricing must be at least 2x faster than the per-bond reference
make bench         # full benchmark; rewrites benchmarks/results.json
```

Line and branch coverage (the `coverage` tool is not part of the locked dev dependencies, so
this runs it at an exact version on demand):

```bash
uv run --frozen --with coverage==7.10.7 coverage run --branch \
    --source=src/engine,src/application,src/cli,src/api -m pytest -q
uv run --frozen --with coverage==7.10.7 coverage report
```

| Suite | Purpose |
|---|---|
| `tests/unit` | every engine and application module: known answers, property-based tests, validation rules |
| `tests/integration` | CLI end to end; the sample checked against engine APIs and hand calculations; 1,000 generated out-of-sample bonds |
| `tests/api` | byte parity with the CLI, strict input, status codes, request ids, log safety, OpenAPI |
| `tests/adversarial` | hostile inputs always give JSON and exit 1 or 3, never a crash or a float |
| `tests/regression` | the sample output equals `tests/regression/expected/sample_evaluation.json` byte for byte |
| `tests/performance` | batch work sharing (default suite) and the timing check (`make bench-check`) |

The recorded benchmark (Apple M2, CPython 3.12.12): about 3.0 ms per bond in batches of 100 to
10,000 bonds versus about 9.2 ms per bond on the per-bond path, with exactly equal results. Full
tables and method: [ENGINE_REFERENCE.md](ENGINE_REFERENCE.md#performance-measured).

## Repository structure

```
src/
  engine/          financial engine, standard library only, no I/O
    common/        Decimal policy, exceptions, shared validation helpers
    bonds/         convention identifiers, TermSheet / Bond models, term-sheet parser
    market_data/   quotes, reference rates, yield curves, snapshot validation and fingerprint
    schedules/     day counts, business calendars, coupon schedule generation
    cashflows/     coupons, redemption, accrued interest
    pricing/       discount factors, dirty / accrued / clean prices
    demand/        observations and provenance, arc elasticity, demand models, scenarios
    batch/         batch pricing against one snapshot
  application/     evaluation workflow shared by the CLI and the API (no formulas)
  cli/main.py      health, validate, evaluate; exit codes
  api/             optional FastAPI adapter and OpenAPI response models
data/sample/       synthetic inputs: evaluation.json (make run), with_failures.json (tests)
tests/             unit, integration, api, adversarial, regression, performance
scripts/           run_benchmarks.py (make bench), generate_sample_data.py (synthetic inputs)
benchmarks/        results.json: the recorded benchmark run
Dockerfile         pinned runtime image; default command evaluates the sample
Makefile           the commands above
pyproject.toml     pinned dependencies and tool configuration; uv.lock: hashes
```

## Known limitations

- Fixed-rate bullet and zero-coupon bonds only.
- Curve-based pricing only: yield-to-price conversion and a yield solver are not implemented,
  because the yield quoting convention is not specified.
- No ex-coupon or record-date rules; settlement between a coupon's contractual date and its later
  payment date is rejected. No accretion of zero-coupon accrued interest.
- No output rounding or currency precision (none is specified).
- Demand analysis uses supplied observations or supplied model parameters; nothing is fitted
  from market data. All bundled data is synthetic.
- Batch pricing is sequential in one process and keeps all results in memory.
- The API has no authentication and is meant for local evaluation. There is no graphical
  frontend and no CI workflow.

Details of every limitation: [ENGINE_REFERENCE.md](ENGINE_REFERENCE.md).
