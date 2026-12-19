"""One-time export of the workspace at the catalog HTTP 500, index 17.

Accept only the frozen trace. Replay recorded writes in networkless containers,
never the tests, agent or unfinished request. Require the original intermediate
file listings, formatting, printed source, diffstat and final diff suffix.
"""
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess as sp

INDEX=17
ARM="catalog"
FAILED="c9ca8eaa4e0946a29cf76341c1dec0b5"
ORIGINAL={"attempts.jsonl":"b375450e3e9f438ff878949a91a5f7349f5cfc378e3902fb07138c619a1df57d",
          "choices.jsonl":"ba8c19c62303a2bfcc183b11c27497b1944770581743348b2564691cf4451e15",
          "traj.json":"7f413b3b88939f56480fe818e15b59fb6d11da2b000c78fafc9e2bf654bcc110"}
PATCH="6360fae2c41007c9c5baaa4cf7f0e33ea7157d7f7ff35e9d3e294cd4b08ab3de"
MAIN_NANO=31442785
ROUTER_NANO=1729200
CUT="\n___END_RECORDED_CHECK_17___\n"


def require(ok,reason):
    if not ok:raise ValueError(reason)


def sha(data):
    return sha256(data).hexdigest()


def read(p,task):
    for k,h in ORIGINAL.items():require(sha((p/k).read_bytes())==h,"changed file "+k)
    v=json.loads((p/"traj.json").read_bytes())
    m=v["messages"]
    args,choices=([json.loads(x) for x in (p/k).read_bytes().splitlines()] for k in ("attempts.jsonl","choices.jsonl"))
    ids=[a["calibration_id"] for a in args]
    session=sha(f"survey05n/{ARM}/{task}".encode())[:32]
    require(v["info"]["exit_status"]=="InternalServerError" and m[-1]["role"]=="exit" and
            len(set(ids))==len(ids)==len(choices)==30 and ids[-1]==FAILED and args[-1]["http_status"]==500,
            "unexpected exit")
    require(all(a["session"]==c["session"]==session and a["calibration_id"]==c["calibration_id"] and
                c["catalog_receipt"]["id"]==sha(("catalog-id/"+a["calibration_id"]).encode())[:32]
                for a,c in zip(args,choices,strict=True)),"request binding")
    require([a["outcome"] for a in args]==["action"]*29+["error"] and
            sum(round(a["estimate"]*1e9) for a in args[:-1])==MAIN_NANO and not args[-1].get("usage"),"usage")
    cmd,res={},{}
    pending={}
    for j,item in enumerate(m):
        if item["role"]=="assistant":
            require(item["extra"]["calibration_id"]==ids[len(cmd)],"missing answer")
            cmd[j]=[]
            res[j]=[]
            for c in item["tool_calls"]:
                require(c["id"] not in pending and c["function"]["name"]=="bash","unexpected command")
                cmd[j].append(json.loads(c["function"]["arguments"])["command"])
                pending[c["id"]]=j
        elif item["role"]=="tool":
            res[pending.pop(item["tool_call_id"])].append(json.loads(item["content"]))
    require(not pending and len(cmd)==29 and sum(map(len,cmd.values()))==37,"tool count")
    # The error occurred after the last tool returned, without another response.
    elapsed=round(m[-2]["extra"]["timestamp"]-m[2]["extra"]["timestamp"]+args[0]["elapsed_s"]+args[-1]["elapsed_s"],2)
    return cmd,res,session,ids,elapsed


def program(cmd,res):
    actions=["set -e","cd /app","git update-index --refresh","test -z \"$(git status --porcelain)\""]
    outputs=[]
    def confirm(key,script,expected):
        require(expected and "go test " not in script and "/tmp/" not in script,"unsafe checkpoint "+key)
        actions.extend((script.strip(),"printf '"+CUT+"'"))
        outputs.append((key,expected.encode()))
    for k in (24,30):
        confirm(str(k),cmd[k][0],res[k][0]["output"])
    actions.append(cmd[36][0])
    for k,marker in ((38,"\nPATH=/usr/local/go/bin:$PATH go test "),(40,"\n/usr/local/go/bin/go test ")):
        before,sep,_=cmd[k][0].partition(marker)
        require(sep and "gofmt -w " in before,"unexpected test delimiter")
        actions.append(before)
    confirm("44",cmd[44][0],res[44][0]["output"])
    before,sep,_=cmd[46][0].partition("\n/usr/local/go/bin/go test ")
    require(sep and "gofmt -w " in before,"test file edit")
    actions.append(before)
    confirm("48a",cmd[48][0].split(" && test -f /tmp/")[0],res[48][0]["output"])
    confirm("48b",cmd[48][1],res[48][1]["output"])
    confirm("51",cmd[51][0].split(" && /usr/local/go/bin/go test")[0],res[51][0]["output"])
    confirm("57",cmd[57][0].split(" && if test -f /tmp/")[0],res[57][0]["output"].removesuffix("Tests still running\n"))
    confirm("59","git diff -- "+cmd[59][0].split("; git diff -- ")[-1],res[59][0]["output_tail"])
    confirm("61",cmd[61][1],res[61][1]["output"])
    actions.append("git add -A && git diff --cached")
    script="\n".join(actions)+"\n"
    require("go test " not in script and "/tmp/" not in script and "pytest " not in script,"tests in replay")
    return script.encode(),outputs


