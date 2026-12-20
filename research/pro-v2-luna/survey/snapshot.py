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

def verifier_timeout(root,d,submission):
    """Observe only a terminal subprocess timeout. Never create a reward or edit the run."""
    arm,i=submission["arm"],submission["index"]
    name=f"{i}-{arm}.log"
    log=root/name
    if not log.exists() or not (d/"verification.log").exists():
        return None
    error=log.read_bytes()
    if b"subprocess.TimeoutExpired:" not in error:
        return None
    scheduler=(root/"run.log").read_bytes()
    if not scheduler.rstrip().endswith(f"RuntimeError: review {name} verify (1)".encode()):
        # Wait for the scheduler to exit. Other verifiers may still be running.
        return None
    if (root/"run.pid").exists() and Path("/proc",(root/"run.pid").read_text().strip()).exists():
        return None
    # subprocess.run can show the time remaining at wait() after dispatch.
    # Bind the full deadline and permit at most 1 ms of local bookkeeping.
    cmd=rb"^subprocess\.TimeoutExpired: Command '\['docker', 'exec', '([a-f0-9]{64})', 'bash', '/tests/test\.sh'\]' timed out after (3000(?:\.0+)?|2999\.999[0-9]*) seconds$"
    matched=re.findall(cmd,error,re.M)
    started=re.findall(rb"^(\d+) VERIFY "+f"{i} {arm}".encode()+rb"$",scheduler,re.M)
    report=(d/"verification.log").read_bytes()
    if (len(matched)!=1 or len(started)!=1 or error.count(b"subprocess.TimeoutExpired:")!=1
            or not re.search(cmd,error.strip().splitlines()[-1]) or not report
            or re.search(rb"^(?:RESULT:|Required tests(?: that passed)?:)",report,re.M)
            or (d/"done.json").exists() or (d/"verifier/reward.txt").exists()
            or (root/f"{i}.sent").exists() or f" OK {i} {arm} verify".encode() in scheduler):
        raise ValueError("ambiguous verifier outcome")
    end=log.stat().st_mtime_ns
    if end//10**9-int(started[0])<2999:
        raise ValueError("premature verifier timeout")
    files={p.name:sha256(p.read_bytes()).hexdigest() for p in
           [log,root/"run.log",root/"worker05.py",root.parent/"worker_compare.py",
            *(d/f for f in ("generated.json","traj.json","attempts.jsonl","choices.jsonl","verification.log","model.patch"))]}
    if arm=="adaptive":
        files[f"{i}.lease"]=sha256((root/f"{i}.lease").read_bytes()).hexdigest()
    # Bind the terminal logs to the exact prefixes seen while the worker was live.
    before={}
    if (arm,i)==("adaptive",20):
        for key,record,size in ((name,error,2099),("run.log",scheduler,19572)):
            before[key]=[size,sha256(record[:size]).hexdigest()]
    return dict(arm=arm,index=i,node=int((root/"node-id").read_text()),session=submission["session"],
                reason="verifier_timeout",limit_s=3000,started_scheduler_s=int(started[0]),worker_log_mtime_ns=end,
                container_sha256=sha256(matched[0][0]).hexdigest(),reported_wait_s=matched[0][1].decode(),
                prefixes=before,files=files)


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
                    data["trace_sha256"]=sha256((d/"traj.json").read_bytes()).hexdigest()
                    data["patch"]=sha256((d/"model.patch").read_bytes()).hexdigest()
                    if not done.exists():
                        proof=verifier_timeout(Path.cwd(),d,data["submission"])
                        if proof is not None:data["verifier_timeout"]=proof
                meta["exported"].setdefault(arm,{})[task]=data
            else: meta["interruptions"].append(dict(key=d.parts[-3],arm=arm,task=task,**data))
    for key in ("routing","wire","redeliveries"):
        meta[key]=rows(Path(key+".jsonl"))
    if Path("adaptive.json").exists():meta["adaptive"]=json.loads(Path("adaptive.json").read_bytes())
    sys.stdout.buffer.write(gzip.compress(json.dumps(meta,separators=(",",":")).encode(),compresslevel=3))

if __name__=="__main__":export()
