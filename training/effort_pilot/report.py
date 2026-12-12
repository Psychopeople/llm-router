"""Build one offline Chinese report. No histories, network requests or dependencies."""
import argparse
import json
from pathlib import Path

from .audit import review
from .contrast_audit import paired_results
from .prepare import check, read, table, EFFORTS


def payload(root, name, labels, holdout):
    folder = root / "results" / name
    info, timing = read(folder / "final_info.json"), read(folder / "timing.json")
    data = read(root / "dataset" / labels)
    check(json.loads(json.dumps(review(data, folder))) == read(folder / "diagnostics.json"),
          "Regenerate audit before reporting")
    diag = read(folder / "diagnostics.json")
    choices = {(r["fold"], r["method"], r["point"]): r["selected"] for r in table(folder / "decisions.csv")}
    heads = {(r["fold"], r["point"], r["effort"]): r for r in table(folder / "head_predictions.csv")
             if r["method"] == "catboost"}
    points = {}
    for r in data["samples"]:
        pid, e = r["point"], r["effort"]
        entry = points.setdefault(pid, dict(id=pid, task=r["task"], step=r["first_step"], v2=r["v2"],
                                             arms={}, chosen={}, predicted={}))
        first = r["receipts"][0]
        entry["arms"][e] = dict(pass_test=r["resolved"], dollars=r["cost"], calls=r["calls"], order=r["order"],
                                cache=first["cached_tokens"]/first["prompt_tokens"], think=first["reasoning_tokens"],
                                status=r["status"], empty=r["grade"]["kind"] == "empty_submission")
        for by in ("task", "repository"):
            p = heads[by, pid, e]
            entry["chosen"][by] = choices[by, "catboost", pid]
            entry["predicted"].setdefault(by, {})[e] = [float(p["probability"]), float(p["estimated_cost"])]
    for p in points.values():
        p["discordant"] = len({p["arms"][e]["pass_test"] for e in EFFORTS}) > 1
    cases = sorted(points.values(), key=lambda p: (p["task"], p["step"]))
    scores = {by: {r["method"]: r for r in info[by]["scores"]} for by in ("task", "repository")}
    model = read(folder / "router.json")
    high_feature = len(model["features"]) + 1
    high_used = any(split[0] == high_feature for q, _ in model["heads"] if not isinstance(q, (float, int))
                    for splits, _ in q[2] for split in splits)
    paired = paired_results(folder)
    for key, r in paired.items():
        scores[key]["paired"] = r
    return dict(high_used=high_used, n=info["points"], tasks=info["task_count"], branches=info["branches"], calls=info["request_count"],
                total=info["total_generation_usd"], timing=timing, echoes=info["server_confirmed"],
                discordant=len(info["discordant_states"]), tests=diag["distinct_official"], empty=diag["empty_branches"],
                cases=cases, scores=scores, holdout=read(root / "results" / holdout / "final_info.json"),
                sensitivity={by: diag[by]["catboost"]["sensitivity_solved"] for by in ("task", "repository")})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--folder", default="run_1")
    ap.add_argument("--labels", default="triples.json")
    ap.add_argument("--holdout", default="holdout_final")
    ap.add_argument("--out", default="index.html")
    args = ap.parse_args()
    raw = payload(args.root, args.folder, args.labels, args.holdout)
    template = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    as_json = json.dumps(raw, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    html = template.replace("/*PILOT_DATA*/", as_json.replace("<", "\\u003c"))
    (args.root / args.out).write_text(html, encoding="utf-8")
    print("Report", args.root / args.out, len(raw["cases"]), "states")


if __name__ == "__main__":
    main()
