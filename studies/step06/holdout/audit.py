"""Join all four holdout shards, preserve interruptions, and reconcile metered usage."""
from __future__ import annotations

import argparse
from pathlib import Path
import json
from ..live.audit import receipts, read, index, lines, require, CONFIG, ARMS
from ..live import prompting
from ..observations import digest
from ..live.campaign import cohorts, write_csv
from ..live.compare import compare, table
from ..live.publish import checks

HERE = Path(__file__).parent


# Logical batch IDs and the balanced order are frozen in allocation.json. Five whole
# Matplotlib cases were moved before generation to keep space for the official images.
PLACEMENT = {
    "matplotlib__matplotlib-23412": "llm-router-1",
    "matplotlib__matplotlib-22871": "llm-router-2",
    "matplotlib__matplotlib-24149": "llm-router-4",
    "matplotlib__matplotlib-24570": "llm-router-1",
    "matplotlib__matplotlib-24627": "llm-router-2",
}


def audit(root, partial=False):
    spec = read(HERE/"allocation.json")
    hub = root/"deepswe"
    manifest = read(hub/"manifest.json")
    reference = prompting.configure(read(hub/"reference.json"), prompting.validate(manifest))
    require(manifest["config_sha256"] == CONFIG and not manifest["public_targets"], "Unrecognized policy")
    for key in ("model", "config_sha256", "public_targets", "limits", "output_limit", "task", "system", "action",
                "progress_policy", "progress_version", "forecast_rates", "profiles"):
        require(manifest[key] == reference[key], "Run conditions changed")
    cases = spec["cases"]
    require(len(cases) == len(set(c["issue"] for c in cases)) == 36 and
            set(manifest["cases"]) == {c["issue"] for c in cases} and
            not set(spec["excluded"]).intersection(manifest["cases"]), "Task selection")
    ledger = index(lines(hub/"fleet/routing.jsonl"))
    ordinal = {digest(k): i for i,k in enumerate(ledger, 1)}
    rows, events, scored = [], [], set()
    for c in cases:
        iid = c["issue"]
        host = PLACEMENT.get(iid, c["host"])
        side = root/host
        if partial and not (side/"pins"/(iid+".json")).is_file():
            continue
        pin = read(side/"pins"/(iid+".json"))
        require(all(pin[k] == v for k, v in c.items()) and pin["environment"]["base_commit"] == c["base_commit"]
                and read(side/"manifest.json") == manifest and read(side/"probe.json")["ok"], "Deployment drift")
        problems = set()
        for arm in ARMS:
            home, iteration = side, 0
            while True:
                verdict = home/"scores"/arm/(iid+".json")
                if partial and not verdict.is_file():
                    break
                require(verdict not in scored, "Duplicate judgment")
                scored.add(verdict)
                plan = manifest if not iteration else dict(manifest, run_id=home.name)
                row, charges = receipts(home, plan, pin, arm, ledger, logs=side)
                problems.add(row["problem"])
                rows.append(dict(row, host=host, iteration=iteration))
                events.extend(dict(x, iteration=iteration, receipt_order=ordinal.get(x["request"], "")) for x in charges)
                if not row["transport"]:
                    break
                key = lines(home/"runs"/arm/iid/"attempts.jsonl")[-1]["calibration_id"]
                require(len(key) == 32 and all(c in "0123456789abcdef" for c in key), "Bad recovery ID")
                home = side/"recovery"/key
                iteration += 1
        require(len(problems) <= 1, "Different problem text across arms")
    require(len(set(x["request"] for x in events)) == len(events), "Duplicate attempt")
    if not partial:
        require(not ledger, "Unassigned gateway receipts")
        verify_order(rows, events, cases)
        for pattern in ("*/runs/*/*/result.json", "*/recovery/*/runs/*/*/result.json"):
            for p in root.glob(pattern):
                require(p.parents[3]/"scores"/p.parents[1].name/(p.parent.name+".json") in scored, "Unscored run")
        require(sum(not x["iteration"] for x in rows) == 144, "Missing original episode")
    return rows, events


def verify_order(rows, events, cases):
    """Validate actual gateway order independently of the arm labels on the runs."""
    plan = {c["issue"]: c for c in cases}
    for x in rows:
        c = plan[x["issue"]]
        require(x["position"] == c["order"].index(x["arm"])+1 and x["host"] == PLACEMENT.get(x["issue"], c["host"]),
                "Assignment differs from plan")
    sequence = []
    for e in events:
        require((e["receipt_order"] == "") == (e["detail"] == "transport"), "Unlinked receipt")
        if e["receipt_order"] != "":
            sequence.append((int(e["receipt_order"]), e))
    latest = {}
    for n, (order, e) in enumerate(sorted(sequence, key=lambda item: item[0]), 1):
        require(order == n, "Repeated or skipped receipt")
        if int(e["iteration"]):
            continue
        iid = e["issue"]
        position = plan[iid]["order"].index(e["arm"])
        require(latest.get(iid, 0) <= position, "Observed arm order differs from plan")
        latest[iid] = position


def paired(rows):
    for iid, block in table(rows).items():
        a = block["base"]
        for arm in ARMS[1:]:
            b = block[arm]
            yield dict(issue=iid, arm=arm, base_pass=a["resolved"], arm_pass=b["resolved"],
                       base_nano=a["nano"], arm_nano=b["nano"], saving_nano=a["nano"]-b["nano"],
                       fewer_calls=a["calls"]-b["calls"], pass_change=int(b["resolved"])-int(a["resolved"]),
                       base_repeat=a["iteration"], arm_repeat=b["iteration"])


def export(root, dest):
    rows, events = audit(root)
    groups, outlay = cohorts(rows)
    report = {k: compare(s) for k, s in groups.items() if s}
    report.update(outlay=outlay, ledger=dict(episodes=len(rows), calls=len(events),
                  known_nano=sum(x["nano"] for x in events if x["nano"] is not None),
                  missing=sum(x["nano"] is None for x in events)))
    require(report["complete"]["complete_prices"] and report["complete"]["paired_tasks"] == 36,
            "Incomplete clean sample")
    dest.mkdir(parents=True, exist_ok=False)
    write_csv(dest/"episodes.csv", rows)
    write_csv(dest/"events.csv", events)
    write_csv(dest/"checks.csv", checks(root, rows))
    write_csv(dest/"pairs.csv", list(paired(groups["complete"])))
    (dest/"final_info.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf8")
    print(report["ledger"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("source", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    export(args.source, args.out)
