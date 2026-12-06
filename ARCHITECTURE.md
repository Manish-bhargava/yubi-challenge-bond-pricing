# BondForge architecture

This document explains how BondForge is built and why: the layers, how data moves between
them, and the decisions that keep results deterministic and exact. [README.md](README.md) is
the entry point for running the project; [ENGINE_REFERENCE.md](ENGINE_REFERENCE.md) lists every
financial convention, formula and validation rule in detail.

## 1. Overview and design goals

BondForge prices fixed-rate and zero-coupon bonds from an explicit market-data snapshot, many
bonds per run, and analyses price elasticity of demand. It is a **modular monolith**: one Python
process, no database, no queue, no network calls. The design goals, in priority order:

1. **Correctness:** every convention is explicit and tested; nothing is defaulted or guessed.
2. **Determinism:** the same input bytes always give the same output bytes.
3. **Exactness:** all money and rate arithmetic is `Decimal` under one documented policy.
4. **Isolation of failure:** a bad bond fails alone, with the stage that rejected it.
5. **Throughput:** batch pricing shares work across bonds without changing any result.

## 2. Layers

| Layer | Package | Responsibility | Must not |
|---|---|---|---|
| Engine | `src/engine/` | Financial domain: models, validation, conventions, schedules, cash flows, discounting, pricing, demand, batch | do I/O, read files, know about JSON documents, HTTP or the CLI |
| Application | `src/application/` | Use cases: strict decoding of the input document, turning it into engine objects, running the evaluation, building the versioned result document | contain financial formulas |
| CLI | `src/cli/` | Command-line adapter: arguments, file I/O, exit codes, stderr messages | contain business rules |
| API | `src/api/` | HTTP adapter (FastAPI): routes, request ids, body limits, status codes, error documents | contain business rules or financial formulas |

```mermaid
flowchart TB
    subgraph adapters["Adapters (I/O only)"]
        CLI["cli/main.py<br/>health · validate · evaluate"]
        API["api/main.py<br/>GET /health · POST /api/v1/validate · POST /api/v1/evaluate"]
    end
    subgraph application["Application layer (src/application)"]
        WF["workflow.py<br/>run(command, bytes, options)"]
        HEALTH["health.py<br/>build_health_report()"]
        SCHEMA["evaluation_schema.py<br/>read_document · parse_document · select_bonds"]
        MDS["market_data_service.py<br/>load_market_data · load_calendars"]
        PS["pricing_service.py<br/>evaluate(document)"]
        DS["demand_service.py<br/>parse_demand_request · run_demand"]
        RJ["result_json.py<br/>result documents · dumps"]
    end
    subgraph engine["Engine (src/engine) – no I/O"]
        BONDS["bonds"]
        MD["market_data"]
        SCHED["schedules"]
        CF["cashflows"]
        PRICING["pricing"]
        DEMAND["demand"]
        BATCH["batch"]
        COMMON["common<br/>precision · exceptions · validation"]
    end
    CLI --> WF
    CLI --> HEALTH
    API --> WF
    API --> HEALTH
    CLI --> RJ
    API --> RJ
    WF --> SCHEMA
    WF --> PS
    WF --> RJ
    SCHEMA --> MDS
    SCHEMA --> DS
    SCHEMA --> BONDS
    MDS --> MD
    MDS --> SCHED
    PS --> BATCH
    PS --> DS
    DS --> DEMAND
    BATCH --> SCHED
    BATCH --> PRICING
    PRICING --> CF
    CF --> SCHED
    DEMAND -->|linking.py| PRICING
    engine -.-> COMMON
```

Arrows are the main Python calls between modules, all inside one process; there is no other
communication mechanism. For readability, the engine's widespread dependencies on `bonds`,
`market_data` and `common` are not all drawn.

## 3. Repository structure

```
src/engine/        financial engine (standard library only)
  common/          precision.py (Decimal policy), exceptions.py, validation.py (shared parsing helpers)
  bonds/           conventions (identifiers), models (TermSheet, Bond), term_sheets (parse_bond)
  market_data/     quotes, reference rates, yield curves, snapshot validation, parse_snapshot
  schedules/       day_count (year fractions), calendars (BusinessCalendar), generator (generate_schedule)
  cashflows/       models, generator (coupons, redemption), accruals (accrued interest)
  pricing/         discounting (DiscountCurve), valuation (price_bond, BondPrice)
  demand/          models, elasticity, demand_curve, scenarios, linking, parsing
  batch/           pricing (price_batch, price_batch_reference)
src/application/   workflow, evaluation_schema, market_data_service, pricing_service,
                   demand_service, result_json, health, errors
src/cli/main.py    command-line interface
src/api/           main.py (FastAPI app), schemas.py (Pydantic response models for OpenAPI)
data/sample/       synthetic evaluation inputs (used by make run and the tests)
tests/             unit, integration, api, adversarial, regression, performance
scripts/           run_benchmarks.py, generate_sample_data.py
benchmarks/        results.json (recorded benchmark run)
```