def verify_stdout(data,outputs):
    *parts,patch=data.split(CUT.encode())
    require(len(parts)==len(outputs),"checkpoint count")
    for actual,(k,target) in zip(parts,outputs,strict=True):
        ok=actual.endswith(target) if k=="59" else actual==target
        if not ok:raise ValueError(f"checkpoint {k} mismatch {len(actual)} vs {len(target)} bytes")
    names=re.findall(rb"(?m)^diff --git a/([^ ]+) b/([^\n]+)$",patch)
    require(len(names)==13 and all(a==b and a.startswith(b"internal/") and a.endswith(b".go") for a,b in names),
            "unexpected files")
    return patch


def replay(image,script,outputs):
    base=["docker","run","-i","--rm","--network=none","--pull=never","--cpus=1","--memory=4g",
          "-w","/app",image,"bash"]
    run=sp.run(base+["-s"],input=script,timeout=180,capture_output=True)
    require(run.returncode==0,"replay exited "+str(run.returncode)+" "+run.stderr.decode(errors="replace")[:180])
    return verify_stdout(run.stdout,outputs)


def main(save=False):
    import fcntl,images
    require(Path.cwd().name=="survey05n" and Path("node-id").read_text().strip()=="2","wrong host")
    task=json.loads(Path("../cases.json").read_bytes())[INDEX]["id"]
    p=Path("runs")/ARM/task
    with (p/"worker.lock").open("r") as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(not any((p/k).exists() for k in ("model.patch","generated.json","verification.log","done.json","export-proof.json")),
                "workspace or verdict exists")
        image=next(r for r in images.refs(INDEX,2) if images.exists(r))
        cmd,res,session,ids,elapsed=read(p,task)
        script,outputs=program(cmd,res)
        patch=replay(image,script,outputs)
        print("checked",len(outputs),len(patch),sha(patch),elapsed,flush=True)
        if not save:return
        require(sha(patch)==PATCH and replay(image,script,outputs)==patch,"not deterministic")
        proof=dict(original=ORIGINAL,script_hash=sha(script),patch=sha(patch),commands=[24,30,36,38,40,46,57],
                   checks={k:sha(expected) for k,expected in outputs},failed=FAILED)
        receipt=dict(id=task,session=session,status="InternalServerError",seconds=elapsed,image=image,
                     patch_bytes=len(patch),sha256=sha(patch),export_recovery="recorded_writes",
                     seconds_source="last_tool_minus_first_response_plus_first_and_failed_elapsed",unpriced=[FAILED])
        with (p/"export-proof.json").open("x") as f:json.dump(proof,f)
        with (p/"model.patch").open("xb") as f:f.write(patch)
        with (p/"generated.json").open("x") as f:json.dump(receipt,f)
        print("export proof",sha((p/"export-proof.json").read_bytes()),flush=True)


PROOF="66e2b2c9f91ecf3aa366d77761e45be576339de4d42aa108b3fbfaa176b44d00"


def verify():
    """Same verifier, partial API subtotal. Never replace the missing usage."""
    import fcntl,time
    root=Path.cwd()
    require(root.name=="survey05n" and Path("node-id").read_text().strip()=="2","wrong host")
    require(Path("pause").read_text().strip().endswith(" 7 17"),"scheduler not paused")
    task=json.loads(Path("../cases.json").read_bytes())[INDEX]["id"]
    pin=json.loads(Path("../pins.json").read_bytes())[task]
    p=root/"runs"/ARM/task
    with (p/"worker.lock").open("r") as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(not any((p/k).exists() for k in ("verification.log","verifier","done.json")),"already graded")
        require(sha((p/"export-proof.json").read_bytes())==PROOF and sha((p/"model.patch").read_bytes())==PATCH,"proof")
        _,_,session,ids,elapsed=read(p,task)
        row=json.loads((p/"generated.json").read_bytes())
        require(row["session"]==session and row["status"]=="InternalServerError" and row["seconds"]==elapsed and
                row["sha256"]==PATCH and row["id"]==task and row["image"].endswith("@"+pin) and
                row["unpriced"]==[FAILED],"generation metadata")
        # worker_compare.measure expects an estimate on every row. Record the
        # original failed ID and the known subtotal. The verifier is unchanged.
        row.update(index=INDEX,arm=ARM,ids=ids,estimated_nano=MAIN_NANO)
        import worker05
        start=time.monotonic()
        reward=worker05.base.verify(task,row["image"],p)
        row.update(resolved=reward,verify_s=round(time.monotonic()-start,2))
        worker05.save(p/"done.json",row)
        print("official verification finished",row["verify_s"],flush=True)


if __name__=="__main__":
    import sys
    if sys.argv[1:]==["verify"]:verify()
    elif sys.argv[1:]==["export"]:main(True)
    elif not sys.argv[1:]:main()
    else:raise ValueError("expected no option, export or verify")
