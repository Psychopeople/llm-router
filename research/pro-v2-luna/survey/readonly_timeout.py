"""Bind the adaptive #32 HTTP 504 to the original read-only trace.

This is an export and verification tool. It cannot call the solver. The commands
are checked against literal strings and are never re-executed.
"""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import time

ARM, INDEX = "adaptive", 32
FAILED = "15acb3bdc3984a41bbb1ba7015ff120c"
SESSION = "b163020cbae1a83513e1ca57a484613a"
FAILED_PAIR = "1216da49033a868d1614d4d5a8c36317d0423c54e5a0b2ffeaebac8c0884c51f"
MAIN_NANO = 765515
ORIGINAL = {
    "attempts.jsonl": "668d70a9634538225d23506aecbc2b61e35e0d00dec01c99f9d1225bb45b38c0",
    "choices.jsonl": "df057f45d10848c536e2393009e5c2aa381d471fceb998a6e9eb930cd8ea34a3",
    "traj.json": "64856dfdbc0f7fecf97a37a5ecb51e0f40b210206b419591ef7228aeb7cda8bc",
}
COMMANDS = (
    'cd /app && ls -la && rg -n "KubeResourceMatchesRegex|isVerbAllowed" .',
    "cd /app && grep -R -n -E 'KubeResourceMatchesRegex|isVerbAllowed' --include='*.go' .",
    "cd /app && find . -name '*.go' -print0 | xargs -0 grep -n -E 'KubeResourceMatchesRegex|isVerbAllowed'",
    "cd /app && sed -n '1,180p' lib/utils/replace.go && sed -n '150,390p' lib/utils/replace_test.go",
)
PATCH = sha256(b"").hexdigest()
PROOF = json.dumps(dict(original=ORIGINAL, failed=FAILED, patch=PATCH, image_checks=2,
                        commands=[sha256(c.encode()).hexdigest() for c in COMMANDS]),
                   sort_keys=True, separators=(",", ":")).encode()


def require(ok, label):
    if not ok:
        raise ValueError(label)


def inspect(messages, attempts, choices, lease):
    require([m["role"] for m in messages] == ["system", "user"] + ["assistant", "tool"]*4 + ["exit"],
            "unexpected response")
    ids = [a["calibration_id"] for a in attempts]
    require(len(ids) == len(set(ids)) == 5 and ids[-1] == FAILED and
            [c["calibration_id"] for c in choices] == ids and choices[0]["lease"] == lease and
            (lease["index"], lease["sequence"], lease["decision"]["effort"]) == (INDEX, 42, "low"), "lease or IDs")
    require(all(x["session"] == SESSION and x["policy"] == ARM and x["effort"] == "low"
                and (x["step"], x["attempt"]) == (i+1, 1)
                for rows in (choices, attempts) for i, x in enumerate(rows)), "binding")
    for i, command in enumerate(COMMANDS):
        reply, obs = messages[2+2*i:4+2*i]
        call, = reply["tool_calls"]
        require(reply["extra"]["calibration_id"] == ids[i] and call["function"]["name"] == "bash" and
                json.loads(call["function"]["arguments"]) == {"command": command} and
                obs["tool_call_id"] == call["id"] and obs["extra"]["returncode"] == (127, 2, 123, 0)[i],
                "unrecognized action")
    last = attempts[-1]
    require([a["outcome"] for a in attempts] == ["action"]*4 + ["error"] and last["http_status"] == 504
            and last["error_class"] == "Timeout" and "usage" not in last and "estimate" not in last
            and sum(round(a["estimate"]*1e9) for a in attempts[:-1]) == MAIN_NANO, "receipts")
    elapsed = round(messages[-2]["extra"]["timestamp"] - messages[2]["extra"]["timestamp"]
                    + attempts[0]["elapsed_s"] + last["elapsed_s"], 2)
    require(elapsed == 73.96, "elapsed")
    return ids, elapsed


def main(grade):
    import fcntl
    import images
    from plan import CASES_SHA, PINS_SHA
    root = Path.cwd()
    require(root.name == "survey05n" and Path("node-id").read_text().strip() == "2", "node")
    for path, digest in (("../cases.json", CASES_SHA), ("../pins.json", PINS_SHA)):
        require(sha256(Path(path).read_bytes()).hexdigest() == digest, "frozen files")
    task = json.loads(Path("../cases.json").read_bytes())[INDEX]["id"]
    pin = json.loads(Path("../pins.json").read_bytes())[task]
    d = root / "runs" / ARM / task
    with open("run.lock", "r") as host, (d/"worker.lock").open("r") as lock:
        for f in (host, lock):
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not any((d/k).exists() for k in ("done.json", "verification.log", "verifier",
                    "generated.json", "export-proof.json", "model.patch")) and not Path("32.sent").exists(), "already exported")
        for name, digest in ORIGINAL.items():
            require(sha256((d/name).read_bytes()).hexdigest() == digest, name)
        traj = json.loads((d/"traj.json").read_bytes())
        require(traj["info"]["exit_status"] == "Timeout", "status")
        a, c = ([json.loads(x) for x in (d/k).read_bytes().splitlines()]
                for k in ("attempts.jsonl", "choices.jsonl"))
        ids, elapsed = inspect(traj["messages"], a, c, json.loads(Path("32.lease").read_bytes()))
        image = next(ref for ref in images.refs(INDEX, 2) if ref.endswith("@"+pin) and images.exists(ref))
        for _ in range(2):
            patch = subprocess.check_output(["docker", "run", "--rm", "--network=none", "--pull=never",
                  "--memory=4g", "--cpus=1", "-w", "/app", image, "bash", "-c",
                  "git add -A && git diff --cached"], timeout=180)
            require(patch == b"", "nonempty initial diff")
        print("read-only trace, pinned workspace verified twice", sha256(PROOF).hexdigest(), flush=True)
        if not grade:
            return
        import worker05
        row = dict(id=task, session=SESSION, image=image, sha256=PATCH, patch_bytes=0, seconds=elapsed,
                   status="Timeout", unpriced=[FAILED], export_recovery="read_only",
                   seconds_source="last_tool_minus_first_response_plus_first_and_failed_elapsed")
        with (d/"export-proof.json").open("xb") as f:
            f.write(PROOF)
        with (d/"model.patch").open("xb") as f:
            f.write(patch)
        worker05.save(d/"generated.json", row)
        start = time.monotonic()
        reward = worker05.base.verify(task, image, d)
        row.update(arm=ARM, index=INDEX, ids=ids, estimated_nano=MAIN_NANO, resolved=reward,
                   verify_s=round(time.monotonic()-start, 2))
        worker05.save(d/"done.json", row)
        print("official verification complete", row["verify_s"], flush=True)


if __name__ == "__main__":
    import sys
    require(sys.argv[1:] in ([], ["verify"]), "arguments")
    main(sys.argv[1:] == ["verify"])
