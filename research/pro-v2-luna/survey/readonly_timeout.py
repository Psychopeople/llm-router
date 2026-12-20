"""Bind two #32 transport interruptions to their own original read-only traces.

This is an export and verification tool. It cannot call the solver. The commands
are checked against literal strings and are never re-executed.
"""
from dataclasses import dataclass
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
@dataclass(frozen=True)
class Trace:
    ARM: str
    SESSION: str
    FAILED: str
    FAILED_PAIR: str
    ORIGINAL: dict
    MAIN_NANO: int
    COMMANDS: tuple
    codes: tuple
    status: str
    http: int
    seconds: float
    INDEX: int = INDEX

    @property
    def proof(self):
        return json.dumps(dict(original=self.ORIGINAL, failed=self.FAILED, patch=PATCH, image_checks=2,
                               commands=[sha256(c.encode()).hexdigest() for c in self.COMMANDS]),
                          sort_keys=True, separators=(",", ":")).encode()


ADAPTIVE = Trace(ARM,SESSION,FAILED,FAILED_PAIR,ORIGINAL,MAIN_NANO,COMMANDS,(127,2,123,0),"Timeout",504,73.96)
PROOF = ADAPTIVE.proof
SAVING = Trace("saving","c00ec0f1e3df424c2caebbf2363d6637","3da40d1b78064514b480a17c987c4f87",
    "dd0d9fbdd06b8c6ac83c01913f05d4487f8845b8e3c37b64646bb145ecd715d8",
    {"attempts.jsonl":"5f60cb0a331e609cb2a8d7344336b7f5fbc2986cc3896de5aa298e824eb39cca",
     "choices.jsonl":"e1b2973f0026be1afd5bf559388147ffe5f481f92d871a07f094c577aa3fd513",
     "traj.json":"f046a834d7d0709116aa341c50ccc6b8281bd47418490aad5e282b9da5dfe12b"},
    502775,(COMMANDS[0],"cd /app && grep -R -n -E 'KubeResourceMatchesRegex|isVerbAllowed' --exclude-dir=.git . | head -100"),
    (127,0),"InternalServerError",500,71.88)
TRACES = {t.ARM:t for t in (ADAPTIVE,SAVING)}


def require(ok, label):
    if not ok:
        raise ValueError(label)


def inspect(messages, attempts, choices, lease, trace=ADAPTIVE):
    n = len(trace.COMMANDS)
    require([m["role"] for m in messages] == ["system", "user"] + ["assistant", "tool"]*n + ["exit"],
            "unexpected response")
    ids = [a["calibration_id"] for a in attempts]
    require(len(ids) == len(set(ids)) == n+1 and ids[-1] == trace.FAILED and
            [c["calibration_id"] for c in choices] == ids, "request IDs")
    if trace is ADAPTIVE:
        require(choices[0]["lease"] == lease and
                (lease["index"], lease["sequence"], lease["decision"]["effort"]) == (INDEX,42,"low"), "lease")
    else:
        require(trace is SAVING and lease is None and all("lease" not in c and c["judge"]["id"]==c["calibration_id"]
                and c["judge"]["arm"]=="saving" for c in choices), "saving judge binding")
    require(all(x["session"] == trace.SESSION and x["policy"] == trace.ARM and x["effort"] == "low"
                and (x["step"], x["attempt"]) == (i+1, 1)
                for rows in (choices, attempts) for i, x in enumerate(rows)), "binding")
    for i, command in enumerate(trace.COMMANDS):
        reply, obs = messages[2+2*i:4+2*i]
        call, = reply["tool_calls"]
        require(reply["extra"]["calibration_id"] == ids[i] and call["function"]["name"] == "bash" and
                json.loads(call["function"]["arguments"]) == {"command": command} and
                obs["tool_call_id"] == call["id"] and obs["extra"]["returncode"] == trace.codes[i],
                "unrecognized action")
    last = attempts[-1]
    require([a["outcome"] for a in attempts] == ["action"]*n + ["error"] and last["http_status"] == trace.http
            and last["error_class"] == trace.status and "usage" not in last and "estimate" not in last
            and sum(round(a["estimate"]*1e9) for a in attempts[:-1]) == trace.MAIN_NANO, "receipts")
    elapsed = round(messages[-2]["extra"]["timestamp"] - messages[2]["extra"]["timestamp"]
                    + attempts[0]["elapsed_s"] + last["elapsed_s"], 2)
    require(elapsed == trace.seconds, "elapsed")
    return ids, elapsed


