"""Bind both unsent requests on worker 1 to their original, immutable prefixes."""
from hashlib import sha256
import json
from pathlib import Path
import sys

if __package__:
    from . import resume_unsent as src

PROGRAM = "4c0d60cd618a6143ba2e20d25fa96468800bfacd9f9cafe115f686583da70f15"
WORKSPACE = "b6a7b36e8cf2fbf587af5fa03da4604711464ce0e4f6cd6d4532cfafd6a9ce26"
BEFORE = {
    "wire":[2445034,"92df324a9d33382b58969a8e37558d6392fe95dc0cc78ff2a8849d2fd8c1e95c"],
    "routing":[11269078,"8e6e8a314bd6134cace99ed2237a819b147940a8c0d7ed2a88c01741af78d0dd"],
    "redeliveries":[559,"8b9197ada623597cf6736aa858b44e863e2b3fc6d6d4885b05078ce2f4262ed2"],
}


def require(value, message):
    if not value:
        raise ValueError("case 27 archive: "+message)


def digest(data):
    return sha256(data).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def status(root, name):
    return Path("/proc", (root/(name+".pid")).read_text().strip()).exists()


def validate_arm(root, initial, target, arm, src):
    attempts,choices,prefix,cost=src.read_history(initial,arm)
    session,key,n,*hashes=src.H[arm]
    before=load(target/"before.json")
    require(before==load(root/(arm+".probe.json")) and before["prior_files"]==hashes and
            before["workspace"]==(WORKSPACE if arm=="task" else None) and
            before["history"]==digest(json.dumps(prefix,sort_keys=True).encode()) and
            before["request_input"]==choices[-1]["input_sha256"] and before["cost"]==cost and
            (before["session"],before["key"],before["step"],before["arm"])==(session,key,n,arm),"probe")
    final=[json.loads(t) for t in (target/"attempts.jsonl").read_bytes().splitlines()]
    actual=[json.loads(t) for t in (target/"choices.jsonl").read_bytes().splitlines()]
    require(final[:n-1]==attempts[:-1] and actual[:n]==choices and len(final)==len(actual)>=n and
            all(a["session"]==c["session"]==session and a["policy"]==c["policy"]==arm and
                a["calibration_id"]==c["calibration_id"] and a["outcome"] in ("action","format_error")
                for a,c in zip(final,actual,strict=True)),"different decisions or attempts")
    ids=[r["calibration_id"] for r in final]
    require(len(set(ids))==len(ids) and ids[n-1]==key,"request order")
    traj=load(target/"traj.json")
    messages=traj["messages"]
    stats=traj["info"]["model_stats"]
    require(messages[:len(prefix)]==prefix and messages[-1]["role"]=="exit" and
            [m["extra"]["calibration_id"] for m in messages if m.get("extra",{}).get("calibration_id")]==ids
            and stats["api_calls"]==len(ids) and
            abs(stats["instance_cost"]-sum(r["estimate"] for r in final))<1e-10,"history or ledger")
    timing=load(target/"timing.json")
    row=load(target/"generated.json")
    body=(target/"model.patch").read_bytes()
    require(row["session"]==session and row["image"]==before["image"] and row["id"]==initial.name and
            row["status"]==traj["info"]["exit_status"] and row["patch_bytes"]==len(body)
            and row["sha256"]==digest(body) and timing["start"]==before["start"] and
            timing["start"]<=timing["resumed"]<timing["end"] and
            timing["end"]-timing["resumed"]>=row["seconds"]-0.02, "generation")
    generated=dict(row,seconds=round(timing["end"]-timing["start"],2),continued_at=key)
    out={f:(target/f).read_bytes() for f in (*src.FILES,"model.patch")}
    out["generated.json"]=json.dumps(generated).encode()
    proof=dict(before|timing,segment_s=row["seconds"],elapsed_s=generated["seconds"],
               requests=len(ids),nano=sum(round(r["estimate"]*1e9) for r in final),
               prefix_messages=len(prefix),final_files={k:digest(v) for k,v in out.items()})
    return proof,out


