import pytest

from ..live.design import read
from .audit import HERE, check_design, summary


def test_five_cases_are_paired_and_do_not_overlap_prior_step06_cohorts():
    cases = read(HERE/"cases.json")
    check_design(cases)
    prior = {case["issue"] for source in ("live/plan.json", "holdout/allocation.json")
             for case in read(HERE.parent/source)["cases"]}
    assert not prior.intersection(c["issue"] for c in cases)
    assert len({c["issue"].split("__")[0] for c in cases}) == 5
    with pytest.raises(ValueError, match="duplicate prompt"):
        check_design([dict(c, order=["P2", "P2", "P3"]) for c in cases])


def test_counts_failed_calls_and_rejects_unpaired_panel():
    rows = [dict(issue=c["issue"], arm=arm, nano=9, resolved=i == 0, calls=2,
                 prompt=4, cached=1, output=2, reasoning=1, format_errors=1)
            for i, c in enumerate(read(HERE/"cases.json")) for arm in c["order"]]
    totals = summary(rows)
    assert all(t["nano"] == 45 and t["calls"] == 10 and t["resolved"] == 1 for t in totals.values())
    with pytest.raises(ValueError):
        summary(rows[:-1] + [rows[0]])
