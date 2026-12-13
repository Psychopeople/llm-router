"""Audit a complete or in-progress collection of the four generation hosts without network access."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from ..observations import require
from .audit import fingerprint, index, lines, read, receipts, settings
from .compare import compare
from .design import ARMS
from .fleet import SHARDS
from .prompting import GUIDANCE

# Complete six-file release list from the original 18-task run at 229bd45.
LEGACY_RELEASE = "de78bded91475b96999c6a81ed916d12867ca68103128c2e1ccd40138ce46a19"


def validate(side, manifest, schedule, indices, baseline):
    require(read(side/"manifest.json") == manifest and read(side/"versions.json") == read(baseline/"versions.json")
            and read(side/"probe.json")["ok"], "Different deployment")
    cases = [schedule[j-1] for j in indices]
    if side != baseline:
        expected = dict(name=side.name, ids=list(indices), cases=[c["issue"] for c in cases])
        require(read(side/"shard.json") == expected, "Changed task allocation")
    require((side/"frozen.sha256").read_bytes() == (baseline/"frozen.sha256").read_bytes(), "Different release")
    release = side/"frozen.sha256"
    historical = fingerprint(release) == LEGACY_RELEASE
    if historical:
        require("prompt_profile" not in manifest, "Historical release did not support prompt profiles")
    files = set()
    for line in release.read_text().splitlines():
        sha, path = line.split()
        if historical and path == "live/experiment.py":
            # Its exact prior digest is pinned by LEGACY_RELEASE. All other files are unchanged.
            continue
        item = Path(path)
        require(path.startswith("live/") and ".." not in item.parts and
                (len(item.parts) == 2 or item.parent == Path("live/prompts")) and
                fingerprint(Path(__file__).parent.parent/item) == sha, "Changed protocol")
        files.add(path)
    if not historical:
        required = ("design.py", "experiment.py", "__init__.py", "review.py", "search.py", "plan.json",
                    "prompting.py", "prompts/swebench.yaml")
        guidance = GUIDANCE.get(manifest.get("prompt_profile"))
        if guidance:
            required += ("prompts/" + guidance,)
        require({"live/" + f for f in required} <= files, "Incomplete release")
    return cases


def audit_fleet(home, *, partial=False):
    hub = home/"deepswe"
    manifest, spec = settings(hub)
    ledger = index(lines(hub/"routing.jsonl")+lines(hub/"fleet/routing.jsonl"))
    rows, events, consumed, problems = [], [], set(), {}
    for host, indices in SHARDS.items():
        side = home/host
        cases = validate(side, manifest, spec["cases"], indices, hub)
        for case in cases:
            iid = case["issue"]
            for arm in ARMS:
                source, iteration = side, 0
                while True:
                    score = source/"scores"/arm/(iid+".json")
                    if partial and not score.is_file():
                        break
                    plan = manifest if source == side else dict(manifest, run_id=source.name)
                    row, requests = receipts(source, plan, case, arm, ledger, logs=side)
                    require(problems.setdefault(iid, row["problem"]) == row["problem"], "Different problem statement")
                    require(score not in consumed, "Duplicate judgment")
                    consumed.add(score)
                    rows.append(dict(row, host=host, iteration=iteration))
                    events.extend(dict(r, iteration=iteration) for r in requests)
                    if not row["transport"]:
                        break
                    key = lines(source/"runs"/arm/iid/"attempts.jsonl")[-1]["calibration_id"]
                    require(len(key) == 32 and all(x in "0123456789abcdef" for x in key), "Bad interruption ID")
                    source = side/"recovery"/key
                    iteration += 1
    require(len(events) == len({r["request"] for r in events}), "Reused request ID")
    if not partial:
        for pattern in ("*/runs/*/*/result.json", "*/recovery/*/runs/*/*/result.json"):
            for p in home.glob(pattern):
                require(p.parents[3]/"scores"/p.parents[1].name/(p.parent.name+".json") in consumed,
                        "Unexpected or unscored episode")
        require(not ledger and sum(r["iteration"] == 0 for r in rows) == len(spec["cases"])*4 == 72,
                "Unpaired arm or unassigned model receipt")
    return rows, events


def cohorts(rows):
    original = [r for r in rows if not r["iteration"]]
    complete = [r for r in rows if not r["transport"]]
    interrupted = {r["issue"] for r in rows if r["transport"]}
    intact = [r for r in original if r["issue"] not in interrupted]
    for arm in ARMS:
        initial = {r["issue"] for r in original if r["arm"] == arm}
        terminal = {r["issue"] for r in complete if r["arm"] == arm}
        require(initial == terminal, "Missing recovery")
    overhead = {}
    for arm in ARMS:
        subset = [r for r in rows if r["arm"] == arm]
        overhead[arm] = dict(total_nano=sum(r["nano"] for r in subset),
                             interrupted_nano=sum(r["nano"] for r in subset if r["transport"]),
                             requests=sum(r["calls"] for r in subset), unknown=sum(r["unknown"] for r in subset),
                             extra_episodes=sum(r["iteration"] > 0 for r in subset))
    return {"first": original, "complete": complete, "intact": intact}, overhead


def write_csv(path, rows):
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("x", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def export(snapshots, dest):
    rows, events = audit_fleet(snapshots)
    groups, overhead = cohorts(rows)
    report = {name: compare(values) for name, values in groups.items() if values}
    report.update(outlay=overhead, ledger=dict(episodes=len(rows), calls=len(events),
                  known_nano=sum(r["nano"] for r in events if r["nano"] is not None),
                  missing=sum(r["nano"] is None for r in events)))
    require(report["ledger"]["known_nano"] == sum(r["nano"] for r in rows), "Incomplete event ledger")
    dest.mkdir(parents=True, exist_ok=True)
    write_csv(dest/"episodes.csv", rows)
    write_csv(dest/"events.csv", events)
    (dest/"final_info.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf8")
    return report


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("snapshots", type=Path)
    args.add_argument("out", type=Path)
    cli = args.parse_args()
    print(export(cli.snapshots, cli.out)["ledger"])
