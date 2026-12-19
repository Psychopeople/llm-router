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


def local(path):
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
    dest=root/"recovery"/("check-"+spec["arm"]+"-"+str(spec["index"]))
    dest.mkdir(parents=True,exist_ok=False)
    import images
    image=next(im for im in images.refs(spec["index"],n) if images.exists(im))
    import worker05 as w
    import httpx
    from scripts import calibration_agent
    choices=spec["choices"]
    attempts=spec["attempts"]
    w.arm=spec["arm"]
    w.router=w.Survey(w.arm,choices[0].get("lease"))
    require(w.base.cases[spec["index"]]["id"]==spec["task"],"wrong task")
    count=0

    def key():
        require(count<len(choices),"no additional model requests allowed")
        return uuid.UUID(hex=choices[count]["calibration_id"])

    def records(kind):
        return [json.loads(line) for line in (dest/(kind+".jsonl")).read_bytes().splitlines()]

    original_send=httpx.Client.send
    def restricted(client,request,**kwargs):
        nonlocal count
        require(count<len(choices),"redelivery exhausted")
        old=choices[count]
        authorize(old,request)
        current=records("choices")
        require(len(current)==count+1 and same(old,current[-1],{"latency_us"}),
                f"reconstructed evidence differs at request {count+1}")
        count+=1
        print("MATCH",count,flush=True)
        response=original_send(client,request,**kwargs)
        require(response.status_code==200, f"gateway refused request {count}: {response.status_code}")
        data=response.json()
        require(data["usage"]["prompt_tokens"]==attempts[count-1]["usage"]["prompt_tokens"] and
                data["usage"]["completion_tokens"]==attempts[count-1]["usage"]["completion_tokens"],
                "token mismatch")
        return response

    calibration_agent.uuid4=key
    httpx.Client.send=restricted
    try:
        w.base.run(spec["task"],image,dest)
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
    local(Path(sys.argv[1]).resolve())
