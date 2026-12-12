import pytest

from .assessment import accounting, flat, decisions, score_method, pair, PILOT
from .test_metrics import mini
from training.effort_pilot.prepare import read


def test_cumulative_ledger_is_contiguous():
    ledger = {}
    for k in range(32):
        ledger[str(k)] = dict(case=dict(serial=k, job=str(k)), total=dict(calls=4,usd=.01),
                              anchor=dict(calls=1,usd=.002), cumulative=dict(calls=4*(k+1),usd=(k+1)*.01),
                              branches=9)
    r = accounting(ledger)
    assert r["anchor"]["calls"] == 32
    assert r["total"]["calls"] == 128
    ledger["15"]["cumulative"]["calls"] -= 1
    with pytest.raises(ValueError):
        accounting(ledger)
    ledger.pop("15")
    with pytest.raises(ValueError):
        accounting(ledger)


def test_constancy_and_export():
    sample = mini()
    features = read(PILOT/"P08.json")
    for row in sample:
        row.update(features=features, grade={"kind":"official"}, split="validation", retries=0, status="Submitted")
    preds = score_method(pair(PILOT),sample)
    for model in preds.values():
        assert len(model) == 4 and model["A1"] == model["A2"]
    methods = {s+"_"+k:v for k,v in preds.items() for s in ("pilot","expanded")}
    result = list(decisions(sample, methods))
    assert len(result) == 4 and result[0]["expanded_direct"] == result[0]["pilot_direct"]
    assert len(list(flat(sample))) == len(sample)
