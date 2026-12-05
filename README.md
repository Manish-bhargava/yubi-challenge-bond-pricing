# BondForge: High-Precision Bond Pricing Engine

Yubi Engineering Campus Challenge, **Problem 1: High-Precision Bond Pricing Engine**.

> **Status: Phase 7 implemented (price elasticity of demand), pending review.**
> Implemented so far: the pinned environment, the Decimal precision policy, validated immutable
> bond and term-sheet models, a term-sheet parser, validated market quotes, reference rates and
> yield curves, immutable fingerprinted market-data snapshots, day-count fractions, explicit
> business calendars with business-day adjustment, coupon schedule generation, contractual cash
> flows (coupons and redemption), accrued interest, curve-based dirty and clean prices, price
> elasticity of demand (arc elasticity, demand models, price scenarios), and a containerised
> health check.
>
> **Not implemented yet:** yield-based pricing, the yield solver, batch pricing, the API and the frontend. The end-to-end run on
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
    batch/                                                       empty, later phase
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
  test_cashflows.py        coupons, redemption, generation, model checks, aggregation
  test_accrued_interest.py accrued interest, settlement boundary, properties
  test_discounting.py      discount factors, compounding, interpolation, rejected curves
  test_pricing.py          prices, settlement, market-data errors, invariants
  test_elasticity.py       arc elasticity, observations, provenance, classification
  test_demand_curve.py     linear and constant-elasticity models
  test_demand_scenarios.py price scenarios, link to pricing, module independence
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