## 4. How the components communicate

Both front ends hand the **raw input bytes** and the options to one function,
`application.workflow.run(command, data, *, bonds, include_cash_flows)`. It returns a
`WorkflowResult` with an `Outcome` (`OK`, `ITEM_FAILURES`, `INVALID_INPUT`, `UNKNOWN_BONDS`)
and the result document. Each adapter then only maps the outcome to its own vocabulary and
writes `result_json.dumps(document)`:

| Outcome | CLI exit code | HTTP status |
|---|---|---|
| `OK` | 0 | 200 |
| `ITEM_FAILURES` | 1 | 200 (status `partial` / `invalid_items` in the body) |
| `UNKNOWN_BONDS` (a requested `bond` is not in the input) | 2 | 422 |
| `INVALID_INPUT` (the document is unusable as a whole) | 3 | 400 |
| unexpected exception (a bug) | 4, traceback on stderr | 500, traceback only in the log |

Because both adapters serialise the same document with the same function, the API response body
is byte-for-byte the CLI's stdout for the same input and options (tested).

```mermaid
sequenceDiagram
    participant U as User
    participant C as CLI (cli/main.py)
    participant A as API (api/main.py)
    participant W as workflow.run
    participant R as result_json.dumps
    U->>C: evaluate input.json [--bond, --no-cash-flows]
    C->>C: read file bytes (unreadable → exit 3 document)
    C->>W: run("evaluate", bytes, bonds, include_cash_flows)
    W-->>C: WorkflowResult(outcome, document)
    C->>R: dumps(document)
    C-->>U: JSON on stdout, summary on stderr, exit code
    U->>A: POST /api/v1/evaluate (application/json body, ?bond=, ?cash_flows=)
    A->>A: request id, query check, content type, streamed body ≤ 10 MiB
    A->>W: run_in_threadpool(run, "evaluate", bytes, …)
    W-->>A: WorkflowResult(outcome, document)
    A->>R: dumps(document)
    A-->>U: same bytes as the CLI, HTTP status, X-Request-ID header
```

## 5. Evaluation workflow

```mermaid
flowchart TD
    IN["input bytes"] --> RD["read_document<br/>strict JSON: UTF-8, no BOM, no floats,<br/>no NaN/Infinity, no duplicate keys"]
    RD -->|unusable| INV["invalid_input document"]
    RD --> PD["parse_document<br/>schema_version, top-level keys"]
    PD --> MDL["load_market_data → parse_snapshot<br/>immutable, fingerprinted MarketDataSnapshot"]
    PD --> CAL["load_calendars → parse_calendar<br/>BusinessCalendar by id"]
    PD --> ITEMS["per item:<br/>parse_bond (stage term_sheet)<br/>parse_demand_request (stage demand_input)<br/>pricing block → BatchItem (stage pricing_input)"]
    MDL -->|invalid| INV
    CAL -->|invalid| INV
    ITEMS --> SEL["select_bonds (optional --bond / ?bond=)"]
    SEL --> EV["pricing_service.evaluate"]
    EV --> PB["engine.batch.price_batch<br/>one call for all priceable items"]
    PB --> PER["per item: generate_schedule →<br/>generate_cash_flows + accrued_interest →<br/>DiscountCurve (once per curve per batch) → BondPrice<br/>(engine errors → stage pricing)"]
    PER --> DEM["run_demand (only if requested and priced):<br/>arc_elasticity · evaluate(model, clean price per 100) ·<br/>price_scenarios (errors → stage demand)"]
    DEM --> DOC["evaluation_document / validation_document"]
    DOC --> OUT["dumps → bytes"]
```

1. **Strict decoding** (`evaluation_schema.read_document`). Numbers with a fraction or exponent
   are rejected, because `json` would decode them through binary floats; decimals must be JSON
   strings. Duplicate keys, `NaN`, `Infinity`, a byte-order mark, invalid UTF-8, excessive nesting
   and oversized integers are all rejected with a field-level message.
