"""Check the published ledgers without access to Docker, SSH or the raw trajectories."""
from collections import defaultdict
import csv
from pathlib import Path

from .audit import TOTALS


HERE = Path(__file__).parent


def data(path):
    with path.open(encoding="utf8") as f:
        return list(csv.DictReader(f))


def test_paired_results():
    previous = {(r["issue"], r["arm"]): r for r in data(HERE.parent / "pilot/episodes.csv")}
    rows = data(HERE / "episodes.csv")
    events = data(HERE / "requests.csv")
    assert len(rows) == len(previous) == 15
    assert len(events) == len({c["request"] for c in events})
    assert sorted(int(c["sequence"]) for c in events) == list(range(len(events)))
    grouped = defaultdict(list)
    for c in events:
        grouped[c["issue"], c["arm"]].append(c)
        uncached = int(c["prompt"]) - int(c["cached"]) - int(c["writes"])
        assert uncached >= 0 and int(c["extended"]) <= int(c["writes"])
        assert int(c["reasoning"]) <= int(c["output"])
        assert int(c["nano"]) == (100 * uncached + 10 * int(c["cached"]) + 125 * int(c["writes"])
                                  + 125 * int(c["extended"]) + 500 * int(c["output"]))
        assert 0 <= int(c["executed"]) <= int(c["requested"])
        assert int(c["multi"]) == int(int(c["executed"]) > 1)
        assert int(c["format_nano"]) == int(c["format_errors"]) * int(c["nano"])
    for row in rows:
        key = row["issue"], row["arm"]
        pilot = previous.pop(key)
        assert all(row[k] == pilot[k] for k in ("host", "image", "problem"))
        calls = grouped.pop(key)
        assert len(calls) == int(row["calls"]) <= 30
        assert [c["progress"] for c in calls] == ["initial"] + ["accepted"] * (len(calls) - 1)
        assert all(int(row[k]) == sum(int(c[k]) for c in calls) for k in TOTALS)
        if row["status"] == "Submitted":
            fix, reg = (tuple(map(int, row[k].split("/"))) for k in ("fix", "regression"))
            assert fix[1] > 0 and int(row["resolved"]) == int(fix[0] == fix[1] and reg[0] == reg[1])
        else:
            assert row["resolved"] == "0"
    assert not previous and not grouped
