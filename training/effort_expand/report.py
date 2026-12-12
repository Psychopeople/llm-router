"""Render verified data as a self-contained Chinese explorer. Never embed prompts or patches."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from training.effort_pilot.prepare import check, read, EFFORTS
from .assessment import assess
from .bench import verified_benchmark
from .dataset import groups, legacy, load_split
from .quality import count_errors, quality
from .selection import explain


def branch_diagnostics(root, rows, expected):
    """Attach post-action timeouts for inspection only. Legacy data has no comparable measurements."""
    result = {}
    for split,job in sorted({(r["split"],r["episode"]) for r in rows}):
        context = read(root/"dataset/diagnostics"/split/(job+".json"))
        for key, info in context["arms"].items():
            check(key not in result, "Duplicate branch timing")
            result[key] = count_errors(info["exceptions"])["timeouts"]
    check(set(result) == {r["point"]+"/"+r["effort"] for r in rows}
          and sum(result.values()) == expected, "Missing branch diagnostic")
    return result


def report(root, folder, dest):
    info = assess(root, folder, True)
    primary = "cohorts" not in info
    diag = quality(root,primary_only=primary)
    check(diag == read(folder/"quality.json"), "Diagnostic drift")
    train, _ = load_split(root,"train",primary_only=primary)
    validation, _ = load_split(root,"validation",primary_only=primary)
    preds = read(folder/"validation_predictions.json")
    timeouts = branch_diagnostics(root,train+validation,diag["branch_tools"]["timeouts"])
    details = []
    for pid,g in groups(validation+train+legacy(root)).items():
        m = g["medium"]
        arms = [dict({k:g[e][k] for k in ("resolved","cost","calls","order","patch_sha256")},
                     timeouts=timeouts.get(pid+"/"+e), empty=g[e]["grade"]["kind"] == "empty_submission")
                for e in EFFORTS]
        part = "pilot" if m["stage"] == "pilot" else m["split"]
        record = dict(point=pid, task=m["task"], repo=m["repository"].split("__")[-1], split=part,
                      step=m["first_step"], repeat=m["repeat"], stage=m["stage"], level=m["stratum"], arms=arms)
        if part == "validation":
            record["selected"] = {k:v[pid]["suggestion"] for k,v in preds.items()}
            record["reasons"] = {k:explain(v[pid])["reason"] for k,v in preds.items()}
        details.append(record)
    payload = dict(info=info, diag=diag, details=details)
    bench = root/"results/bench.json"
    if bench.is_file():
        data = read(bench)
        if data["checkpoints"] == info["new_checkpoints"]:
            payload["bench"] = verified_benchmark(data,info["new_checkpoints"],train+validation)
    raw = json.dumps(payload, ensure_ascii=False,allow_nan=False,separators=(",",":"))
    html = Path(__file__).with_name("viewer.html").read_text(encoding="utf-8")
    check(html.count("__ARCHIVE__") == 1, "Missing payload slot")
    dest.write_text(html.replace("__ARCHIVE__",raw.replace("<", r"\u003c")), encoding="utf-8")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root",type=Path,required=True)
    ap.add_argument("--out_dir",type=Path,required=True)
    ap.add_argument("--output",type=Path,required=True)
    args = ap.parse_args()
    report(args.root,args.out_dir,args.output)
