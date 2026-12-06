**Submission Header:** Problem 1 – High-Precision Bond Pricing Engine
**Candidate Name:** Manish Bhargava
**Institution & Roll Identifier:** VIT-AP University | 23bce7630
**GitHub Repository Link:** https://github.com/Manish-bhargava/yubi-challenge-bond-pricing
**Target Commit Hash:** 8d9879222332ca2af2c977ad5798c6a75b1f2b12

## 1. Problem Definition

Price fixed-rate and zero-coupon bonds deterministically and exactly from explicit market data, term sheets, day counts and schedules, at batch scale. Analyse price elasticity of investor demand (dQ/dP · P/Q, not duration), with provenance labels because no demand data was supplied.

## 2. Solution Approach with use case

1. Write one JSON input: curves, calendars and items, each with a term sheet, settlement and optional demand.
2. `make run` builds the image and evaluates the bundled synthetic sample (10–17 s from a no-cache build).
3. `validate` checks without pricing; `evaluate` prices and analyses demand; the HTTP API returns identical bytes.
4. Output: versioned JSON with dirty, accrued and clean prices, cash flows and labelled demand. A bad item fails alone, with its stage.

**Trade-offs:** strictness over convenience (no default conventions, no extrapolation, floats rejected); `Decimal` exactness over float speed; yield pricing deferred, not guessed.

## 3. User Interface Design

No graphical UI: it is optional and would add to the 3-minute build. Interfaces: a CLI (JSON on stdout, diagnostics on stderr) and an HTTP API (OpenAPI at `/docs`).

## 4. System Architecture & Technical Approach

Modular monolith: `engine` (pure finance, no I/O) → `application` (strict parsing, workflow, documents) → `cli` / `api` (thin adapters).

- **Precision:** a 34-digit `Decimal` context with ROUND_HALF_EVEN; overflow, invalid operations and floats are trapped. Day counts are exact `Fraction`s. Output is unrounded.
- **Conventions:** ACT/365F, ACT/360, 30/360 Bond Basis, 30E/360, ACT/ACT ICMA; five business-day rules; explicit calendars; short and long stubs; an end-of-month rule.
- **Pricing:** DF from zero rates by their declared compounding, log-linear between nodes; PV_i = CF_i · DF(pay_i)/DF(settle); clean = dirty − accrued.
- **Snapshots:** immutable, validated (staleness, duplicates, currency), fingerprinted into every price.
- **Demand:** midpoint arc elasticity, linear and constant-elasticity models, scenarios. Labels: OBSERVED, ASSUMED, MODEL_ESTIMATED, SCENARIO.
- **Batch:** each curve is converted to DFs once per batch.

## 5. Invariants, Concurrency & Edge Conditions

- **Invariants:**
  - clean = dirty − accrued and Σ PV = dirty, exact in the 34-digit Decimal context;
  - byte-identical output across processes and hash seeds;
  - batch results equal single-bond results exactly;
  - ordered, unique cash flows ending at maturity;
  - no NaN or Infinity.
- **Edge and adversarial cases tested:** leap days, month-ends, stubs, holidays, coupon-date settlement, zero coupon, face 10³⁰, overflow, missing or stale data, mixed currency, malformed JSON, oversized HTTP bodies.
- **Out-of-sample:** 1,000 generated bonds equal `price_batch` exactly.
- **Evidence:** 1,531 tests with 100% line and branch coverage, and every injected mutant caught (final runs).
- **Concurrency:** single-threaded and deterministic. The API runs pricing in a worker thread.

## 6. Empirical Benchmarks & Performance Metrics

Apple M2, macOS 26.3, CPython 3.12.12. The workload is synthetic and deterministic, with mixed conventions and 2% of items invalid. Timings are medians of 5 runs (3 at 10,000) after warm-up.

Batch ms/bond, optimised vs reference, with exactly equal results:
- 100 bonds: 2.89 vs 9.09 (3.14×);
- 1,000 bonds: 3.00 vs 9.34 (3.11×);
- 10,000 bonds: 3.16 (reference not run).

Single-bond latency: p50 12.4 ms, p95 19.2 ms, p99 26.1 ms. At 10,000 bonds, peak traced memory is 366 MiB.

## 7. Trade-Off Analysis & Scalability Limits

- **Trade-offs:**
  - `Decimal` exactness over NumPy speed;
  - immutable validated objects over raw dicts;
  - keeping all results in memory over streaming them;
  - one process over parallelism (determinism first).
- **At 10× (100,000 bonds), extrapolated rather than measured:** about 5 minutes of CPU on one core (3.2 ms per bond) and about 3.6 GiB of retained results.
- **Remediation:** shard items across processes (immutable snapshot, independent items) and merge by index; stream output; vectorise DFs only behind exact-parity tests.

## 8. AI Assistance Audit Log

**Tools:** Claude Code (Anthropic) for code analysis, implementation, testing, debugging and documentation; ChatGPT (OpenAI) for implementation planning, prompt refinement, technical review and documentation review. Model versions were not recorded. AI output was never accepted blindly: I reviewed every phase's code, diffs and test results before committing.

**Flaw 1:** AI code classified elasticity with built-in `abs()`. That rounds to Python's default 28-digit context, so a valid 34-digit −0.9999…9 became unit-elastic.
- **Detected by:** failing boundary tests.
- **Fixed with:** `Decimal.copy_abs()`.
- **Verified by:** a mutation that restores `abs()`.

**Flaw 2:** an AI test helper imported a script that prepends the repository's `src/` to `sys.path`. Later tests then loaded the repository code instead of the mutated code, so every API mutant appeared to survive.
- **Diagnosed by:** applying one mutant by hand, then bisecting the test files.
- **Fixed by:** restoring `sys.path`.
- **Verified by:** rerunning the mutation checks: 31 of 31 caught.