def main(grade, trace):
    import fcntl
    import images
    from plan import CASES_SHA, PINS_SHA
    root = Path.cwd()
    require(root.name == "survey05n" and Path("node-id").read_text().strip() == "2", "node")
    for path, digest in (("../cases.json", CASES_SHA), ("../pins.json", PINS_SHA)):
        require(sha256(Path(path).read_bytes()).hexdigest() == digest, "frozen files")
    task = json.loads(Path("../cases.json").read_bytes())[INDEX]["id"]
    pin = json.loads(Path("../pins.json").read_bytes())[task]
    d = root / "runs" / trace.ARM / task
    with open("run.lock", "r") as host, (d/"worker.lock").open("r") as lock:
        for f in (host, lock):
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not any((d/k).exists() for k in ("done.json", "verification.log", "verifier",
                    "generated.json", "export-proof.json", "model.patch")) and (trace is SAVING or not Path("32.sent").exists()), "already exported")
        for name, digest in trace.ORIGINAL.items():
            require(sha256((d/name).read_bytes()).hexdigest() == digest, name)
        traj = json.loads((d/"traj.json").read_bytes())
        require(traj["info"]["exit_status"] == trace.status, "status")
        a, c = ([json.loads(x) for x in (d/k).read_bytes().splitlines()]
                for k in ("attempts.jsonl", "choices.jsonl"))
        lease = json.loads(Path("32.lease").read_bytes()) if trace is ADAPTIVE else None
        ids, elapsed = inspect(traj["messages"], a, c, lease, trace)
        image = next(ref for ref in images.refs(INDEX, 2) if ref.endswith("@"+pin) and images.exists(ref))
        for _ in range(2):
            patch = subprocess.check_output(["docker", "run", "--rm", "--network=none", "--pull=never",
                  "--memory=4g", "--cpus=1", "-w", "/app", image, "bash", "-c",
                  "git add -A && git diff --cached"], timeout=180)
            require(patch == b"", "nonempty initial diff")
        print("read-only trace, pinned workspace verified twice", sha256(trace.proof).hexdigest(), flush=True)
        if not grade:
            return
        import worker05
        row = dict(id=task, session=trace.SESSION, image=image, sha256=PATCH, patch_bytes=0, seconds=elapsed,
                   status=trace.status, unpriced=[trace.FAILED], export_recovery="read_only",
                   seconds_source="last_tool_minus_first_response_plus_first_and_failed_elapsed")
        with (d/"export-proof.json").open("xb") as f:
            f.write(trace.proof)
        with (d/"model.patch").open("xb") as f:
            f.write(patch)
        worker05.save(d/"generated.json", row)
        start = time.monotonic()
        reward = worker05.base.verify(task, image, d)
        row.update(arm=trace.ARM, index=INDEX, ids=ids, estimated_nano=trace.MAIN_NANO, resolved=reward,
                   verify_s=round(time.monotonic()-start, 2))
        worker05.save(d/"done.json", row)
        print("official verification complete", row["verify_s"], flush=True)


if __name__ == "__main__":
    import sys
    require(len(sys.argv)>=2 and sys.argv[1] in TRACES and sys.argv[2:] in ([],["verify"]), "arguments")
    main(sys.argv[2:]==["verify"], TRACES[sys.argv[1]])
