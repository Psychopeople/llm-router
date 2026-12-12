from collections import Counter

import pytest

from training.effort_pilot.prepare import EFFORTS, fingerprint, write
from .design import assignment, build, choose, plan_at, point_key


def test_population(tmp_path):
    plan = build()
    assert fingerprint(plan) == "d7f43b3a067e35a7f4413b972c4cc11694afcc9ae29e9ec0429e205676047dc9"
    assert len(plan["exclude"]) == 29
    queue = [assignment(r, r["position"]) for r in plan["cases"].values() if r["planned"] != "reserve"]
    assert len({r["iid"] for r in queue} - set(plan["exclude"])) == 32
    assert Counter(r["split"] for r in queue) == {"validation": 8, "train": 24}
    assert set(Counter(r["repository"] for r in queue if r["split"] == "validation").values()) == {2}
    points = {}
    for r in queue:
        for phase, orders in r["order"].items():
            assert orders[0] != orders[1]
            for repeat, order in enumerate(orders[:1+(phase == r["repeat"])], 1):
                pid = point_key(r["job"], phase, repeat)
                assert set(order) == set(EFFORTS)
                points[pid] = order
    assert len(points) == 96
    (tmp_path/"dataset").mkdir()
    plan["requests"] *= 2
    write(tmp_path/"dataset/plan.json", plan)
    with pytest.raises(ValueError):
        plan_at(tmp_path)


def test_locked_slots():
    data = build()["cases"]
    with pytest.raises(ValueError):
        assignment(data["G101"], 3)
    with pytest.raises(ValueError):
        assignment(data["G109"], 9)
    for k in ("slot", "order", "split", "repeat", "serial"):
        assert assignment(data["G109"], 3)[k] == assignment(data["G103"], 3)[k]


def test_causal_selection():
    obs = dict(tests="unknown", kind="observation", exit_code=0, changed=False, checks=[])
    assert choose([obs]*2, False) == ("early", "initial_context")
    assert choose([obs]*3, True) is None
    assert choose([obs]*6, True) is None
    assert choose([obs]*7, True) == ("later", "extended_search")
    assert choose([obs]*3+[dict(obs, tests="failed", changed=True)], True) == ("later", "failed_check")
    assert choose([obs]*2+[dict(obs, changed=True), obs], True) == ("later", "workspace_changed")
