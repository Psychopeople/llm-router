"""Strict, paired summaries for one deployment, after gathering all workers' files."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from math import ceil
from pathlib import Path

from .api import EFFORTS, digest, normalize, validate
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


COUNTERS = ("prompt_tokens", "completion_tokens", "reasoning_tokens", "cached_tokens",
            "cache_write_tokens", "cache_write_12h_tokens", "uncached_tokens")


def nano(value):
    require(type(value) in (int, float) and value >= 0, "invalid dollar amount")
    return round(value * 1_000_000_000)


def count(value):
    require(type(value) is int and 0 <= value < 2**63, "invalid token counter")
    return value


def check_meter(row, attempt, receipt, plan):
    usage = row["usage"]
    for field in COUNTERS:
        require(usage[field] == receipt.get(field), field)
        for value in (usage[field], receipt.get(field)):
            if value is not None:
                count(value)
    prompt, completion = count(usage["prompt_tokens"]), count(usage["completion_tokens"])
    read_tokens, written, long = (usage[k] or 0 for k in
                                  ("cached_tokens", "cache_write_tokens", "cache_write_12h_tokens"))
    fresh = prompt - read_tokens - written
    require(fresh >= 0 and long <= written and (usage["reasoning_tokens"] or 0) <= completion
            and usage["uncached_tokens"] in (None, fresh), "token partition")
    # Older minimal archives can lack the client breakdown. Production plans include prices.
    if "profiles" in plan:
        require(isinstance(attempt.get("usage"), dict), "missing client usage")
    for source in (attempt, row.get("response") or {}):
        if "usage" not in source:
            continue
        client = source["usage"]
        require(count(client["prompt_tokens"]) == prompt and count(client["completion_tokens"]) == completion,
                "client input/output tokens")
        if client.get("total_tokens") is not None:
            require(count(client["total_tokens"]) == prompt + completion, "client total_tokens")
        details = client.get("prompt_tokens_details") or {}
        split = details.get("cache_write_tokens_details") or {}
        output = client.get("completion_tokens_details") or {}
        for data, field, expected in (
            (details, "cached_tokens", usage["cached_tokens"]),
            (details, "cache_write_tokens", usage["cache_write_tokens"]),
            (details, "cache_creation_tokens", usage["cache_write_tokens"]),
            (split, "ttl_12h_tokens", usage["cache_write_12h_tokens"]),
            (split, "ttl_30m_tokens", written - long),
            (output, "reasoning_tokens", usage["reasoning_tokens"]),
        ):
            if data.get(field) is not None:
                require(count(data[field]) == expected, "client " + field)
    price = nano(receipt["estimated_cost_usd"])
    require(price == nano(row["cost"]) == nano(attempt["estimate"]), "request/attempt/receipt cost")
    if "profiles" in plan:
        # Frozen Step06 tariffs price the three disjoint input buckets separately.
        tariff = plan["profiles"][receipt["profile"]]
        short_rate = tariff.get("cache_write_per_1m")
        long_rate = tariff.get("cache_write_12h_per_1m")
        if short_rate is not None or long_rate is not None:
            require(usage["cached_tokens"] is not None and usage["cache_write_tokens"] is not None
                    and (not written or long_rate is None or usage["cache_write_12h_tokens"] is not None),
                    "missing cache billing counters")
        if short_rate is None:
            short_rate = tariff["cost_in_per_1m"]
        if long_rate is None:
            long_rate = short_rate
        cost = ((fresh + read_tokens * tariff["cache_discount"]) * tariff["cost_in_per_1m"]
                + (written - long) * short_rate + long * long_rate + completion * tariff["cost_out_per_1m"])
        require(price == nano(cost / 1_000_000), "frozen tariff")
    return price, prompt + completion


def check_choice(config, row, decision, receipt, previous):
    mode = config["mode"]
    require(mode == row["mode"] == decision["mode"] and
            all(k in row and digest(row[k]) == digest(v) for k, v in decision.items()), "decision ledger")
    for k in ("forced", "decision", "constraint", "reused", "stage", "router_ms", "total_ms"):
        require(k in decision, "missing decision " + k)
    effective = receipt["profile"]
    require(effective in EFFORTS and effective == receipt["wire_effort"] == row["gateway_effort"]
            == row["upstream_effort"] == receipt.get("target_effort", effective), "gateway/wire effort")
    if "baseline_effort" in receipt:
        changes = receipt["updates"]
        require(effective == (changes[-1]["effort"] if changes else receipt["baseline_effort"]),
                "configuration_update")
    raw, gate = decision["decision"], decision["constraint"]
    if mode == "auto_progress":
        require(raw is None and gate is None and decision["forced"] is None
                and receipt.get("decision_path") != "forced", "auto override")
        recommended = receipt.get("recommended_profile")
    else:
        recommended = normalize(raw).effort
        if mode.startswith("fixed_"):
            require(recommended == mode.removeprefix("fixed_"), "fixed effort")
        gated = bool(config.get("constraint"))
        require(gated == (gate is not None), "constraint configuration")
        expected = normalize(gate).effort if gated else recommended
        require(decision["forced"] == effective == expected and receipt.get("decision_path", "forced") == "forced",
                "forced effort")
    require(row["recommended_effort"] == recommended, "recommended effort")
    stage = decision["stage"]
    require((isinstance(stage, str) and bool(stage.strip())) if mode == "external_stage" else stage is None,
            "stage")
    reuse = previous is not None and (mode == "external_task" or
                                       mode == "external_stage" and previous["stage"] == stage)
    require(decision["reused"] is reuse and (not reuse or previous["decision"] == raw), "decision reuse")


def fleet_logs(home):
    # The gateway interleaves sessions. Retain duplicates so the affected request can be named.
    archives = {}
    for name in ("receipts", "routing"):
        path = home / "fleet" / (name + ".jsonl")
        if path.exists():
            index = {}
            for record in records(path):
                pair = (record.get("session_id"), record.get("calibration_id"))
                index.setdefault(pair, []).append(record)
            archives[name] = index
    return archives


def check_fleet(archives, pair, receipt):
    for name, index in archives.items():
        matches = index.pop(pair, [])
        require(len(matches) == 1, name + " missing or duplicate gateway record")
        raw = matches[0]
        if name == "receipts":
            require(digest(raw) == digest(receipt), "raw gateway receipt")
        else:
            # AuditLogger alone adds a timestamp and end-to-end timing.
            require(all(k in raw for k in ("profile", "estimated_cost_usd", "prompt_tokens", "completion_tokens"))
                    and all(k in receipt and v == receipt[k] for k, v in raw.items() if k not in ("ts", "total_ms")),
                    "gateway routing ledger")


def audit_episode(folder, config, plan, result, archives, seen):
    sid, iid = result["session"], folder.name
    label = f"{config['group']}/{iid}"
    rows = records(folder / "requests.jsonl")
    ledgers = {name: records(folder / (name + ".jsonl")) for name in ("decisions", "attempts", "progress")}
    previous = committed = None
    step = attempt = 1
    total = tokens = 0
    for i, row in enumerate(rows):
        key = row.get("request_id")
        try:
            require(isinstance(key, str) and key and key not in seen and Path(key).name == key, "request ID")
            seen.add(key)
            d, a, p = (ledgers[name][i] for name in ("decisions", "attempts", "progress"))
            rec = row["receipt"]
            inp = read(folder / "inputs" / (key + ".json"))
            identity = dict(request_id=key, session_id=sid, instance_id=iid, group=config["group"],
                            experiment_id=plan["run_id"], step=step, attempt=attempt)
            require(all(obj[k] == v for obj in (row, d, inp) for k, v in identity.items())
                    and digest(inp) == row["input_hash"], "identity or input digest")
            require((a["session"], a["calibration_id"], a["step"], a["attempt"]) == (sid, key, step, attempt)
                    and a["outcome"] == row["outcome"] in ("action", "format_error")
                    and a.get("finish") == row.get("finish"), "attempt identity or outcome")
            require(p["calibration_id"] == key and all(p.get(k, a[k]) == a[k]
                    for k in ("session", "step", "attempt", "outcome")), "progress identity")
            require((rec["session_id"], rec["calibration_id"], rec["step_index"], rec["attempt_index"])
                    == (sid, key, step, attempt) and rec["prompt_cache_key"] == sid
                    and rec["wire_model"] == plan["model"] == "gpt-6-luna"
                    and rec.get("status_code", 200) == 200
                    and rec["status"] == row["status"] in ("completed", "incomplete"), "receipt identity or delivery")
            require(rec["progress_status"] == ("accepted" if i else "initial")
                    and rec.get("progress_from") == (previous["request_id"] if i else None)
                    and inp["progress"] == (ledgers["progress"][i-1] if i else None), "progress link")
            check_fleet(archives, (sid, key), rec)
            check_choice(config, row, d, rec, previous)
            changed = committed is not None and committed != rec["profile"]
            require(row["previous_effort"] == inp["previous_effort"] == committed
                    and row.get("switch_requested", changed) is changed
                    and row["switched"] is (changed and rec["status"] == "completed"), "switch history")
            if rec["status"] == "completed":
                committed = rec["profile"]
            require(rec.get("committed_effort", committed) == committed, "commit")
            price, used = check_meter(row, a, rec, plan)
            total += price
            tokens += used
            previous = row
            step, attempt = (step + 1, 1) if a["outcome"] == "action" else (step, attempt + 1)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, OSError) as exc:
            raise ValueError(f"{label}/{key} (session {sid}) {exc}") from exc
    for name, ledger in ledgers.items():
        if len(ledger) > len(rows):
            extra = ledger[len(rows)]
            raise ValueError(f"{label}/{extra.get('request_id') or extra.get('calibration_id')} extra {name}")
    keys = ",".join(r["request_id"] for r in rows)
    require(rows and len(rows) == result["model_calls"] and total == nano(result["cost"])
            and tokens == count(result["total_tokens"]), f"{label}/{keys} episode totals")
    return rows, total, tokens


def summarize(home, baseline=None):
    spec, plan = read(home / "experiment.json"), read(home / "manifest.json")
    groups = {g["group"]: g for g in spec["groups"]}
    baseline = baseline or next(iter(groups))
    require(plan["bridge"]["spec"] == digest(spec) and plan["run_id"] == spec["experiment_id"]
            and len(groups) == len(spec["groups"]) and baseline in groups, "manifest or baseline")
    tasks = {c["issue"]: (c, order) for h in {x["host"] for x in spec["cases"]}
             for c, order in allocation(spec, h)}
    require(tasks and len(tasks) == len(spec["cases"]) and set(tasks) == set(plan["cases"]), "tasks")
    for config in groups.values():
        validate(config)
    archives = fleet_logs(home)
    owners = {}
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
            owners[sid] = label
            rows, nano_total, tokens = audit_episode(folder, config, plan, result, archives, seen)
            all_rows[arm].extend({k: r[k] for k in ("usage", "router_ms", "upstream_effort", "switched")}
                                 for r in rows)
            paired[iid][arm] = dict(resolved=score["resolved"], outcome=score["outcome"], usd=nano_total / 1e9,
                                     calls=len(rows), total_tokens=tokens)

    for name, index in archives.items():
        for sid, key in index:
            if key:
                raise ValueError(f"{owners.get(sid, sid)}/{key} unmatched gateway {name}")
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
    return dict(experiment_id=plan["run_id"], baseline=baseline, summary=summary, pairs=paired,
                gateway_ledgers=sorted(archives))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--baseline")
    args = parser.parse_args()
    print(json.dumps(summarize(args.root, args.baseline), indent=2, allow_nan=False))
