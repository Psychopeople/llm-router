import pytest

from .bench import latency, verified_benchmark


def test_percentiles_count_only_measured_requests():
    steps = []
    report = latency(steps.append,[(1,),(2,)],5)
    assert report["n"] == 10 and len(steps) == 70
    assert 0 <= report["p50_ms"] <= report["p95_ms"] <= report["p99_ms"]
    with pytest.raises(ValueError):
        latency(steps.append,[],1)


def test_benchmark_has_each_new_state_once_and_uses_frozen_model():
    rows = [dict(point="G101A1",repeat=1,stage="early")]*3 + [
        dict(point="G101A2",repeat=2,stage="early"),
        dict(point="P1",repeat=1,stage="pilot"),
        dict(point="G101B1",repeat=1,stage="later")]
    hashes = {"router.json":"x","deltas.json":"y"}
    timings = {k:dict(n=120,p50_ms=.1,p95_ms=.2,p99_ms=.3) for k in ("features","direct","paired")}
    report = dict(states=2,rounds=60,points=["G101A1","G101B1"],clock="perf_counter_ns",
                  checkpoints=hashes,timings=timings)
    assert verified_benchmark(report,hashes,rows) == report
    with pytest.raises(ValueError, match="model"):
        verified_benchmark(report,{},rows)
    with pytest.raises(ValueError, match="population"):
        verified_benchmark(report,hashes,rows[:-1])
    timings["paired"]["n"] += 1
    with pytest.raises(ValueError, match="statistics"):
        verified_benchmark(report,hashes,rows)
    timings["paired"]["n"] -= 1
    timings["features"]["p95_ms"] = .01
    with pytest.raises(ValueError, match="statistics"):
        verified_benchmark(report,hashes,rows)
