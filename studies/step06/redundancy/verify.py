"""Reconcile every step against the portable Step 06 request tables. No snapshots required."""
from __future__ import annotations

from .attribute import BUCKETS, summarize
from .reader import HERE, SETS, read, read_csv, decode, bill, require

TEXT = ("round", "issue", "arm", "request", "kind", "detail", "bucket")


def read_steps(folder):
    return [{k: (x if k in TEXT else float(x) if k=="overlap" else int(x)) for k,x in row.items()}
            for row in read_csv(folder/"steps.csv")]


def verify(folder):
    rows = read_steps(folder)
    expected = {}
    for name in SETS:
        ref = HERE.parent/name/"evidence"
        runs = [decode(r) for r in read_csv(ref/"episodes.csv")]
        included = {(r["issue"],r["arm"],r["iteration"]):r for r in runs if not r["transport"]}
        for e in read_csv(ref/"events.csv"):
            run = included.get((e["issue"],e["arm"],int(e["iteration"])))
            if run:
                key = e["request"]
                require(key not in expected,"Duplicated event")
                usage = bill(e)
                expected[key] = (name,e["issue"],e["arm"],int(run["resolved"]),int(e["step"]),int(e["attempt"]),
                                 e["detail"],usage["nano"],usage["output"],usage["reasoning"])
    for row in rows:
        require(expected.pop(row["request"],None) == tuple(row[k] for k in
                "round issue arm resolved step attempt detail nano output reasoning".split()),"Unmatched usage")
        require(row["bucket"] in (*BUCKETS,"other"),"Unknown label")
        require(not row["prior"] or row["prior"] < row["ordinal"],"Invalid prior step")
        require(row["bucket"]!="terminal_reject" or
                (row["terminal"] and row["kind"]=="format_error" and not row["submit"]), "Incorrect terminal label")
        require(not (row["pure_miss"] and row["wrong_path"]),"Duplicate probe saving")
        require(not row["pure_miss"] or (row["no_pytest"] and not row["changed"]), "Mixed step")
    require(not expected, "Missing paid requests")
    result = summarize(rows)
    require(read(folder/"summary.json")==result,"Summary changed")
    return result["pooled"]["all"]


if __name__=="__main__":
    import sys
    from pathlib import Path
    print(verify(Path(sys.argv[1]) if len(sys.argv)>1 else HERE/"evidence"))