def remote(stage):
    import fcntl,platform,types
    here=Path.cwd()
    root=here/"review-27"
    require(stage in ("inspect","install") and here.name=="survey05n" and
            (here/"node-id").read_text().strip()=="1" and platform.release()=="5.15.0-204-generic" and
            (here/"stop").read_text().startswith("disk transfer after") and (here/"27.sent").is_file(),"identity")
    program=(root/"continuation.py").read_bytes()
    require(digest(program)==PROGRAM and load(root/"preflight.json")==BEFORE,"source program or preflight")
    src=types.ModuleType("resume_unsent")
    exec(compile(program,"review-27/continuation.py","exec"),src.__dict__)
    lock=(here/"run.lock").open("r")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    task=load(here.parent/"cases.json")[src.INDEX]["id"]
    proof=dict(program=PROGRAM,preflight=BEFORE,arms={})
    outputs={}
    locks=[]
    for arm in src.H:
        require(not status(root,arm),"still active "+arm)
        initial=here/"runs"/arm/task
        require(not any((initial/f).exists() for f in ("model.patch","done.json","generated.json")),"already exported")
        file=(initial/"worker.lock").open("r")
        fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        locks.append(file)
        live=root/"live"/arm/task
        proof["arms"][arm], outputs[arm]=validate_arm(root,initial,live,arm,src)
    if stage=="install":
        require(proof==json.loads(sys.stdin.buffer.read()) and not status(root,"transport"),"not accepted")
        for arm in src.H:
            initial=here/"runs"/arm/task
            archive=root/"initial"/arm/task
            archive.mkdir(parents=True,exist_ok=False)
            for filename in src.FILES:
                (archive/filename).write_bytes((initial/filename).read_bytes())
            src.read_history(archive,arm)
        for arm,out in outputs.items():
            d=here/"runs"/arm/task
            for filename,content in out.items():
                tmp=d/(filename+".continue")
                with tmp.open("xb") as file:
                    file.write(content)
                tmp.replace(d/filename)
        with (root/"proof.json").open("x") as file:
            json.dump(proof,file,sort_keys=True)
    print(json.dumps(proof))


def verify(data,evidence,final):
    proof=data[1].get("continued")
    if not proof:
        require(not final and not any(s.get("tail_handoff") for s in data),"missing relay archive")
        return
    require(proof==load(Path(__file__).with_name("continuation27.json")) and proof["program"]==PROGRAM and
            digest(Path(src.__file__).read_bytes().replace(b"\r\n",b"\n"))==PROGRAM and
            data[0].get("relay_before")==proof["preflight"]==BEFORE and set(proof["arms"])==set(src.H),
            "gateway prefix or proof")
    for arm,(session,key,n,*hashes) in src.H.items():
        v=proof["arms"][arm]
        require((v["session"],v["key"],v["step"],v["prior_files"])==(session,key,n,hashes)
                and v["workspace"]==(WORKSPACE if arm=="task" else None),"original session")
        rec=evidence[arm].get(src.INDEX)
        if not rec:
            require(not final,"missing grade")
            continue
        row=rec["row"]
        require(row["continued_at"]==row["ids"][n-1]==key and row["session"]==session and
                row["estimated_nano"]==v["nano"] and row["seconds"]==v["elapsed_s"] and
                row["sha256"]==v["final_files"]["model.patch"] and len(row["ids"])==v["requests"]
                and rec["choices"][n-1]["input_sha256"]==v["request_input"] and
                abs(sum(a["estimate"] for a in rec["attempts"][:n-1])-v["cost"])<1e-12,
                "continuation evidence or charge")
        require(sum(v["id"]==key for v in data[0]["wire"])==1 and
                sum(q["calibration_id"]==key and q["status_code"]==200 for q in data[0]["routing"])==1
                and all(x["id"]!=key for x in data[0]["redeliveries"]),"nonunique delivery")


def inspect_remote(install=False):
    from .fleet import remote as send, RUN
    from shlex import quote
    source=Path(__file__).read_text(encoding="utf8")
    path=Path(__file__).with_name("continuation27.json")
    stage="install" if install else "inspect"
    command="cd "+RUN+";python3 -B -c "+quote(source)+" "+stage
    doc=json.loads(send(1,command,path.read_bytes() if install else b""))
    if path.exists():
        require(doc==load(path),"changed proof")
    else:
        with path.open("x",encoding="utf8") as f:
            json.dump(doc,f,sort_keys=True,indent=2)
            f.write("\n")
    for arm,r in doc["arms"].items():
        print(stage,arm,r["step"],r["requests"],r["nano"],r["elapsed_s"])


if __name__=="__main__":
    require(sys.argv[1:] in (["inspect"],["install"]),"action")
    if __package__:
        inspect_remote(sys.argv[1]=="install")
    else:
        remote(sys.argv[1])
