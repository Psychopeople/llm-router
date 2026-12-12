from collections import Counter

import pytest

from .design import build, assignment, choose
from .extension import capacity, build_extension, for_job, activate
from training.effort_pilot.prepare import fingerprint, write


def test_separate_resource_gated_plan(tmp_path):
    assert capacity({"calls":3200,"usd":1.1}) == 6
    assert capacity({"calls":3201,"usd":1.1}) == 4
    assert capacity({"calls":3500,"usd":2.6}) == 0
    assert capacity({"calls":3801,"usd":.81}) == 0
    plan = build_extension(dict(calls=0,usd=0.))
    assert fingerprint(plan) == "0626cf756f786b1b938628af74c440ffba10130540efc180559d14453a4db60c"
    assert Counter(r["planned"] for r in plan["cases"].values()) == {"train":8,"validation":4,"reserve":6}
    assert not ({r["iid"] for r in plan["cases"].values()} & {r["iid"] for r in build()["cases"].values()})
    with pytest.raises(ValueError):
        assignment(plan["cases"]["G508"],7)
    with pytest.raises(FileNotFoundError):
        for_job(tmp_path,"G501")


def test_activation_requires_primary_ledger(tmp_path):
    plan = build()
    (tmp_path/"dataset").mkdir()
    write(tmp_path/"dataset/plan.json",plan)
    with pytest.raises(ValueError):
        activate(tmp_path)
    for raw in (r for r in plan["cases"].values() if r["planned"] != "reserve"):
        case = assignment(raw,raw["position"])
        target = tmp_path/"jobs"/case["job"]
        target.mkdir(parents=True)
        i = case["serial"]+1
        write(target/"generated.json",dict(plan=fingerprint(plan),case=case,total=dict(calls=100,usd=.01),
                                          cumulative=dict(calls=100*i,usd=.01*i)))
    activate(tmp_path)
    assert for_job(tmp_path,"G101") == plan
    ext = for_job(tmp_path,"G501")
    assert ext["active_per_repository"] == 6
    with pytest.raises(FileExistsError):
        activate(tmp_path)


def test_later_window_does_not_replace_primary():
    h = dict(tests="unknown",kind="observation",exit_code=0,changed=False,checks=[])
    window = (6,9,12)
    assert choose([h]*2,False)[0] == "early"
    assert choose([h]*2,False,window) is None
    assert choose([h]*6,False,window) == ("early","initial_context")
    assert choose([h]*7,True,window) is None
    assert choose([h]*8+[dict(h,tests="failed")],True,window) == ("later","failed_check")
    assert choose([h]*11,True,window) is None
    assert choose([h]*12,True,window) == ("later","extended_search")


def test_primary_files_independent_of_addition(tmp_path):
    from .dataset import load_split
    root = tmp_path/"dataset"
    (root/"train").mkdir(parents=True)
    write(root/"plan.json",build())
    (root/"train/G501.json").write_text("must never be parsed by primary training")
    with pytest.raises(ValueError,match="Incomplete split"):
        load_split(tmp_path,"train",primary_only=True)


def test_ledger_crosses_campaign_boundary():
    from .assessment import accounting
    ledger = {}
    for i in [*range(32),*range(32,38),*range(40,46)]:
        n = len(ledger)+1
        ledger[str(i)] = dict(case=dict(serial=i,job=str(i)),total=dict(calls=70,usd=.01),
                              anchor=dict(calls=2,usd=.001),cumulative=dict(calls=70*n,usd=n*.01),branches=9)
    ext = build_extension(dict(calls=2240,usd=.32))
    assert accounting(ledger,ext)["total"]["calls"] == 44*70
    with pytest.raises(ValueError):
        accounting(ledger)
    with pytest.raises(ValueError):
        accounting(ledger, build_extension(dict(calls=2239,usd=.32)))