2. **Document structure** (`parse_document`). Wrong `schema_version`, unknown or missing keys,
   invalid market data or calendars, no items or duplicate bond ids make the whole document
   unusable (`INVALID_INPUT`). Nothing is priced.
3. **Items.** Each item is parsed independently into a `Bond`, an optional `DemandRequest` and a
   `BatchItem`. A failure is recorded as a `StageFailure` on that item only.
4. **Pricing** (`pricing_service.evaluate`). All priceable items go to one `price_batch` call.
   Inside the engine each item gets a schedule, cash flows, accrued interest and a `BondPrice`;
   each curve is converted to discount factors once per batch. An engine error fails that item
   with stage `pricing`.
5. **Demand** (`demand_service.run_demand`). Runs only for priced items that requested it, at the
   engine's clean price per 100. A demand failure never removes or changes the price.
6. **Result document** (`result_json`). Versioned (`bondforge-result/1`), fixed key order, every
   Decimal written as canonical text, no timestamps or paths, so it is deterministic.

### Important domain objects

| Object | Module | Meaning |
|---|---|---|
| `TermSheet`, `Bond` | `engine.bonds.models` | immutable, validated instrument terms |
| `MarketDataSnapshot` | `engine.market_data.snapshots` | immutable quotes, rates and curves with a SHA-256 fingerprint |
| `BusinessCalendar` | `engine.schedules.calendars` | explicit weekends and holidays with a declared coverage range |
| `CouponSchedule`, `SchedulePeriod` | `engine.schedules.generator` | contractual and adjusted dates, stubs, reference periods |
| `BondCashFlows`, `AccruedInterest` | `engine.cashflows` | coupons and redemption; accrued interest at settlement |
| `DiscountCurve` | `engine.pricing.discounting` | discount factors, log-linear in time between nodes |
| `BondPrice`, `CashFlowValuation` | `engine.pricing.valuation` | dirty, accrued and clean prices in currency and per 100, with every valued flow and the snapshot id and fingerprint |
| `BatchItem`, `BatchResult` | `engine.batch.pricing` | batch input and per-item price or `ItemFailure` |
| `EvaluationInput`, `InputItem`, `StageFailure` | `application.evaluation_schema` | the parsed input document |
| `Evaluation`, `ItemOutcome`, `DemandOutcome` | `application.pricing_service` | the outcome of a run, before serialisation |

## 6. API request lifecycle

1. **Middleware** (`_trace`) assigns the request id: a supplied `X-Request-ID` matching
   `[A-Za-z0-9._-]{1,64}` is kept, anything else is replaced by a UUID4.
2. **Query parameters** are checked strictly: only `bond` (repeatable) and, for evaluate,
   `cash_flows=true|false` once. Anything else → 422.
3. **Content type** must be `application/json` (parameters such as `charset` allowed) → else 415.
4. **Body** is read as a stream and counted; past 10 MiB the request stops being read → 413.
5. **Work** runs in a worker thread (`run_in_threadpool`), because pricing is CPU-bound and would
   otherwise block the event loop (and `/health`).
6. **Response** is `Response(dumps(document))`, never re-encoded by FastAPI, so the bytes equal the
   CLI's. Pydantic models in `api/schemas.py` only *document* the shapes in OpenAPI; tests
   validate real responses against them.
7. **Errors** outside the result documents (404, 405, 413, 415, 422, 500) use one shape,
   `{"schema_version": "bondforge-error/1", "status": "error", "errors": [{"field", "message"}]}`.
   An unexpected exception is caught in the middleware, logged with its traceback and the request
   id, and answered with a fixed 500 message.
8. **Logging:** one line per request (`bondforge.api` logger): request id, method, path
   (percent-encoded, so a path cannot forge log fields), status, duration. Bodies are never logged.
   The request id is a header only, never part of a body.

## 7. CLI workflow

`cli.main.main()` parses arguments with `argparse`. `health` prints `build_health_report()`
(exit 0, or 1 if a self-check fails). `validate` and `evaluate` read the input file, call
`workflow.run`, print a summary and per-item failures to stderr (unless `--quiet`), and write the
document to stdout or, with `--output`, to a temporary file that is renamed into place. Anything
not anticipated is caught at the process boundary: traceback on stderr, exit 4, no JSON.

## 8. Dependency direction and boundaries

`cli`, `api` → `application` → `engine`, never the reverse. The engine and application layers use
only the standard library; FastAPI, Pydantic and uvicorn are imported only by `src/api`. A test
runs a fresh interpreter, imports the engine, application and CLI, and asserts that no web
package was loaded. Inside the engine, `demand` reaches pricing only through `demand/linking.py`,
and `batch` reuses the exact single-bond pricing function (`price_bond_using`), so batch and
standalone results are identical.

