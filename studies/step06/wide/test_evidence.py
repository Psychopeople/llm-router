"""Independent checks on the shareable request, attempt and task tables."""
from collections import defaultdict
import csv

from ..native.audit import TOTALS
from .cohort import allocation, HERE
from .compare import load_pairs
from .view import render


def rows(name):
    with (HERE / (name + ".csv")).open(encoding="utf8") as f:
        return list(csv.DictReader(f))


def test_request_and_verdict_evidence():
    episodes, calls, interrupted = map(rows, ("episodes", "requests", "interrupted"))
    cases = allocation()
    expected = [(c["issue"], arm) for c in cases for arm in c["order"]]
    assert [(r["issue"], r["arm"]) for r in episodes] == expected
    assert len(load_pairs(HERE / "episodes.csv")) == 24
    assert len(calls + interrupted) == len({r["request"] for r in calls + interrupted})
    receipts = calls + [r for r in interrupted if r["receipt"] == "1"]
    assert sorted(int(r["sequence"]) for r in receipts) == list(range(len(receipts)))
    assert len(receipts) == 667 and sum(int(r["nano"]) for r in receipts) == 267373295
    assert len(calls) == 608 and len({r["issue"] for r in interrupted}) == 9
    assert sum(int(r["nano"] or 0) for r in interrupted) == 27191165
    assert sum(r["outcome"] == "error" for r in interrupted) == 9
    assert all(r["outcome"] == "error" and not r["nano"] for r in interrupted if not int(r["receipt"]))
    assert len({r["request"] for r in interrupted if r["outcome"] == "error" and r["receipt"] == "1"}) == 1
    grouped = defaultdict(list)
    for item in calls:
        grouped[item["issue"], item["arm"]].append(item)
        prompt, reads, writes, extended, output = (int(item[k]) for k in
                                                    ("prompt", "cached", "writes", "extended", "output"))
        assert int(item["nano"]) == (100 * (prompt - reads - writes) + 10 * reads
                                     + 125 * (writes + extended) + 500 * output)
    for row in episodes:
        group = grouped.pop((row["issue"], row["arm"]))
        assert len(group) == int(row["calls"])
        assert [r["progress"] for r in group] == ["initial"] + ["accepted"] * (len(group) - 1)
        assert all(int(row[k]) == sum(int(c[k]) for c in group) for k in TOTALS)
        if row["fix"]:
            fix, reg = (tuple(map(int, row[k].split("/"))) for k in ("fix", "regression"))
            assert fix[1] > 0 and int(row["resolved"]) == int(fix[0] == fix[1] and reg[0] == reg[1])
        else:
            assert row["resolved"] == "0"
    assert not grouped


def test_standalone_chart_matches_csv():
    assert render(HERE) == (HERE / "comparison.html").read_text(encoding="utf8")
