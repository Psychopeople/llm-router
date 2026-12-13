"""Check the frozen sample and paired estimators without a gateway, Docker or credentials."""
from collections import Counter
import json

import pytest

from .cohort import HERE, allocation
from .compare import Pair, bootstrap, effect, exact, load_pairs, summarize


def test_allocation():
    cases = allocation()
    assert cases == json.loads((HERE / "cases.json").read_text())
    assert len(cases) == len({c["issue"] for c in cases}) == 24
    assert len({c["issue"].rsplit("-", 1)[0] for c in cases}) == 5
    assert all(sorted(c["order"]) == ["P2", "P3"] for c in cases)
    counts = Counter((c["host"], c["order"][0]) for c in cases)
    assert len(counts) == 6 and set(counts.values()) == {4}
    pilot = json.loads((HERE.parent / "pilot/cases.json").read_text())
    assert not {c["issue"] for c in pilot} & {c["issue"] for c in cases}


def test_ratio_of_totals_and_switches():
    pairs = [Pair("a", "P2", 100, 50, 0, 1), Pair("b", "P3", 20, 40, 1, 1)]
    assert effect(pairs) == (25, 50)
    r = summarize(pairs)
    assert r["both"] == r["p3_only"] == r["p3_cheaper"] == r["p2_cheaper"] == 1
    assert r["p2_only"] == r["neither"] == 0
    assert exact(0, 0) == exact(2, 2) == 1
    assert exact(0, 6) == exact(6, 0) == 0.03125
    assert bootstrap(pairs, 500) == {"saved_pct": [-100, 50], "pass_delta_pp": [0, 100]}


def test_pilot_matches_prior_receipts():
    pilot = HERE.parent / "native/episodes.csv"
    with pytest.raises(ValueError):
        load_pairs(pilot)
    r = summarize(load_pairs(pilot, pilot=True))
    assert (r["n"], r["p2_nano"], r["p3_nano"]) == (5, 27413435, 25754125)
    assert (r["both"], r["p2_only"], r["p3_only"], r["neither"]) == (2, 0, 1, 2)


@pytest.mark.parametrize("other", ["", "P2,x,a,b,h,1,1", "P3,x,a,c,h,2,0", "P3,x,a,b,h,2,3"])
def test_reject_incomplete_duplicate_mismatched_or_invalid(tmp_path, other):
    path = tmp_path / "test.csv"
    path.write_text("arm,issue,problem,image,host,nano,resolved\nP2,x,a,b,h,1,1\n" + other)
    with pytest.raises(ValueError):
        load_pairs(path)
