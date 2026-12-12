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
