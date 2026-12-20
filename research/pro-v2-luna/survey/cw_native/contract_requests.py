"""Recover CodeWhale requests in memory from the four pinned execution hosts."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import gzip
from hashlib import sha256
import io
import json
from pathlib import Path
import re

from . import contract_wire as wire
from .contract_wire import HERE, CACHE, require

NODES = (0, 1, 2, 4)
CSV = HERE / "contract_requests.csv"
PUBLISHED = "e90cb5c9fecade0bd429eb3f424cddf6e48e1dc48cad98ac54294948263f0771"
FAILED = "3da40d1b78064514b480a17c987c4f87"
FIELDS = ("request_id", "kind", "anchor", "prefix_messages", "tool_calls", "trace_sha256", "input_sha256",
          "summary_sha256", "state_sha256", "question_sha256", "native_sha256", "local_sha256",
          "native_bytes", "native_request", "local_request", "answer_pair", "judge_response")


def digest(v):
    return sha256(json.dumps(v, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def expected(cache):
    """Bind every prefix to the original trace and ledger, including non-judge retries."""
    jobs, items = {}, {}
    for node in NODES:
        with gzip.open(cache / f"{node}.json.gz", "rb") as f:
            block = json.load(f)
        jobs[node] = []
        for arm in wire.COUNTS:
            for task, z in sorted(block["exported"][arm].items()):
                row, choices = z["row"], z["choices"]
                usage, prev, prefix = {}, None, 2
                for c, a, key in zip(choices, z["attempts"], row["ids"], strict=True):
                    require(re.fullmatch("[a-f0-9]{32}", key) and key not in items
                            and key == a["calibration_id"] == c["calibration_id"]
                            and a["session"] == row["session"] == c["session"]
                            and (a["attempt"], a["step"]) == (c["attempt"], c["step"]), "original identity")
                    e = c["evidence"]
                    prior = (usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0),
                             (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0))
                    require((e["prompt"], e["output"], e["cached"]) == prior, "previous usage " + key)
                    usage = a.get("usage") or {}
                    if key == FAILED:
                        require(arm == "saving" and row["index"] == 32 and key == row["ids"][-1]
                                and a["http_status"] == 500 and not usage and row["status"] == "InternalServerError",
                                "unverified terminal failure")
                    else:
                        require(usage, "missing solver usage " + key)
                    retry = e["kind"] == "retry"
                    if retry:
                        require(prev and "judge" not in c and c["reason"] == "format_retry"
                                and c["effort"] == prev["effort"], "retry " + key)
                    if prev:
                        prefix += 1 + len(e["calls"])
                    j = c.get("judge", {})
                    items[key] = dict(request_id=key, kind=e["kind"], anchor="exit_http500" if key == FAILED else "id",
                                      prefix_messages=prefix, tool_calls=len(e["calls"]), trace_sha256=z["trace_sha256"],
                                      input_sha256=c["input_sha256"], summary_sha256=c["state_sha256"],
                                      state_sha256=j.get("state_hash", ""), question_sha256=j.get("question_hash", ""))
                    prev = c
                jobs[node].append(dict(arm=arm, task=task, trace=z["trace_sha256"],
                                       choices=digest(choices), failed=FAILED in row["ids"]))
    require(FAILED in items and len(items) == 1541, "unexpected worker inventory")
    return jobs, items


def fetch(node, jobs):
    from dynamic.fleet import remote
    require(node in NODES, "unexpected node")
    pins = json.loads((HERE.parent / "versions.json").read_bytes())["files"]
    pins = {name: pins[name] for name in ("routing.py", "evidence.py", "cw.py", "cw-native", "judge.py")}
    worker = (HERE / "contract_worker.py").read_bytes()
    code = worker + b"\nlaunch(*" + repr((node, pins, jobs)).encode() + b")\n"
    data = remote(node, "cd survey05n; env -i PATH=/usr/bin:/bin python3 -IBS -", code)
    return json.loads(gzip.decompress(data))


def capture(cache, call, *, records=None, receipts=None):
    """Return {id: {native: original Rust body, local: local /decide request}} in memory.

    Supply the local validator from contract_wire.validator(). Callers must never
    log or persist the resulting states. No credentials or network model calls.
    """
    if records is None:
        records, _ = wire.records(cache)
    jobs, base = expected(cache)
    gathered = {}
    with ThreadPoolExecutor(max_workers=len(NODES)) as pool:
        for part in pool.map(fetch, NODES, (jobs[i] for i in NODES)):
            for item in part:
                key = item["request_id"]
                require(key in base and key not in gathered, "unexpected worker row")
                require(all(item[k] == base[key][k] for k in
                            ("kind", "trace_sha256", "prefix_messages", "tool_calls", "summary_sha256")),
                        "wrong trace prefix " + key)
                require(("body" in item) == ("summary" in item) == (item["kind"] != "retry"),
                        "incorrect retry " + key)
                gathered[key] = item
    require(gathered.keys() == base.keys(), "missing worker prefixes")
    events, inputs = [], []
    for _, _, c in records:
        key = c["calibration_id"]
        text = gathered[key]["summary"]
        require(wire.judge.fingerprint(text) == c["state_sha256"], "summary mismatch " + key)
        inputs.append(dict(op="request", **wire.routing.cw._inputs(text)))
        events.append(c["judge"])
    questions, result = wire.build_requests(events, inputs, call)
    require(result.keys() == {key for key, v in base.items() if v["kind"] != "retry"}, "missing native body")
    for key, obj in result.items():
        body = obj["native"]
        require(body == gathered[key]["body"] and wire.judge.fingerprint(questions) == base[key]["question_sha256"],
                "remote and local Rust differ " + key)
        base[key].update(native_sha256=digest(body), local_sha256=digest(obj["local"]),
                         native_bytes=len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()))
    if receipts is not None:
        receipts.update(base)
    return result


def rebuild(cache, call):
    rows, retries = wire.records(cache)
    receipts = {}
    bodies = capture(cache, call, records=rows, receipts=receipts)
    questions = next(iter(bodies.values()))["local"]["questions"]

    def inspect(header, work):
        results = call(header, work)
        for result in results:
            j = result["judge"]
            require(result["local_request"] is False and not j["full"] and not j["model_present"]
                    and not j["usage_present"] and j["answers_count"] == 2 and all(j["checks"].values()),
                    "wire behavior changed")
            receipts[result["id"]].update(native_request="valid", local_request="incompatible",
                                          answer_pair="valid", judge_response="missing_model_usage")
        return results

    report = wire.audit(rows, retries, questions, bodies, inspect)
    print(json.dumps(report, indent=2))
    return receipts


def encode(rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    for key in sorted(rows):
        writer.writerow(rows[key])
    return out.getvalue()


def verify(cache, text):
    _, base = expected(cache)
    reader = csv.DictReader(io.StringIO(text))
    require(reader.fieldnames == list(FIELDS), "unexpected public columns")
    counts = Counter()
    for row in reader:
        key = row["request_id"]
        require(key in base and None not in row, "duplicate or extra public record")
        orig = base.pop(key)
        require(all(str(v) == row[k] for k, v in orig.items()), "ledger mismatch " + key)
        retry = row["kind"] == "retry"
        if retry:
            require(not any(row[k] for k in FIELDS[FIELDS.index("state_sha256"):]), "invented retry")
        else:
            require(all(re.fullmatch("[0-9a-f]{64}", row[k]) for k in FIELDS if k.endswith("_sha256"))
                    and 0 < int(row["native_bytes"]) <= 1048576 and row["native_request"] == "valid"
                    and row["local_request"] == "incompatible" and row["answer_pair"] == "valid"
                    and row["judge_response"] == "missing_model_usage", "invalid evidence " + key)
        counts[row["kind"]] += 1
        counts["tool_calls"] += int(row["tool_calls"])
        counts["multi_tool"] += int(row["tool_calls"]) > 1
        counts["terminal_http500"] += row["anchor"] == "exit_http500"
    require(not base, "missing public records")
    require(sha256(text.encode()).hexdigest() == PUBLISHED, "published contract digest")
    return dict(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--fetch", action="store_true", help="read-only SSH rebuild, compare to published CSV")
    modes.add_argument("--publish", action="store_true", help="read-only SSH rebuild, write sanitized local CSV")
    parser.add_argument("--cache", type=Path, default=CACHE)
    parser.add_argument("--deps", type=Path, default=wire.up.WORK / "crate/target/release/deps")
    parser.add_argument("--rustc", default=wire.up.compiler())
    args = parser.parse_args()
    if args.fetch or args.publish:
        with wire.validator(wire.prepare.CACHE / "Codewhale.tar.gz", args.deps, args.rustc, None) as call:
            fresh = encode(rebuild(args.cache, call))
        verify(args.cache, fresh)
        if args.publish:
            CSV.write_text(fresh, encoding="utf-8", newline="")
        require(CSV.read_text(encoding="utf-8") == fresh, "published request verification changed")
    print(json.dumps(verify(args.cache, CSV.read_text(encoding="utf-8"))))
