"""Audit saved Open-Jev JSON with CodeWhale's pinned wire validators. Offline only."""
import argparse
from collections import Counter
from contextlib import contextmanager
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from unittest.mock import patch

from . import prepare, upstream_tests as up
from .. import decision_check, judge, routing

HERE = prepare.HERE
LOCAL = prepare.CACHE.parent
CACHE = LOCAL / "survey05n"
MAIN = "61ba9c507306412b9f431a9a5e95b5deb009850a778129af4bc25c9d34a28e5b"
COUNTS = {"dual": (937, 1), "saving": (591, 12)}


def require(ok, message):
    if not ok:
        raise ValueError(message)


@contextmanager
def validator(archive, deps, rustc, scratch):
    """Compile in a fresh private directory using the cached release libraries."""
    files = up.read(archive)
    core, segments = prepare.source(files)
    prepare.check(core, up.CORE_SHA, "frozen CodeWhale core")
    require(len(segments) == 21 and rustc, "need pinned core and local rustc")
    adapter = (HERE / "main.rs").read_bytes().replace(b"\r\n", b"\n")
    prepare.check(adapter, MAIN, "original request adapter")
    prefix, found, _ = adapter.partition(b"fn main() {")
    require(found, "missing Rust adapter entry point")
    args = [rustc, "--edition=2024", "-L", f"dependency={deps.resolve()}"]
    for name in ("serde", "serde_json"):
        libs = list(deps.resolve().glob(f"lib{name}-*.rlib"))
        require(len(libs) == 1, "need exactly one cached library for " + name)
        args.extend(["--extern", f"{name}={libs[0]}"])
    with TemporaryDirectory(dir=scratch.resolve() if scratch else None, prefix="cw-wire-") as temp:
        cwd = Path(temp)
        exe = cwd / ("audit.exe" if os.name == "nt" else "audit")
        (cwd / "LICENSE").write_bytes(files["LICENSE"])
        (cwd / "upstream.rs").write_bytes(core)
        # Keep route() and its production type definitions byte for byte. Replace only stdin dispatch.
        (cwd / "audit.rs").write_bytes(prefix + up.lines(files, up.SYSTEM, 46, 46).encode() +
                                       up.lines(files, up.SYSTEM, 413, 522).encode() +
                                       (HERE / "contract_wire.rs").read_bytes())
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "RUSTUP_HOME", "CARGO_HOME")
               if k in os.environ}
        env.update(HOME=temp, TMP=temp, TEMP=temp, TMPDIR=temp, CARGO_NET_OFFLINE="true")
        env["PATH"] = str(Path(rustc).parent) + os.pathsep + env["PATH"]
        opts = dict(cwd=cwd, env=env, check=True, timeout=120)
        subprocess.run([*args, "audit.rs", "-o", str(exe)], **opts)

        def call(header, records):
            data = b"".join(json.dumps(r, allow_nan=False).encode() + b"\n"
                            for r in [header, *records])
            result = subprocess.run([str(exe)], input=data, stdout=subprocess.PIPE, **opts)
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            require(len(rows) == len(records), "validator row count")
            return rows

        yield call


def records(cache):
    """Read every declared calibration ID exactly once, without inspecting verdicts."""
    pins = json.loads((HERE.parent / "versions.json").read_bytes())["files"]
    for name, path in (("cw.py", HERE / "__init__.py"), ("judge.py", HERE.parent / "judge.py"),
                       ("routing.py", HERE.parent / "routing.py")):
        prepare.check(path.read_bytes().replace(b"\r\n", b"\n"), pins[name], name)
    proof = [p for p in json.loads((cache / "decision-check.json").read_bytes()) if p["arm"] in COUNTS]
    proof_by_id = {p["request_id"]: p for p in proof}
    require(len(proof_by_id) == len(proof), "duplicate decision proof")
    tasks = json.loads((HERE.parents[1] / "cases.json").read_bytes())
    seen, cases, hits, retries, rows = set(), set(), Counter(), Counter(), []
    for node in (0, 1, 2, 4):
        with gzip.open(cache / f"{node}.json.gz", "rb") as src:
            block = json.load(src)
        for name in ("cw.py", "cw-native", "judge.py", "routing.py"):
            require(block["hashes"][name] == pins[name], "wrong worker pin " + name)
        for arm in COUNTS:
            for instance, result in block["exported"][arm].items():
                row = result["row"]
                i = row["index"]
                require(row["id"] == tasks[i]["id"] == instance and row["arm"] == arm
                        and (arm, i) not in cases, "task identity")
                cases.add((arm, i))
                for n, (key, choice) in enumerate(zip(row["ids"], result["choices"], strict=True)):
                    require(key == choice["calibration_id"] and key not in seen
                            and choice["session"] == row["session"] and choice["policy"] == arm, key)
                    seen.add(key)
                    kind = choice["evidence"]["kind"]
                    if "judge" not in choice:
                        require(n > 0 and kind == "retry" and choice["reason"] == "format_retry", key)
                        retries[arm] += 1
                        continue
                    j = choice["judge"]
                    p = proof_by_id.pop(key)
                    event = dict(arm=arm, key=key, index=i, choice=choice)
                    packed, = decision_check.pack_rows([event])
                    require(p["input"] == decision_check.fingerprint(packed), "record digest " + key)
                    require(kind == ("opening" if n == 0 else "tools") and p["index"] == i
                            and p["arm"] == j["arm"] == arm and key == j["id"]
                            and p["calibration"] == decision_check.calibration_digest(key, j), key)
                    hits[arm] += 1
                    rows.append((i, instance, choice))
    require(not proof_by_id and cases == {(a, i) for a in COUNTS for i in range(50)}, "incomplete cases")
    require({a: (hits[a], retries[a]) for a in COUNTS} == COUNTS, "missing judgments or retries")
    return rows, retries


