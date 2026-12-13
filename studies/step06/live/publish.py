"""Publish portable aggregate files and an offline viewer. No prompts, code, API keys or raw test output."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .audit import read, require
from .campaign import audit_fleet, cohorts, write_csv
from .compare import compare, table
from .crosscheck import verify, summarize
from .design import ARMS


def checks(home, rows):
    result = []
    for r in rows:
        side = home/r["host"]
        arm, iid = r["arm"], r["issue"]
        for _ in range(r["iteration"]):
            path = side/"runs"/arm/iid/"attempts.jsonl"
            key = json.loads(path.read_bytes().splitlines()[-1])["calibration_id"]
            side = home/r["host"]/"recovery"/key
        grade = read(side/"scores"/arm/(iid+".json"))
        data = {k: r[k] for k in ("arm", "issue", "iteration", "patch", "resolved", "status")}
        data.update(outcome=grade["outcome"], transcript=grade.get("output"), script=grade.get("script"))
        if grade["grade_id"]:
            log = home/r["host"]/"evaluation/logs/run_evaluation"/grade["grade_id"]/arm/iid/"report.json"
            checksum = summarize(read(log)[iid])
            require(checksum["resolved"] == r["resolved"], "Result changed")
            data.update(report=checksum["sha256"])
            for key, (ok, n) in grade["tests"].items():
                data[key] = f"{ok}/{n}"
        result.append(data)
    return result


def display(snapshots, out, parsed):
    report = read(out/"final_info.json")
    rows, _ = audit_fleet(snapshots)
    checked = verify(snapshots, read(parsed))
    require(checked == sum(x["submitted"] for x in rows), "Independent check missing")
    groups, overhead = cohorts(rows)
    require(overhead == report["outlay"], "Wrong cohort")
    for name, subset in groups.items():
        require(compare(subset) == report[name], "Inconsistent summaries")
    tests = checks(snapshots, rows)
    write_csv(out/"checks.csv", tests)
    pairs = []
    for iid, by_arm in table(groups["complete"]).items():
        for arm in ARMS[1:]:
            a, b = by_arm["base"], by_arm[arm]
            pairs.append(dict(issue=iid, arm=arm, base_pass=a["resolved"], arm_pass=b["resolved"],
                              base_nano=a["nano"], arm_nano=b["nano"], saving_nano=a["nano"]-b["nano"],
                              fewer_calls=a["calls"]-b["calls"], pass_change=int(b["resolved"])-int(a["resolved"]),
                              base_repeat=a["iteration"], arm_repeat=b["iteration"]))
    write_csv(out/"pairs.csv", pairs)
    model = read(Path(__file__).with_name("plan.json"))["model"]
    payload = dict(summary=report, episodes=rows, tests=tests, verified=checked, model=model)
    render(payload, out/"index.html")


def render(payload, path):
    template = Path(__file__).with_name("report.html").read_text(encoding="utf8")
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    require(template.count("__DATA__") == 1, "Incorrect viewer template")
    path.write_text(template.replace("__DATA__", data), encoding="utf8")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshots", type=Path)
    cli.add_argument("out", type=Path)
    cli.add_argument("parsed", type=Path)
    args = cli.parse_args()
    display(args.snapshots, args.out, args.parsed)
