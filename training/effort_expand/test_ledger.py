import pytest

from training.effort_pilot.prepare import write
from .design import assignment, build, CALL_LIMIT, COST_LIMIT, RESERVE
from .ledger import consumed, guard, earlier
from .live import prefixes


@pytest.mark.parametrize("v", [None, -1, True, "1", float("inf"), float("nan")])
def test_unpriced(v):
    with pytest.raises(ValueError):
        consumed([{"estimate": v}])


def test_global_totals(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr("shutil.disk_usage", lambda path: SimpleNamespace(free=2**35))
    prev, job = tmp_path/"jobs/G101", tmp_path/"jobs/G102"
    t = prev/"trunk"
    b = prev/"results/G101B1/medium"
    for folder in (t, b):
        folder.mkdir(parents=True)
        (folder/"attempts.jsonl").write_text('{"estimate": 0.001}\n')
    a, c = [assignment(build()["cases"][f"G10{i}"], i) for i in (1,2)]
    with pytest.raises(FileNotFoundError):
        earlier(tmp_path, job, c)
    write(prev/"generated.json", dict(case=a, total=dict(calls=2,usd=.002)))
    assert earlier(tmp_path, job, c) == dict(calls=2,usd=.002)
    with pytest.raises(ValueError):
        earlier(tmp_path, job, a)
    for n, usd in [(CALL_LIMIT, 0.), (0, COST_LIMIT-RESERVE)]:
        with pytest.raises(ValueError):
            guard(job, dict(calls=n, usd=usd))
    guard(job, dict(calls=0, usd=0.))
    (t/"attempts.jsonl").write_text('{"estimate": 0.3}\n')
    with pytest.raises(ValueError):
        earlier(tmp_path, job, c)
    assert [p for p, _, _ in prefixes(a, "early")] == ["G101A1", "G101A2"]
    assert [p for p, _, _ in prefixes(c, "later")] == ["G102B1", "G102B2"]
