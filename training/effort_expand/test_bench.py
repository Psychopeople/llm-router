import pytest

from .bench import latency


def test_percentiles_count_only_measured_requests():
    steps = []
    report = latency(steps.append,[(1,),(2,)],5)
    assert report["n"] == 10 and len(steps) == 70
    assert 0 <= report["p50_ms"] <= report["p95_ms"] <= report["p99_ms"]
    with pytest.raises(ValueError):
        latency(steps.append,[],1)
