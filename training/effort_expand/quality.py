"""Verify the deidentified anchor receipts separately from intervention labels and scoring."""
from __future__ import annotations

from collections import Counter, defaultdict
from statistics import median
from pathlib import Path
import argparse

from training.effort_pilot.prepare import check, fingerprint, read, write
from training.effort_pilot.export import recost
from .dataset import load_split, legacy


def count_errors(bad):
    return dict(exceptions=len(bad), timeouts=sum(e["timeout_seconds"] is not None for e in bad))


def truncation(context, gen, samples):
    """Distinguish early task completion from dropped or incomplete interventions."""
    end = context["end"]
    observed = sorted({r["stage"] for r in samples})
    check(end["status"] in ("Captured","Submitted","TimeExceeded","LimitsExceeded","RepeatedFormatError")
          and (end["status"] == "Captured") == (observed == ["early","later"]),
          "Stopped episode and captured states disagree")
    if end["status"] == "Captured":
        check(len(samples) == 9 and end["steps"] == max(r["first_step"] for r in samples)-1,
              "Incomplete captured episode")
        return None
    start, _, cutoff = gen["case"].get("window",(2,4,7))
    if end["status"] == "Submitted":
        check(end["steps"] <= cutoff and ((end["steps"] > start) == bool(samples)),
              "Missing available decision before submission")
    return dict(job=context["job"], split=gen["case"]["split"], end=end["status"], steps=end["steps"],
                stages=observed, branches=len(samples))


def quality(root, *, primary_only=False):
    diagnostics, shortened = [], []
    used = {r["request"] for s in legacy(root) for r in s["receipts"]}
    calls, echoes, anchors, interrupted = [], [], [], []
    sessions = Counter()
    by_repo = defaultdict(list)
    anchor_problems, tool_problems, affected, trials = [], [], set(), []
    for part in ("train","validation"):
        data, ledger = load_split(root,part,primary_only=primary_only)
        for name, gen in sorted(ledger.items()):
            for event in gen.get("interruptions",[]):
                calls.extend(event["receipts"])
                anchors.extend(a for a in event["receipts"] if a["arm"] == "trunk")
                interrupted.append(event)
            context = read(root/"dataset/diagnostics"/part/(name+".json"))
            check(context["job"] == name and context["digest"] == read(root/"dataset"/part/(name+".json"))["digest"],
                  "Different diagnostic input")
            diagnostics.append(context)
            trunk = context["anchor"]
            check(len(trunk) == gen["anchor"]["calls"] == context["end"]["steps"]
                  and all(a["status"] == 200 and a["target"] == "medium" and a["reported_effort"] in (None,"medium")
                          and abs(recost(a)-a["estimate"]) < 1e-10 for a in trunk)
                  and abs(sum(a["estimate"] for a in trunk)-gen["anchor"]["usd"]) < 1e-10, "Anchor error")
            anchors.extend(trunk)
            calls.extend(trunk)
            check({a["key"] for a in context["exceptions"]} <= {a["request"] for a in trunk},
                  "Unbound anchor exception")
            anchor_problems.extend(context["exceptions"])
            sessions[context["end"]["status"]] += 1
            samples = [r for r in data if r["episode"] == name]
            if detail := truncation(context,gen,samples):
                shortened.append(detail)
            check({r["point"]+"/"+r["effort"] for r in samples} == context["arms"].keys(), "Arm count differs")
            for row in samples:
                key = row["point"]+"/"+row["effort"]
                info = context["arms"][key]
                calls.extend(row["receipts"])
                trials.append(info["seconds"])
                by_repo[row["repository"]].append(info)
                check({a["key"] for a in info["exceptions"]} <= {a["request"] for a in row["receipts"]},
                      "Unbound tool exception")
                tool_problems.extend(info["exceptions"])
                if info["exceptions"]:
                    affected.add(key)
    for a in calls:
        check(a["request"] not in used, "Reused request across branches or tasks")
        used.add(a["request"])
        echoes.append(a["reported_effort"] == a["target"])
    tool_summary = {}
    for repo, details in sorted(by_repo.items()):
        tool_summary[repo] = dict(
            branches=len(details), affected=sum(bool(d["exceptions"]) for d in details),
            timeout_branches=sum(any(e["timeout_seconds"] is not None for e in d["exceptions"]) for d in details),
            median_branch_seconds=median(d["seconds"] for d in details),
            **count_errors([e for d in details for e in d["exceptions"]]))
    missing = [a for a in calls if a["estimate"] is None]
    check(len(missing) == len(interrupted) and all(a["status"] == 400 for a in missing),
          "Unexpected gap in generation metering")
    return dict(digest=fingerprint(diagnostics+interrupted),calls=len(calls),
                estimates=sum(a["estimate"] for a in calls if a["estimate"] is not None),
                unmetered=len(missing),interrupted_tasks=len(interrupted),
                interrupted_calls=sum(e["total"]["calls"] for e in interrupted),
                by_repository=tool_summary,
                shortened=shortened, allocated_tasks=len(diagnostics),
                model_counts=dict(Counter(str(a["reported_model"]) for a in calls)),
                echoes=sum(echoes), attempts=dict(Counter(a["target"] for a in calls)),
                anchors=len(anchors), episode_status=dict(sessions), anchor_tools=count_errors(anchor_problems),
                branch_tools=count_errors(tool_problems), branches_affected=len(affected),
                branch_seconds=sum(trials), trials=len(trials))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--out_dir", type=Path, required=True)
    p.add_argument("--verify", action="store_true")
    args = p.parse_args()
    plan = read(args.out_dir/"training.json")["plan"]
    summary = quality(args.root,primary_only="extension" not in plan)
    ledger = read(args.out_dir/"final_info.json")["ledger"]["total"]
    check(summary["calls"] == ledger["calls"] and abs(summary["estimates"]-ledger["usd"]) < 1e-8
          and summary["unmetered"] == read(args.out_dir/"final_info.json")["ledger"]["unmetered"],
          "Disagreement between generation and diagnostic ledgers")
    file = args.out_dir/"quality.json"
    if args.verify:
        check(read(file) == summary,"Changed diagnostic results")
    else:
        write(file,summary)
    print("VERIFIED RECEIPTS",summary)
