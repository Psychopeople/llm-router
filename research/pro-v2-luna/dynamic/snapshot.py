"""Remote, read-only. Export accounting and verdicts without prompts or patches."""
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import sys
import time


def rows(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_bytes().splitlines(True) if line.endswith(b"\n")]


def verdict(path):
    d = path.parent
    data = (d/"verification.log").read_text(errors="replace")

    def one(pattern):
        v = re.findall("^"+pattern+"$",data,re.M)
        if len(v)!=1:
            raise ValueError((d,pattern,v))
        return v[0]

    return dict(row=json.loads(path.read_bytes()),
                required=int(one("Required tests: ([0-9]+)")),
                passed=int(one("Required tests that passed: ([0-9]+)")),
                result=one("RESULT: (PASSED|FAILED)"),
                reward=int((d/"verifier/reward.txt").read_text()),
                patch=sha256((d/"model.patch").read_bytes()).hexdigest())


def main():
    exported = {}
    for path in sorted(Path("runs").glob("*/*")):
        arm, task = path.parts[-2:]
        done = path/"done.json"
        data = verdict(done) if done.exists() else {}
        for key in ("choices", "attempts"):
            data[key] = rows(path/(key+".jsonl"))
        data["generated"] = (path/"generated.json").exists()
        exported.setdefault(arm, {})[task] = data
    payload = dict(exported=exported, free=shutil.disk_usage(".").free, ts=time.time(),
                   log=Path("run.log").read_text(errors="replace").splitlines()[-6:],
                   router=sha256(Path("router").read_bytes()).hexdigest(),
                   prior=json.loads(Path("prior.json").read_bytes()))
    payload["interruptions"]=[]
    for d in sorted(Path("interruptions").glob("*/*/*")):
        key,arm,task=d.parts[-3:]
        if not d.is_dir() or any((d/name).exists() for name in ("model.patch","generated.json","done.json")):
            raise ValueError("unexpected artifact in pre-generation archive")
        payload["interruptions"].append(dict(key=key,arm=arm,task=task,
            attempts=rows(d/"attempts.jsonl"),choices=rows(d/"choices.jsonl")))
    for key in ("routing", "wire", "redeliveries"):
        payload[key] = rows(Path(key+".jsonl"))
    sys.stdout.buffer.write(gzip.compress(json.dumps(payload,separators=(",",":")).encode()))


if __name__ == "__main__":
    main()
