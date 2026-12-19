"""Recover a completed, ungraded solver from a still-running deduplicating gateway.

No new keys are allowed. Replay the same visible inputs in an isolated image,
halt on the first divergence and keep everything outside of official runs.
Does not start the verifier, copy data into a study, or post workflow feedback.
"""
from hashlib import sha256
import json
from pathlib import Path
import sys
import uuid


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def ticket(meta, cases, index, arm, source, destination):
    require(arm in ("adaptive","stage") and source!=destination, "unsupported case")
    task=cases[index]["id"]
    v=meta[source]["exported"][arm][task]
    require(v["generated"] and "row" not in v, "requires completed ungraded generation")
    session=sha256(f"survey05n/{arm}/{task}".encode()).hexdigest()[:32]
    rows=[q for q in meta[0]["routing"] if q["session_id"]==session]
    wire=[w for w in meta[0]["wire"] if w["session"]==session]
    ids=[q["calibration_id"] for q in rows]
    require(ids and len(set(ids))==len(ids) and ids==[w["id"] for w in wire] and
            ids==[c["calibration_id"] for c in v["choices"]]==[a["calibration_id"] for a in v["attempts"]],
            "incomplete or duplicate IDs")
    for w,q,c,a in zip(wire,rows,v["choices"],v["attempts"],strict=True):
        require(c["session"]==a["session"]==session and c["policy"]==a["policy"]==arm and
                q["status_code"]==q["http_status_code"]==200 and
                q["upstream_model"]==w["wire_model"]==a["model"]=="gpt-6-luna" and
                a["effort"]==c["effort"]==w["wire_effort"]==q["profile"] and
                a["step"]==c["step"]==q["step_index"] and a["attempt"]==c["attempt"]==q["attempt_index"] and
                a["outcome"] in ("action","format_error") and a["usage"] and
                abs(a["estimate"]-q["estimated_cost_usd"])<1e-10,"uncertain receipt")
    require(not meta[destination]["exported"].get(arm,{}).get(task), "duplicate destination")
    return dict(index=index,arm=arm,task=task,session=session,destination=destination,
                choices=v["choices"],attempts=v["attempts"])


def authorize(c, request):
    h=request.headers
    require(request.method=="POST" and str(request.url)=="http://127.0.0.1:28708/v1/chat/completions"
            and h.get("x-router-calibration-id")==c["calibration_id"] and h.get("x-session-id")==c["session"]
            and h.get("x-agent-step")==str(c["step"]) and h.get("x-agent-attempt")==str(c["attempt"])
            and json.loads(request.content)["model"]==c["effort"], "outside exact receipt list")


def same(a,b,ignore):
    return {k:v for k,v in a.items() if k not in ignore}=={k:v for k,v in b.items() if k not in ignore}


def attest(spec):
    """Run on the gateway. Refuse any reset, missing completion or changed binary."""
    import datetime
    import os
    import time
    home=Path.cwd()
    pid=int(Path("gateway.pid").read_text())
    proc=Path("/proc")/str(pid)
    require((proc/"cwd").resolve()==home.parent and
            (proc/"cmdline").read_bytes().rstrip(b"\0").split(b"\0")[-1]==b"control.py","gateway identity")
    pin="a5c3985297e02506d6d45334eca24304fed8c29d5534e98d37d497b9f66e8d1d"
    require(sha256(Path("gateway04.py").read_bytes()).hexdigest()==pin,"unrecognized deduplicator")
    boot=time.time()-float(Path("/proc/uptime").read_text().split()[0])
    started=boot+int((proc/"stat").read_text().split()[21])/os.sysconf("SC_CLK_TCK")
    def ledger(name):
        return [json.loads(l) for l in Path(name+".jsonl").read_bytes().splitlines(True) if l.endswith(b"\n")]
    receipts=ledger("routing")
    require(datetime.datetime.fromisoformat(receipts[0]["ts"]).timestamp()>started,"gateway restarted")
    session=spec["session"]
    keys=[c["calibration_id"] for c in spec["choices"]]
    active=[q for q in receipts if q["session_id"]==session]
    require(keys and len(set(keys))==len(keys) and keys==[q["calibration_id"] for q in active]
            and keys==[w["id"] for w in ledger("wire") if w["session"]==session]
            and all(q["status_code"]==q["http_status_code"]==200 for q in active),"live receipt disagreement")
    last=json.loads(Path("adaptive.json").read_bytes())[-1]
    require(last["index"]==spec["index"] and "feedback" not in last,"feedback already processed")
    return dict(started=started,keys=keys,checked=time.time())


def reordered_first(old, new):
    """One reviewed, read-only pwd + missing rg diagnostic on case 18."""
    command="627f93bde5b46c9ea34bca6e8b9d6f76e0ed611d4aa964e69d0df3f7a3f7ce0b"
    if len(old)!=len(new) or len(old)!=1:
        return False
    a,b=old[0],new[0]
    return (a["command_hash"]==command and a["returncode"]==127 and a["issue"]=="missing"
            and same(a,b,{"output_hash"}) and a["output_hash"]!=b["output_hash"])


