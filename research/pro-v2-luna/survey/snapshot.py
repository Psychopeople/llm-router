"""Read-only remote export of paired receipts. Do not export prompts, completions or patches."""
import gzip
from hashlib import sha256
import json
from pathlib import Path
from .submissions import submitted
import re
import shutil
import sys
import time

def rows(path):
    if not path.exists(): return []
    return [json.loads(line) for line in path.read_bytes().splitlines(True) if line.endswith(b"\n")]

def verdict(path):
    d=path.parent
    log=(d/"verification.log").read_text(errors="replace")
    def single(pattern):
        hits=re.findall("^"+pattern+"$",log,re.M)
        if len(hits)!=1: raise ValueError((d,pattern,hits[:4]))
        return hits[0]
    return dict(row=json.loads(path.read_bytes()),
        required=int(single("Required tests: ([0-9]+)")),
        passed=int(single("Required tests that passed: ([0-9]+)")),
        result=single("RESULT: (PASSED|FAILED)"),
        reward=int((d/"verifier/reward.txt").read_text()),
        patch=sha256((d/"model.patch").read_bytes()).hexdigest())

def export():
    meta=dict(exported={},free=shutil.disk_usage(".").free,ts=time.time(),
              hashes={f.name:sha256(f.read_bytes()).hexdigest() for f in
                      list(Path(".").glob("*.py"))+[Path(k) for k in ("router","prior.json","signals.csv","cw-native","stage05","mom-native",
                        "gh-table","cost-balanced.json","gh_native_build.json","adaptive-select.js",
                        "gh_driver.cjs","routing_history.cjs","prepare_routing_history.cjs",
                        "routing_history_contract.cjs","routing_save_guard.cjs",
                        "../cases.json","../pins.json","../worker_compare.py","../mini.yaml")] if f.is_file()})
    meta["queue"]=json.loads(Path("queue.json").read_bytes()) if Path("queue.json").exists() else []
    for filename, field in (("queue-move.json","handoff"),("queue-tail.json","tail_handoff")):
        if not Path(filename).exists():continue
        move=json.loads(Path(filename).read_bytes())
        with Path("run.log").open("rb") as log:
            prefix=log.read(move["bytes"])
        if len(prefix)!=move["bytes"] or sha256(prefix).hexdigest()!=move["sha256"]:
            raise ValueError("scheduler log changed after queue handoff")
        meta[field]=move
    # Verify local-only failures against the gateway byte prefixes recorded
    # immediately before the two unsent requests were continued.
    if Path("wire.jsonl").exists():
        sizes={"wire":2445034,"routing":11269078,"redeliveries":559}
        keys=(b"625f1dea5f94434484feed15bd8a4c77",b"2a28cd06b77c4e74a0fc696e1dd6663a")
        before={}
        for name,size in sizes.items():
            p=Path(name+".jsonl")
            if p.exists() and p.stat().st_size>=size:
                with p.open("rb") as f: b=f.read(size)
                if any(k in b for k in keys) or not b.endswith(b"\n"):
                    raise ValueError("nonempty earlier relay receipt")
                before[name]=[len(b),sha256(b).hexdigest()]
        meta["relay_before"]=before
    if Path("review-27/proof.json").exists():
        root=Path("review-27")
        proof=json.loads((root/"proof.json").read_bytes())
        task=json.loads(Path("../cases.json").read_bytes())[27]["id"]
        if sha256((root/"continuation.py").read_bytes()).hexdigest()!=proof["program"]:
            raise ValueError("changed recovery adapter")
        for arm in ("task","complexity"):
            a=proof["arms"][arm]
            initial=root/"initial"/arm/task
            d=Path("runs")/arm/task
            old=[sha256((initial/f).read_bytes()).hexdigest() for f in ("attempts.jsonl","choices.jsonl","traj.json")]
            new={f:sha256((d/f).read_bytes()).hexdigest() for f in ("attempts.jsonl","choices.jsonl","traj.json","model.patch","generated.json")}
            if old!=a["prior_files"] or new!=a["final_files"]:
                raise ValueError("changed original or resumed evidence")
        meta["continued"]=proof
    if Path("review-39").exists():
        import vela_extra
        vela_extra.feature()
        meta["preflight39"]=vela_extra.inspect_archive(Path("review-39/not-sent"),Path("review-39/not-sent.log"))
    if Path("judge-pins.json").exists():
        meta["pins"]=json.loads(Path("judge-pins.json").read_bytes())
        meta["scores"]={f.stem:json.loads(f.read_bytes()) for f in Path("scores").glob("*.json")}
    meta["archived_timeouts"]={str(f):sha256(f.read_bytes()).hexdigest()
                               for f in Path(".").glob("review-*/*.timeout.log")}
    meta["interruptions"]=[]
    for pattern in ("runs/*/*","interruptions/*/*/*"):
        for d in sorted(Path(".").glob(pattern)):
            if not d.is_dir(): continue
            arm,task=d.parts[-2:]
            done=d/"done.json"
            data=verdict(done) if done.exists() else {}
            if (d/"export-proof.json").exists():
                data["export_hashes"]={k:sha256((d/k).read_bytes()).hexdigest() for k in
                    ("export-proof.json","traj.json","choices.jsonl","attempts.jsonl")}
            for key in ("choices","attempts"):
                data[key]=rows(d/(key+".jsonl"))
            data["generated"]=(d/"generated.json").exists()
            if pattern.startswith("runs"):
                if data["generated"]:
                    data["submission"]=submitted(d/"generated.json")
                    data["patch"]=sha256((d/"model.patch").read_bytes()).hexdigest()
                meta["exported"].setdefault(arm,{})[task]=data
            else: meta["interruptions"].append(dict(key=d.parts[-3],arm=arm,task=task,**data))
    for key in ("routing","wire","redeliveries"):
        meta[key]=rows(Path(key+".jsonl"))
    if Path("adaptive.json").exists():meta["adaptive"]=json.loads(Path("adaptive.json").read_bytes())
    sys.stdout.buffer.write(gzip.compress(json.dumps(meta,separators=(",",":")).encode(),compresslevel=3))

if __name__=="__main__":export()
