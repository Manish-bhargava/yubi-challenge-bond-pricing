"""Wall-clock check that the batch optimisation pays off (``make bench-check`` only).

Workload: 50 bonds, all on the 129-node zero curve, where converting the curve
dominates the reference cost (profiling showed roughly 87% of a standalone
``price_bond`` call on such a curve). The batch converts the curve once, so it
is expected to be several times faster. The check requires only 2x, measured
as the best of 3 runs of each in the same process: a ratio on the same machine
does not depend on hardware speed, and the wide margin absorbs scheduling noise.
Both paths get the same items, snapshot and calendars, and their results must be
exactly equal (values and ``repr``).
"""

from __future__ import annotations

import time

import pytest
import workloads

from engine.batch import BatchResult, price_batch, price_batch_reference

REQUIRED_SPEEDUP = 2


@pytest.mark.performance
def test_batch_is_at_least_twice_as_fast_as_the_reference() -> None:
    snapshot = workloads.snapshot()
    items = workloads.items(50, curve_id=workloads.LARGE_CURVE)

    def best_of_three(run: object) -> tuple[float, BatchResult]:
        timings = []
        for _ in range(3):
            start = time.perf_counter()
            result = run(items, snapshot, workloads.CALENDARS)  # type: ignore[operator]
            timings.append(time.perf_counter() - start)
            assert result.failed == 0
        return min(timings), result

    reference, reference_result = best_of_three(price_batch_reference)
    optimised, optimised_result = best_of_three(price_batch)
    # The two timed paths did the same work and produced exactly the same result.
    assert optimised_result == reference_result
    assert repr(optimised_result) == repr(reference_result)
    assert reference / optimised >= REQUIRED_SPEEDUP, (reference, optimised)
