"""Strict, paired summaries for one deployment, after gathering all workers' files."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from math import ceil
from pathlib import Path

from .api import digest
from .run import allocation, read


def require(condition, context):
    if not condition:
        raise ValueError("Incomplete or inconsistent evidence: " + context)


def records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]


def verify_score(home, arm, iid, folder, result):
    score = read(home / "scores" / arm / (iid + ".json"))
    prediction = read(folder / "prediction.json")
    patch = prediction["model_patch"].encode()
    label = f"{arm}/{iid}"
    require(score["issue"] == prediction["instance_id"] == iid
            and score["arm"] == prediction["model_name_or_path"] == arm
            and type(score["resolved"]) is bool and score["status"] == result["status"]
            and score["patch_sha256"] == result["patch_sha256"] == sha256(patch).hexdigest()
            and result["patch_bytes"] == len(patch), label + " prediction")
    if not patch.strip():
        require(score["outcome"] == "empty" and not score["resolved"] and not score["grade_id"], label)
        return score
    path = home / "evaluation/logs/run_evaluation" / score["grade_id"] / arm / iid
    report = read(path / "report.json")[iid]
    require((path / "patch.diff").read_bytes() == patch and report["resolved"] == score["resolved"]
            and report["patch_successfully_applied"] and not report.get("infra_failure")
            and score["outcome"] == ("passed" if score["resolved"] else "failed")
            and sha256((path / "eval.sh").read_bytes()).hexdigest() == score["script"]
            and sha256((path / "test_output.txt").read_bytes()).hexdigest() == score["output"], label + " grade")
    return score


def summarize(home, baseline=None):
    spec, plan = read(home / "experiment.json"), read(home / "manifest.json")
    groups = {g["group"]: g for g in spec["groups"]}
    baseline = baseline or next(iter(groups))
    require(plan["bridge"]["spec"] == digest(spec) and plan["run_id"] == spec["experiment_id"]
            and len(groups) == len(spec["groups"]) and baseline in groups, "manifest or baseline")
    tasks = {c["issue"]: (c, order) for h in {x["host"] for x in spec["cases"]}
             for c, order in allocation(spec, h)}
    require(tasks and len(tasks) == len(spec["cases"]) and set(tasks) == set(plan["cases"]), "tasks")
    seen = set()
    all_rows = {g: [] for g in groups}
    paired = {}
    for iid, (case, order) in sorted(tasks.items()):
        pin = read(home / "pins" / (iid + ".json"))
        require(pin["order"] == order and all(pin[k] == v for k, v in case.items())
                and pin["environment"]["image"] == case["image"]
                and pin["environment"]["base_commit"] == case["base_commit"], iid + " pin")
        shared = None
        paired[iid] = {}
        for arm, config in groups.items():
            label = f"{arm}/{iid}"
            folder = home / "runs" / arm / iid
            result = read(folder / "result.json")
            options = read(folder / "options.json")
            signature = [options[k] for k in ("source", "config", "problem")]
            shared = shared or signature
            sid = result["session"]
            require(sid not in seen and options["session"] == sid and signature == shared
                    and options["group_config_hash"] == digest(config)
                    and read(folder / "environment.json") == pin["environment"], label + " environment")
            seen.add(sid)
            score = verify_score(home, arm, iid, folder, result)
            rows = records(folder / "requests.jsonl")
            keys = [r["request_id"] for r in rows]
            require(rows and len(keys) == len(set(keys)) == result["model_calls"] and not seen.intersection(keys)
                    and keys == [r["request_id"] for r in records(folder / "decisions.jsonl")]
                    and keys == [r["calibration_id"] for r in records(folder / "attempts.jsonl")]
                    and keys == [r["calibration_id"] for r in records(folder / "progress.jsonl")], label + " requests")
            seen.update(keys)
            for r in rows:
                require(r["status"] in ("completed", "incomplete") and r["session_id"] == sid
                        and r["experiment_id"] == plan["run_id"] and r["mode"] == config["mode"]
                        and r["instance_id"] == iid and r["group"] == arm
                        and r["upstream_effort"] == r["gateway_effort"]
                        and r["input_hash"] == digest(read(folder / "inputs" / (r["request_id"] + ".json"))),
                        label + " input or delivery")
            nano = sum(round(r["cost"] * 1e9) for r in rows)
            tokens = sum(r["usage"]["prompt_tokens"] + r["usage"]["completion_tokens"] for r in rows)
            require(nano == round(result["cost"] * 1e9) and tokens == result["total_tokens"], label + " meter")
            all_rows[arm].extend({k: r[k] for k in ("usage", "router_ms", "upstream_effort", "switched")}
                                 for r in rows)
            paired[iid][arm] = dict(resolved=score["resolved"], outcome=score["outcome"], usd=nano / 1e9,
                                     calls=len(rows), total_tokens=tokens)

    summary = {}
    base_cost = sum(t[baseline]["usd"] for t in paired.values())
    for arm, rows in all_rows.items():
        cost = sum(t[arm]["usd"] for t in paired.values())
        latencies = sorted(r["router_ms"] for r in rows)
        wins = sum(t[arm]["resolved"] and not t[baseline]["resolved"] for t in paired.values())
        losses = sum(t[baseline]["resolved"] and not t[arm]["resolved"] for t in paired.values())
        n = len(tasks)
        passed = sum(t[arm]["resolved"] for t in paired.values())
        # Missing provider fields must not be converted into measured zeros.
        totals = {}
        for name in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "cached_tokens", "cache_write_tokens"):
            values = [r["usage"].get(name) for r in rows]
            totals[name] = None if None in values else sum(values)
        summary[arm] = dict(tasks=n, resolved=passed, pass_rate=passed/n, wins=wins, losses=losses,
            pass_delta_pp=100*(wins-losses)/n, usd=round(cost, 9), mean_usd=cost/n,
            savings_pct=100*(1-cost/base_cost) if base_cost else None, calls=len(rows), **totals,
            upstream=Counter(r["upstream_effort"] for r in rows), switches=sum(r["switched"] for r in rows),
            router_ms_p50=latencies[ceil(.5*len(rows))-1], router_ms_p95=latencies[ceil(.95*len(rows))-1])
    return dict(experiment_id=plan["run_id"], baseline=baseline, summary=summary, pairs=paired)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--baseline")
    args = parser.parse_args()
    print(json.dumps(summarize(args.root, args.baseline), indent=2, allow_nan=False))
