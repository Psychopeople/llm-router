from copy import deepcopy
from types import SimpleNamespace

import pytest

from training.effort_pilot.export import TOKENS, recost
from training.effort_pilot.prepare import fingerprint
from .assessment import accounting
from .design import assignment, build, RESERVE
from .extension import build_extension, capacity
from .interrupt import verify, totals
from .ledger import guard


def example():
    plan = build()
    c = assignment(plan["cases"]["G307"],7)
    r = assignment(plan["cases"]["G309"],7)
    receipts = []
    for i,arm in enumerate(("trunk","trunk","low","medium","high","high")):
        target = "medium" if arm == "trunk" or i == 5 else arm
        bad = i == 5
        tokens = dict.fromkeys(TOKENS,None if bad else 0)
        if not bad:
            tokens.update(prompt_tokens=10,uncached_tokens=10)
        receipts.append(dict(request=str(i),arm=arm,target=target,step=[1,2,3,3,3,4][i],attempt=1,
                             status=400 if bad else 200,estimate=None if bad else recost(tokens),
                             reported_effort=None if bad else target,reported_model=None,**tokens))
    doc = dict(case=c,plan=fingerprint(plan),kind="unmetered_http_400",receipts=receipts,
               total=totals(receipts),anchor=totals(receipts[:2]),digest=fingerprint(receipts),withheld_usd=RESERVE,
               finished_unpaired=["low","medium"])
    return plan,r,doc


def test_only_a_final_unmetered_http_400_allows_exclusion():
    plan,r,doc = example()
    assert verify(doc,plan,r)["total"]["calls"] == 6
    wrong = assignment(plan["cases"]["G309"],6)
    with pytest.raises(ValueError,match="slot"):
        verify(doc,plan,wrong)
    for index,change in [(-1,dict(status=200)),(-1,dict(estimate=0.)),(-1,dict(prompt_tokens=1)),
                         (1,dict(request="0")),(0,dict(status=400)),(3,dict(estimate=.04)),(4,dict(arm="low"))]:
        copy = deepcopy(doc)
        copy["receipts"][index].update(change)
        copy.update(total=totals(copy["receipts"]),digest=fingerprint(copy["receipts"]))
        with pytest.raises(ValueError):
            verify(copy,plan,r)


def test_unmetered_request_reserves_headroom_for_collection_and_extension(tmp_path,monkeypatch):
    monkeypatch.setattr("shutil.disk_usage",lambda p:SimpleNamespace(free=2**34))
    guard(tmp_path,dict(calls=100,usd=2.85))
    with pytest.raises(ValueError,match="spending"):
        guard(tmp_path,dict(calls=100,usd=2.85,withheld_usd=.1))
    assert capacity(dict(calls=2000,usd=1.8)) == 6
    assert capacity(dict(calls=2000,usd=1.8,withheld_usd=.1)) == 4


def test_interrupted_requests_count_once_and_no_labels():
    plan,r,doc = example()
    ledger = {}
    usd = .0
    calls = 0
    for i in range(32):
        c = r if i == r["serial"] else dict(serial=i,job="task"+str(i))
        if c == r:
            usd += doc["total"]["usd"]
            calls += doc["total"]["calls"]
            doc["cumulative"] = dict(calls=calls,usd=usd)
        usd += .01
        calls += 40
        ledger[c["job"]] = dict(case=c,anchor=dict(calls=2,usd=.002),total=dict(calls=40,usd=.01),
                                branches=9,cumulative=dict(calls=calls,usd=usd),interruptions=[doc] if c==r else [])
    counter = accounting(ledger)
    assert counter["total"] == dict(calls=1286,usd=usd)
    assert counter["unmetered"] == 1 and counter["withheld_usd"] == RESERVE
    assert counter["interruptions"][0]["replacement"] == "G309"
    assert counter["incomplete"] == []
    ext = build_extension(dict(calls=calls,usd=usd,withheld_usd=.1))
    for i in [*range(32,38),*range(40,46)]:
        calls += 50
        usd += .015
        ledger[str(i)] = dict(case=dict(serial=i,job=str(i)),anchor=dict(calls=1,usd=.001),
                              total=dict(calls=50,usd=.015),branches=9,cumulative=dict(calls=calls,usd=usd))
    assert accounting(ledger,ext)["total"] == dict(calls=1886,usd=usd)
    doc["cumulative"]["calls"] -= 1
    with pytest.raises(ValueError,match="Nonconsecutive"):
        accounting(ledger,ext)
