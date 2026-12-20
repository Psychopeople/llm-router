"""Read-only worker sent over SSH by contract_requests.py. No application server is started."""
import ast
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import resource
import subprocess
import sys


def require(condition, label):
    if not condition:
        raise ValueError(label)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def extract(name, functions, context):
    """Load only the named pure functions, without executing their parent applications."""
    body = [n for n in ast.parse(Path(name).read_bytes()).body
            if isinstance(n, ast.FunctionDef) and n.name in functions]
    require(len(body) == len(functions), "missing pinned functions")
    exec(compile(ast.Module(body=body, type_ignores=[]), name, "exec"), context)


def trace_messages(raw):
    # Hash the whole file, decode just the messages array. Do not deserialize the run configuration.
    markers = list(re.finditer(rb'(?<!\\)"messages"\s*:\s*(?=\[)', raw))
    require(len(markers) == 1, "trajectory array")
    messages, _ = json.JSONDecoder().raw_decode(raw[markers[0].end():].decode())
    require([m["role"] for m in messages[:2]] == ["system", "user"], "opening roles")
    return messages


def run(node, pins, expected):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    require(node in (0, 1, 2, 4) and Path.cwd().name == "survey05n"
            and Path("node-id").read_text().strip() == str(node), "wrong host")
    binary = str(Path("cw-native").resolve(strict=True))

    def guard(event, args):
        if event.startswith("socket.") or (event == "subprocess.Popen" and args[0] != binary):
            raise RuntimeError("forbidden operation")
        if event == "open" and not isinstance(args[0], int) and args[1] and any(k in args[1] for k in "wax+"):
            raise RuntimeError("write attempted")

    sys.addaudithook(guard)
    for name in ("judge.py", "routing.py", "cw.py", "cw-native", "evidence.py"):
        path = Path(name)
        require(path.resolve(strict=True).parent == Path.cwd()
                and sha256(path.read_bytes()).hexdigest() == pins[name], "source hash")
    sys.path.insert(0, str(Path.cwd()))
    import cw
    import evidence
    ctx = dict(sha256=sha256, json=json, _commands=evidence._commands)
    extract("routing.py", {"summary", "sha", "clip"}, ctx)
    extract("judge.py", {"fingerprint"}, ctx)
    fingerprint = ctx["fingerprint"]
    gathered, pending = [], []
    for spec in expected:
        arm, task = spec["arm"], spec["task"]
        require(arm in ("dual", "saving") and Path(task).name == task, "invalid task")
        directory = Path("runs") / arm / task
        require(directory.resolve(strict=True) == Path.cwd() / directory, "unexpected directory")
        for name in ("choices.jsonl", "traj.json"):
            require(not (directory / name).is_symlink(), "linked evidence")
        raw = (directory / "traj.json").read_bytes()
        trace = sha256(raw).hexdigest()
        require(trace == spec["trace"], "different trace")
        messages = trace_messages(raw)
        choices = [json.loads(s) for s in (directory / "choices.jsonl").read_bytes().splitlines()]
        require(digest(choices) == spec["choices"], "different choice log")
        ids = [c["calibration_id"] for c in choices]
        positions = [i for i, m in enumerate(messages) if m.get("extra", {}).get("calibration_id")]
        actual = [messages[i]["extra"]["calibration_id"] for i in positions]
        # A final solver HTTP 500 has no returned assistant message. Only the known
        # failed terminal request may instead use the exact prefix before 'exit'.
        if spec["failed"]:
            require(actual == ids[:-1] and messages[-1]["role"] == "exit"
                    and messages[-1]["extra"]["exit_status"] == "InternalServerError", "missing exit")
            positions.append(len(messages) - 1)
        else:
            require(actual == ids, "unaligned trajectory")
        prev = None
        for n, (pos, c) in enumerate(zip(positions, choices, strict=True)):
            key = c["calibration_id"]
            prefix = messages[:pos]
            info = evidence.batch(prefix)
            calls, kind = info["calls"], info["kind"]
            require(pos == (2 if not n else positions[n - 1] + 1 + len(calls)), "prefix length " + key)
            require((kind == "opening") == (n == 0), "opening position " + key)
            require(ctx["sha"](prefix[1]["content"]) == c["opening_sha256"], "opening hash " + key)
            if kind == "tools":
                assistant = prefix[-1 - len(calls)]
                tool_ids = [m["tool_call_id"] for m in prefix[-len(calls):]]
                require(assistant["role"] == "assistant" and len(set(tool_ids)) == len(calls)
                        and set(tool_ids) == set(evidence._commands(assistant)), "tool IDs " + key)
            if kind == "retry":
                require(prev and "judge" not in c and c["reason"] == "format_retry"
                        and c["effort"] == prev["effort"] and c["step"] == prev["step"]
                        and c["attempt"] == prev["attempt"] + 1, "format retry " + key)
            else:
                require(c["judge"]["id"] == key and c["judge"]["arm"] == arm and c["attempt"] == 1
                        and c["step"] == (prev["step"] + 1 if prev else 1), "judge ID " + key)
            summary = ctx["summary"](prefix, info)
            require(fingerprint(summary) == c["state_sha256"], "summary hash " + key)
            prior = {k: c["evidence"][k] for k in ("prompt", "output", "cached")}
            payload = dict(summary=summary, opening=c["opening_sha256"], kind=kind, calls=calls, **prior)
            require(fingerprint(payload) == c["input_sha256"], "input hash " + key)
            for tool in calls:
                tool["output_hash"] = ctx["sha"](tool.pop("output"))
            require(dict(**info, **prior) == c["evidence"], "tool detail " + key)
            item = dict(request_id=key, trace_sha256=trace, prefix_messages=pos,
                        tool_calls=len(calls), kind=kind, summary_sha256=c["state_sha256"])
            gathered.append(item)
            if kind != "retry":
                item["summary"] = summary
                pending.append((item, c["judge"], dict(op="request", **cw._inputs(summary))))
            prev = c

    # Only the pinned Rust request builder runs. No selector, HTTP client or model.
    data = b"".join(json.dumps(row).encode() + b"\n" for _, _, row in pending)
    rust = subprocess.run([binary], input=data, capture_output=True, timeout=90, check=True)
    for (item, j, _), line in zip(pending, rust.stdout.splitlines(), strict=True):
        body = json.loads(line)["result"]
        cw._questions = lambda: body["questions"]
        require(fingerprint(body["state"]) == j["state_hash"] and fingerprint(cw.questions()) == j["question_hash"],
                "remote Rust contract " + item["request_id"])
        item["body"] = body
    return gzip.compress(json.dumps(gathered, allow_nan=False).encode(), compresslevel=3)


def launch(*args):
    try:
        result = run(*args)
    except Exception as exc:
        # Only static diagnostic names and existing hex IDs leave on stderr.
        msg = str(exc) if type(exc) is ValueError else ""
        if not re.fullmatch(r"[a-zA-Z ]+(?:[0-9a-f]{32})?", msg):
            msg = type(exc).__name__
        print("contract check failed", msg, file=sys.stderr)
        raise SystemExit(2) from None
    sys.stdout.buffer.write(result)
