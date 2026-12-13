import csv
import json
from collections import Counter
from pathlib import Path

import pytest

from .audit import verify_order
from .select_cases import select, ORDER


def test_split_disjoint_balanced():
    folder = Path(__file__).parent
    spec = json.loads((folder/"allocation.json").read_bytes())
    old = json.loads((folder.parent/"live"/"plan.json").read_bytes())
    ids = [c["issue"] for c in spec["cases"]]
    assert len(ids) == len(set(ids)) == 36
    assert len(spec["excluded"]) == len(set(spec["excluded"])) == 200
    assert set(spec["excluded"]).isdisjoint(ids)
    assert {x["issue"] for x in old["cases"]} <= set(spec["excluded"])
    assert Counter(x.split("__")[0] for x in ids) == {"sympy":8, "django":16, "matplotlib":8, "psf":4}
    for repo in {x.split("__")[0] for x in ids}:
        group = [x for x in spec["cases"] if x["issue"].startswith(repo+"__")]
        for j in range(4):
            assert Counter(x["order"][j] for x in group) == {arm:len(group)//4 for arm in ORDER[0]}
    with (folder/"population.csv").open(encoding="utf8", newline="") as f:
        inventory = {x["issue"]: x for x in csv.DictReader(f)}
    assert len(inventory) == 500 and set(spec["excluded"]) <= inventory.keys()
    assert select(inventory, set(spec["excluded"])) == spec["cases"]


def test_check_order_with_interleaved_tasks():
    first, second = ORDER[0][:2]
    plan = [dict(issue=i, host="test", order=ORDER[0]) for i in ("a","b")]
    def event(i, arm, n):
        return dict(issue=i, arm=arm, receipt_order=n, iteration=0, detail="action")
    events = [event("a",second,3), event("a",first,1), event("b",first,2)]
    verify_order([], events, plan)
    with pytest.raises(ValueError, match="arm order"):
        verify_order([], events+[event("a",first,4)], plan)
    with pytest.raises(ValueError, match="skipped"):
        verify_order([], events[:-1], plan)
