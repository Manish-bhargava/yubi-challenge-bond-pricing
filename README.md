# BondForge: High-Precision Bond Pricing Engine

Yubi Engineering Campus Challenge, **Problem 1: High-Precision Bond Pricing Engine**.

> **Status: Phase 4 implemented (day counts, calendars, coupon schedules), pending review.**
> Implemented so far: the pinned environment, the Decimal precision policy, validated immutable
> bond and term-sheet models, a term-sheet parser, validated market quotes, reference rates and
> yield curves, immutable fingerprinted market-data snapshots, day-count fractions, explicit
> business calendars with business-day adjustment, coupon schedule generation, and a
> containerised health check.
>
> **Not implemented yet:** coupon cash-flow amounts, accrued interest, pricing and discounting, the yield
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
      calendars.py         explicit business calendars and adjustment       [implemented]
      generator.py         coupon schedule generation                       [implemented]
    cashflows/ pricing/ demand/ batch/                           empty, later phases
  cli/main.py              `health` command                                 [implemented]
  application/ api/ frontend/                                              empty, later phases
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

### Approved rules for Phase 5 (recorded, not implemented yet)

These rules are decided but **not yet implemented**: this phase calculates no coupon amounts and
no accrued interest. Three different quantities are kept apart:

- **Day-count fraction:** a property of two dates under a convention (`year_fraction` above).
- **Contractual coupon amount:** what a coupon period pays.
  - Regular period: `face_value x annual_coupon_rate / coupon_frequency`. It does not change
    when the period's day-count fraction differs from `1 / coupon_frequency` (for example
    179/360 under 30/360, or a 182-day half-year under ACT/365F).
  - Stub period: `face_value x annual_coupon_rate x day_count_fraction(accrual_start, accrual_end)`.
    Under ACT/ACT ICMA the fraction uses the period's reference periods; it is never
    approximated by ACT/365.
- **Accrued interest:** the share of the current period's coupon earned by settlement.
  - It is measured on the **unadjusted** contractual accrual dates.
  - Adjusted payment dates do not change the contractual accrual period. Schedules keep both
    dates for this reason.

### Open schedule decisions and limitations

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
- **Settlement on a payment date.** Whether the buyer receives a coupon paid on the settlement
  date needs an explicit settlement convention; none is assumed.
- **Calendar data** for any real market is not included; calendars must be supplied as input.
- **Demand elasticity** (a later phase) is a separate concept from duration or convexity
  (price sensitivity to yield) and will not be derived from them.