def readonly_environment(base,record):
    """Only repeat the exact inert diagnostic. No output transformations."""
    import threading
    lock=threading.Lock()
    expected=record[1]["evidence"]["calls"]
    reviewed='cd /app && pwd && rg -n "useShouldMoveOut|ConversationView" . --glob \'!node_modules\''
    require(len(expected)==1 and expected[0]["returncode"]==127 and
            expected[0]["command_hash"]==sha256(reviewed.encode()).hexdigest(),"unreviewed first batch")

    class Observed(base):
        checked=False
        def execute(self, action, *args, **kwargs):
            with lock:
                first=not self.checked
                self.checked=True
            if not first:
                return super().execute(action,*args,**kwargs)
            require(action.get("command")==reviewed,"unexpected first command")
            for k in range(40):
                result=super().execute(action,*args,**kwargs)
                require(result["returncode"]==127 and not result.get("exception_info"),"unexpected first result")
                observed=sha256(result["output"].encode()).hexdigest()
                print("DIAGNOSTIC",k,observed,flush=True)
                if observed==expected[0]["output_hash"]:
                    return result
            raise ValueError("unable to reproduce diagnostic order")
    return Observed


def local(path, retry_order=False, same_container=False):
    # Run using a packet checked against an active gateway's live ledger. The
    # gateway also rejects differing raw bytes or routing headers with HTTP 409.
    root=Path.cwd()
    n=int((root/"node-id").read_text())
    spec=json.loads(path.read_bytes())
    require(root.name=="survey05n" and spec["destination"]==n,"wrong worker")
    import time
    require(abs(time.time()-spec["proof"]["checked"])<=90 and
            spec["proof"]["keys"]==[c["calibration_id"] for c in spec["choices"]],"missing or stale live proof")
    require(sha256((root/"channel.py").read_bytes()).hexdigest()==
            "016f476551afde8a5bdbe53a86ede825df389eb0ce9dec2110dc7148119fe9cc","unexpected channel")
    if retry_order:
        require(spec["index"]==18 and spec["arm"]=="adaptive","unreviewed read-only case")
    if same_container:
        require(not retry_order and spec["index"]==18 and spec["arm"]=="adaptive","unreviewed batch")
    label="diagnostic-" if same_container else "streams-" if retry_order else "check-"
    folder=root/"recovery"/(label+spec["arm"]+"-"+str(spec["index"]))
    folder.mkdir(parents=True,exist_ok=False)
    import images
    image=next(im for im in images.refs(spec["index"],n) if images.exists(im))
    import worker05 as w
    import httpx
    from scripts import calibration_agent
    choices=spec["choices"]
    attempts=spec["attempts"]
    w.arm=spec["arm"]
    cached_first=None
    if same_container:
        w.base.DockerEnvironment=readonly_environment(w.base.DockerEnvironment,choices)
    require(w.base.cases[spec["index"]]["id"]==spec["task"],"wrong task")
    count=0

    def key():
        require(count<len(choices),"no additional model requests allowed")
        return uuid.UUID(hex=choices[count]["calibration_id"])

    def records(kind):
        return [json.loads(line) for line in (dest/(kind+".jsonl")).read_bytes().splitlines()]

    original_send=httpx.Client.send
    def restricted(client,request,**kwargs):
        nonlocal count,cached_first,order_mismatch
        require(count<len(choices),"redelivery exhausted")
        old=choices[count]
        authorize(old,request)
        current=records("choices")
        if len(current)==count+1 and not same(old,current[-1],{"latency_us"}):
            order_mismatch=retry_order and count==1 and reordered_first(
                old["evidence"]["calls"],current[-1]["evidence"]["calls"])
            raise ValueError(f"reconstructed evidence differs at request {count+1}")
        require(len(current)==count+1,"unexpected attempt sequence")
        count+=1
        print("MATCH",count,flush=True)
        if count==1 and cached_first:
            saved,raw=cached_first
            require(saved==request.content,"changed opening bytes")
            return httpx.Response(200,content=raw,headers={"Content-Type":"application/json"},request=request)
        response=original_send(client,request,**kwargs)
        require(response.status_code==200, f"gateway refused request {count}: {response.status_code}")
        data=response.json()
        require(data["usage"]["prompt_tokens"]==attempts[count-1]["usage"]["prompt_tokens"] and
                data["usage"]["completion_tokens"]==attempts[count-1]["usage"]["completion_tokens"],
                "token mismatch")
        if count==1:
            cached_first=(request.content,response.content)
        return response

    calibration_agent.uuid4=key
    httpx.Client.send=restricted
    for trial in range(16 if retry_order else 1):
        count=0
        order_mismatch=False
        dest=folder
        if retry_order:
            dest=folder/str(trial)
            dest.mkdir()
        w.router=w.Survey(w.arm,choices[0].get("lease"))
        try:
            w.base.run(spec["task"],image,dest)
            break
        except Exception:
            if not order_mismatch or trial==15:raise
            print("STREAM_ORDER_DIFFERENCE",trial,flush=True)
        finally:
            w.router.close()
    recovered=records("attempts")
    require(count==len(choices)==len(recovered) and all(same(a,b,{"elapsed_s"}) for a,b in
            zip(attempts,recovered,strict=True)),"attempt mismatch")
    gen=w.base.measure(spec["task"],dest)
    require(gen["status"]=="Submitted" and gen["session"]==spec["session"] and
            sha256((dest/"model.patch").read_bytes()).hexdigest()==gen["sha256"],"incomplete submission")
    (dest/"exact.json").write_text(json.dumps(gen))
    print("RECOVERED",count,gen["sha256"],gen["patch_bytes"])


if __name__=="__main__":
    local(Path(sys.argv[1]).resolve(),"--first-stream-order" in sys.argv,"--inspect-first" in sys.argv)
