"""Reconcile every native attempt, model receipt and SWE-bench verdict in the 24 pairs."""
import argparse
import csv
from pathlib import Path

import yaml

from ..live.audit import CONFIG, fingerprint, index, lines, read, require
from ..native.audit import check_episode, OFFICIAL
from .cohort import allocation, HERE
from .interruptions import reconcile


def audit(root):
    cases = read(HERE / "cases.json")
    require(cases == allocation(), "Allocation changed")
    hub = root / "deepswe"
    manifest = read(hub / "manifest.json")
    refs = read(root / "reference.json")
    require(manifest["config_sha256"] == CONFIG and not manifest["public_targets"]
            and set(manifest["cases"]) == set(refs) == {c["issue"] for c in cases}, "Unexpected gateway plan")
    template = root / "swebench.yaml"
    require(fingerprint(template) == OFFICIAL, "Unknown mini template")
    default = yaml.safe_load(template.read_bytes())
    ledger = index(lines(hub / "fleet/routing.jsonl"))
    order = {key: i for i, key in enumerate(ledger)}
    interrupted = reconcile(root, cases, ledger, order)
    episodes, events = [], []
    for case in cases:
        iid = case["issue"]
        node = root / case["host"]
        require(read(node / "manifest.json") == manifest and read(node / "pilot/cases.json") == cases,
                "Different worker plan")
        require(refs[iid]["base_commit"] == case["base_commit"], "Base commit changed")
        reference = dict(refs[iid], image=case["image"])
        pos = -1
        for arm in case["order"]:
            row, calls = check_episode(node, case, arm, reference, default, ledger, order)
            require(calls, "Missing model calls")
            for call in calls:
                require(call["sequence"] > pos, "Execution order changed")
                pos = call["sequence"]
            episodes.append(row)
            events.extend(calls)
    lost_calls = sum(row["receipt"] for row in interrupted)
    require(not ledger and len(episodes) == 48 and len(order) == len(events) + lost_calls,
            "Incomplete reconciliation")
    return episodes, sorted(events, key=lambda r: r["sequence"]), interrupted


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshots", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    episodes, events, interrupted = audit(args.snapshots)
    args.destination.mkdir(parents=True, exist_ok=False)
    for name, rows in (("episodes", episodes), ("requests", events), ("interrupted", interrupted)):
        if not rows:
            continue
        with (args.destination / (name + ".csv")).open("x", encoding="utf8", newline="") as f:
            writer = csv.DictWriter(f, rows[0].keys(), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    print(f"Verified {len(episodes)} episodes, {len(events)} requests, {len(interrupted)} partial attempts")


if __name__ == "__main__":
    main()