def recover_openings(rows, archive, call):
    """Only public instruction.md is read. Both state hashes must match each original."""
    events, inputs = [], []
    with tarfile.open(archive) as tf:
        for _, instance, c in rows:
            if c["evidence"]["kind"] != "opening":
                continue
            member = tf.getmember(f"tasks/{instance}/instruction.md")
            require(member.isfile() and not c["evidence"]["calls"], "unexpected opening")
            text = tf.extractfile(member).read().decode("utf-8")
            require("<pr_description>" in text and "</pr_description>" in text, "issue markers")
            summary = routing.summary([{"role": "system"}, {"role": "user", "content": text}], c["evidence"])
            require(judge.fingerprint(summary) == c["state_sha256"], "summary hash")
            inputs.append(dict(op="request", **routing.cw._inputs(summary)))
            events.append(c["judge"])
    require(len(events) == 100, "missing opening")
    return build_requests(events, inputs, call)


def build_requests(events, inputs, call):
    """Rebuild the real native and /decide bodies without sending either."""
    results = call(dict(mode="requests"), inputs)
    local = {}
    original = results[0]["body"]["questions"]
    with patch.object(routing.cw, "_questions", return_value=original):
        questions = routing.cw.questions()
    for j, result in zip(events, results, strict=True):
        body = result["body"]
        require(result["valid"] and set(body) == {"model", "questions", "state"}
                and body["questions"] == questions and set(questions) == {"tier", "thinking"}
                and judge.fingerprint(body["state"]) == j["state_hash"], "original opening contract")

        def capture(port, path, obj, wait):
            require(port == 28709 and path == "/decide" and set(obj) == {"id", "arm", "text", "questions"},
                    "local request shape")
            local[j["id"]] = dict(local=obj, native=body)
            return j

        with patch.object(routing, "post", new=capture):
            routing.consult(j["arm"], j["id"], body["state"], questions)
    require(len(local) == len(events), "incomplete request set")
    return questions, local


def policy_payload(j):
    """Capture the actual Python projection before the selector. Never replay a decision."""
    class Captured(Exception):
        pass

    def stop(op, **kw):
        require(op == "select", "unexpected native call")
        raise Captured(kw["response"])

    with patch.object(routing.cw, "_call", new=stop):
        try:
            routing.cw_decision(j, j["arm"] == "saving")
        except Captured as captured:
            return captured.args[0]
    raise RuntimeError("no policy payload")


def audit(rows, retries, questions, local, call):
    qhash = judge.fingerprint(questions)
    work = []
    for _, _, c in rows:
        j = c["judge"]
        require(j["question_hash"] == qhash, "different question contract")
        item = dict(judge=j, policy=policy_payload(j))
        if j["id"] in local:
            item.update(local[j["id"]])
        work.append(item)
    replies = call(dict(mode="replies", contract=dict(questions=questions)), work)
    counts = {a: Counter(format_retries=retries[a]) for a in COUNTS}
    deltas = []
    for (idx, _, c), item, checks in zip(rows, work, replies, strict=True):
        j = item["judge"]
        arm = j["arm"]
        total = counts[arm]
        require(checks["id"] == j["id"], "out-of-order reply")
        total["judgments"] += 1
        if "local" in item:
            total["native_request_valid"] += 1
            total["local_request_valid"] += checks["local_request"]
        for stage in ("judge", "policy"):
            d = checks[stage]
            total[stage + "_full_valid"] += d["full"]
            total[stage + "_missing_model"] += not d["model_present"]
            total[stage + "_missing_usage"] += not d["usage_present"]
            total[stage + "_complete_usage"] += d["usage_complete"]
            total[stage + "_valid_pair"] += (d["answers_count"] == 2 and not d["identity_rejected"]
                                             and all(d["checks"].values()))
        total["different_probabilities"] += any(
            j["answers"][q]["probabilities"] != item["policy"]["answers"][q]["probabilities"]
            for q in questions)
        for q in questions:
            raw, adapted = (checks[k]["checks"][q] for k in ("judge", "policy"))
            require(raw and adapted and adapted["bp"] == c[q + "_bp"] and adapted["choice"] == c[q]
                    and adapted["confidence"] == c[q + "_confidence_bp"], "unverified choice " + j["id"])
            require(all(raw[k] == adapted[k] for k in ("choice", "confidence", "abstained")),
                    "choice metadata changed")
            if raw["bp"] != adapted["bp"]:
                deltas.append(dict(arm=arm, index=idx, step=c["step"], question=q,
                                   judge_bp=raw["bp"], policy_bp=adapted["bp"]))
    return dict(revision=prepare.REV, question_hash=qhash, groups=counts, bp_changes=deltas)


def run(cache, tasks, archive, deps, rustc, scratch):
    rows, retries = records(cache)
    with validator(archive, deps, rustc, scratch) as call:
        questions, local = recover_openings(rows, tasks, call)
        return audit(rows, retries, questions, local, call)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=CACHE)
    parser.add_argument("--tasks", type=Path, default=LOCAL / "tasks.tgz")
    parser.add_argument("--archive", type=Path, default=prepare.CACHE / "Codewhale.tar.gz")
    parser.add_argument("--deps", type=Path, default=up.WORK / "crate/target/release/deps")
    parser.add_argument("--rustc", default=up.compiler())
    parser.add_argument("--scratch", type=Path)
    print(json.dumps(run(**vars(parser.parse_args())), indent=2))