Why these boundaries: the engine can be tested and reused without any I/O; one use case serves
both front ends, so they cannot drift apart; and the optional API adds dependencies without
touching the core path that `make run` executes.

## 9. Determinism, precision, validation and errors

- **Decimal policy** (`engine.common.precision`): 34 significant digits, ROUND_HALF_EVEN, exponent
  range ±999,999; `InvalidOperation`, `DivisionByZero`, `Overflow`, `Underflow` and
  `FloatOperation` are trapped. Each calculation runs in its own `localcontext`, so the global
  context is never changed and worker threads behave like the CLI. Floats are rejected at every
  entry point. Output is never rounded; a rounding helper exists but requires explicit places and
  mode.
- **Exact day counts:** year fractions are computed with `fractions.Fraction` and converted once.
- **Determinism:** immutable models, no clocks or randomness in results, fixed key order and a
  content fingerprint on every snapshot. Tested by repeating runs across processes and hash seeds.
- **Validation:** every parser collects all problems as `ValidationIssue(field, message)` before
  raising, so a user sees every error at once. There are no defaults for conventions, staleness
  limits, settlement dates, stubs or end-of-month decisions.
- **Errors:** all deliberate engine errors derive from `BondForgeError` and survive pickling.
  Programming errors are not caught inside the engine; they surface as exit 4 / HTTP 500.

## 10. Testing strategy

| Suite | What it proves |
|---|---|
| `tests/unit` | each engine and application module: hand-calculated known answers, property-based tests (Hypothesis) for dates, schedules and arithmetic, every validation rule |
| `tests/integration` | the CLI end to end; the sample checked independently against the engine APIs and hand calculations; 1,000 generated out-of-sample bonds equal `price_batch` exactly |
| `tests/api` | byte parity with the CLI, strict input over HTTP, every status code, request ids, log safety, OpenAPI |
| `tests/adversarial` | hostile documents always give a JSON answer and exit 1 or 3, never a crash or a float |
| `tests/regression` | the sample output equals the reviewed golden file byte for byte |
| `tests/performance` | batch work sharing (default suite) and a wall-clock speed-up check (`make bench-check`) |

Key invariants under test, exact in the engine's 34-digit Decimal context: clean = dirty −
accrued; the present values sum to the dirty price; batch equals single-bond pricing exactly;
cash flows are ordered and unique; the redemption is principal × redemption percent / 100;
supplied observations cannot claim model or scenario provenance; identical input gives identical
bytes across processes and hash seeds.
Line and branch coverage of `src/` is 100%.

## 11. Docker and runtime

The image (`Dockerfile`) uses `python:3.12.12-slim-bookworm` and `uv` 0.10.0, both pinned by
digest, installs the locked runtime dependencies with `uv sync --frozen --no-dev`, copies `src/`
and `data/sample/`, and runs as an unprivileged user. Its entry point is `python -m cli.main`; the
default command evaluates the synthetic sample.

| Command | What runs |
|---|---|
| `make run` | build the image, then evaluate `data/sample/evaluation.json` inside it |
| `docker run --rm bondforge:local health` | the health report |
| `docker run --rm -v "$PWD/in.json:/in.json:ro" bondforge:local evaluate /in.json` | your own input |
| `make docker-api` | uvicorn serving the API from the image on 127.0.0.1:8000 |
| `make evaluate` / `make api` | the same without Docker |

## 12. Limitations and deferred capabilities

- Instruments: fixed-rate bullet and zero-coupon bonds only; floating, callable and amortising
  instruments are rejected explicitly.
- Pricing is curve-based only. Yield-to-price conversion and a yield solver are not implemented,
  because the quoting convention (street yield vs flat zero rate) was not specified.
- No ex-coupon or record-date rules; settlement between a coupon's contractual and payment dates
  is rejected rather than guessed. No accretion for zero-coupon accrued interest.
- No output rounding or currency precision is applied (none is specified); values are written
  at full precision.
- Demand analysis uses supplied observations or supplied model parameters; nothing is fitted or
  inferred from market data. The bundled data is synthetic.
- Single process: batch pricing is sequential, and results are held in memory (about 366 MiB for
  10,000 bonds in the recorded benchmark). The API has no authentication and is meant for local
  evaluation. There is no graphical frontend and no CI workflow.
