import csv
from collections import defaultdict

from .audit import ARMS, HERE, read


def test_paired_pilot_ledger():
    with (HERE / "episodes.csv").open(encoding="utf8") as f:
        rows = list(csv.DictReader(f))
    with (HERE / "requests.csv").open(encoding="utf8") as f:
        events = list(csv.DictReader(f))
    expected = {(c["issue"], a) for c in read(HERE/"cases.json") for a in ARMS}
    assert len(rows) == len(expected) == 15
    assert len(events) == len({r["request"] for r in events})
    grouped = defaultdict(list)
    for event in events:
        grouped[event["issue"], event["arm"]].append(event)
        plain = int(event["prompt"]) - int(event["cached"]) - int(event["writes"])
        assert plain >= 0 and int(event["reasoning"]) <= int(event["output"])
        assert int(event["nano"]) == (100 * plain + 10 * int(event["cached"]) + 125 * int(event["writes"])
                                      + 125 * int(event["extended"]) + 500 * int(event["output"]))
    assert set(grouped) == {(r["issue"], r["arm"]) for r in rows} == expected
    for row in rows:
        calls = grouped[row["issue"], row["arm"]]
        assert len(calls) == int(row["calls"])
        for k in ("nano", "reasoning", "output", "prompt", "cached", "writes", "extended"):
            assert int(row[k]) == sum(int(c[k]) for c in calls)
        rejected = [c for c in calls if c["action"] == "format_error"]
        assert len(rejected) == int(row["format_errors"])
        assert int(row["format_nano"]) == sum(int(c["nano"]) for c in rejected)
        fix, old = (tuple(map(int, row[k].split("/"))) for k in ("fix", "regression"))
        assert fix[1] > 0
        assert (row["resolved"] == "True") == (fix[0] == fix[1] and old[0] == old[1])
