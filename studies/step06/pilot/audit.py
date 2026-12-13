"""Reconcile the three prompts with the gateway ledger and official results."""
import argparse
import csv
from pathlib import Path

from ..live.audit import CONFIG, index, lines, read, receipts, require
from ..live.prompting import configure, validate

HERE = Path(__file__).parent
ARMS = {"P2": "official", "P3": "official-devskills", "P4": "official-openai"}


def check_design(cases):
    require(len(cases) == len({c["issue"] for c in cases}) == 5, "Expected five distinct issues")
    require(all(sorted(c["order"]) == sorted(ARMS) for c in cases), "Missing or duplicate prompt")
    for arm in ARMS:
        positions = [c["order"].index(arm) for c in cases]
        require(sorted(positions.count(i) for i in range(3)) == [1, 2, 2], "Unbalanced order")


def audit(root):
    cases = read(HERE/"cases.json")
    check_design(cases)
    hub = root/"deepswe"
    baseline = read(hub/"manifest.json")
    require(validate(baseline) == "legacy" and baseline["config_sha256"] == CONFIG
            and not baseline["public_targets"], "Unexpected gateway configuration")
    ledger = index(lines(hub/"fleet/routing.jsonl"))
    ordinal = {k: i for i, k in enumerate(ledger)}
    rows, events = [], []
    expected = set()
    for case in cases:
        iid = case["issue"]
        node = root/case["host"]
        pin = read(node/"pins"/(iid+".json"))
        require(all(pin[k] == v for k, v in case.items()) and
                pin["environment"]["base_commit"] == case["base_commit"], "Changed issue or environment")
        local = read(node/"manifest.json")
        # Only the unused Matplotlib assignment changed after the image disappeared.
        remap = {"matplotlib__matplotlib-25311": "matplotlib__matplotlib-25122"}
        ignored = {"cases", "order", "instance_ids"}
        require({k: v for k, v in local.items() if k not in ignored} ==
                {k: v for k, v in baseline.items() if k not in ignored}, "Different run settings")
        require(iid in local["cases"] and {remap.get(k, k) for k in local["cases"]} ==
                {c["issue"] for c in cases}, "Unexpected task substitution")
        hashes = set()
        last = -1
        for arm in case["order"]:
            manifest = read(node/(arm+".json"))
            require(manifest == configure(local, ARMS[arm]), "Different prompt conditions")
            row, calls = receipts(node, manifest, pin, arm, ledger)
            require(not row["unknown"] and not row["transport"] and not row["hint"] and not row["attached"],
                    "Unexpected missing costs, interruptions or extra tools")
            run = node/"runs"/arm/iid
            expected.add(run/"result.json")
            attempts = lines(run/"attempts.jsonl")
            order = [ordinal[x["calibration_id"]] for x in attempts]
            require(order == sorted(order) and order[0] > last, "Wrong order")
            last = order[-1]
            hashes.add(row["problem"])
            score = read(node/"scores"/arm/(iid+".json"))
            counts = score.get("tests", {})
            outputs = [msg["content"] for msg in read(run/(iid+".traj.json"))["messages"] if msg["role"] == "tool"]
            missing_pytest = sum("No module named pytest" in s or "pytest: command not found" in s for s in outputs)
            rows.append(dict(row, host=case["host"], image=pin["environment"]["image"],
                             template=manifest["prompt_sha256"],
                             no_action=sum(x["outcome"] == "format_error" and x["actions_found"] == 0 for x in attempts),
                             missing_pytest=missing_pytest,
                             fix="/".join(map(str, counts.get("FAIL_TO_PASS", []))),
                             regression="/".join(map(str, counts.get("PASS_TO_PASS", [])))))
            events.extend(calls)
        require(len(hashes) == 1, "Issue changed across prompts")
    require(not ledger and set(root.glob("*/runs/*/*/result.json")) == expected, "Unaccounted calls or episodes")
    return rows, events


def summary(rows):
    require(len(rows) == 15 and len({r["issue"] for r in rows}) == 5, "Expected a complete paired panel")
    result = {}
    for arm in ARMS:
        part = [r for r in rows if r["arm"] == arm]
        require(len(part) == 5 and len({r["issue"] for r in part}) == 5, "Missing paired results")
        result[arm] = {key: sum(r[key] for r in part) for key in
                       ("resolved", "nano", "calls", "prompt", "cached", "output", "reasoning", "format_errors")}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    rows, events = audit(args.root)
    print(summary(rows))
    args.destination.mkdir(parents=True, exist_ok=True)
    for name, records in (("episodes", rows), ("requests", events)):
        with (args.destination/(name+".csv")).open("x", encoding="utf8", newline="") as f:
            out = csv.DictWriter(f, fieldnames=list(records[0]), lineterminator="\n")
            out.writeheader()
            out.writerows(records)
