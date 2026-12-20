"""Case 27 only: resume two locally refused, never-forwarded requests.

This is neither a retry policy nor a replacement executor. Rehydrate the
original model/agent state and then delegate to the pinned worker. Only
the archived request IDs are eligible. The production files are untouched
until the continuation has submitted and a separate audit accepts it.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch
from uuid import UUID

INDEX = 27
H = {
    "task": ("49f763eaccecacb8bf0bd4a7342d3626","625f1dea5f94434484feed15bd8a4c77",15,
        "bc4f9ebbf51d77cf8e9cad8d37171d79d41697045ad6b27e79d57ac5c3d9ca41",
        "ea50126ae78a8786a1a67209dd871d357d6b64c4f7024c22876f6ed7413b1cad",
        "94f67d08ca3bb71bb70305514c1f761078112fbca32d16fc372df3c69ccc38f6"),
    "complexity": ("217e7bcf7b9edde44a7009a4805fa94e","2a28cd06b77c4e74a0fc696e1dd6663a",1,
        "62c7c7eb8b362c176930f34e87f28d05ec5a53f7598c5c74c98419a94b857685",
        "ebd485bc7a2c6d11ae64287a06d7e5214f28e4c43b8071feb5b290106e9d4918",
        "2daf3f0599118209e461fed145f031422ffc20ec9285a2355db1102ac17dff52"),
}
FILES = ("attempts.jsonl","choices.jsonl","traj.json")
PINS = {
    "worker05.py":"0cc43dbdad297c65c06f8532720230295ae807fba1ebb81c9658c14e617c9f3e",
    "routing.py":"835fea099267ca4e9ee51e3c470807acbae8b774898b8296ae3e07b7ef038b17",
    "channel.py":"016f476551afde8a5bdbe53a86ede825df389eb0ce9dec2110dc7148119fe9cc",
}
COMMANDS = {11:"acdf4e73c3c8d9e0ec3613a22ffbba4370ca7c658d8efdd0dba3c55a9d704e89",
            13:"aec9a273f47d4223a6198cb6acf7f87748d3ebfa18e16277d4bca0b02d72aaee"}


def require(ok, msg):
    if not ok:
        raise ValueError("case 27: "+msg)


def sha(b):
    return sha256(b).hexdigest()


def read_history(d, arm):
    session,key,n,*pins=H[arm]
    require([sha((d/f).read_bytes()) for f in FILES]==pins,"source changed")
    attempts,choices=([json.loads(v) for v in (d/f).read_bytes().splitlines()] for f in FILES[:2])
    trace=json.loads((d/FILES[-1]).read_bytes())
    messages=trace["messages"]
    require(messages[-1]["role"]=="exit" and "Connection refused" in json.dumps(messages[-1]),"local refusal")
    require(len(attempts)==len(choices)==n and attempts[-1]["calibration_id"]==key and
            attempts[-1]["outcome"]=="error" and attempts[-1]["http_status"]==500 and
            all(x["outcome"]=="action" for x in attempts[:-1]), "attempts")
    require([v["extra"]["calibration_id"] for v in messages if v["role"]=="assistant"]==
            [x["calibration_id"] for x in attempts[:-1]],"assistant IDs")
    for i,(a,c) in enumerate(zip(attempts,choices,strict=True),1):
        require(a["session"]==c["session"]==session and a["calibration_id"]==c["calibration_id"]
                and a["step"]==c["step"]==i and a["attempt"]==c["attempt"]==1
                and a["policy"]==c["policy"]==arm and a["effort"]==c["effort"]=="high","identity")
    stats=trace["info"]["model_stats"]
    require(stats["api_calls"]==n and abs(stats["instance_cost"]-sum(r["estimate"] for r in attempts[:-1]))<1e-12,
            "initial cost")
    return attempts,choices,messages[:-1],stats["instance_cost"]


def edits(messages):
    turns=[x for x in messages if x["role"]=="assistant"]
    require(len(turns)==14 and sum(len(t["tool_calls"]) for t in turns)==24,"original calls")
    for step,digest in COMMANDS.items():
        turn=turns[step-1]
        call,=turn["tool_calls"]
        text=json.loads(call["function"]["arguments"])["command"]
        require(sha(text.encode())==digest,"unrecognized command")
        out,=[m for m in messages if m.get("tool_call_id")==call["id"]]
        if step==13:
            text,sep,test=text.partition("\nPATH=/usr/local/go/bin:$PATH go test ")
            require(sep and test.startswith("./lib/client/conntest/database ") and "\n" not in test.strip(),"test boundary")
        yield step,text,json.loads(out["content"])


def restore(env, worker, messages):
    """Only replay the two original write batches inside the pinned isolated image."""
    docker=worker.base.docker
    for step,command,out in edits(messages):
        result=env.execute({"command":command})
        require(result["returncode"]==0,"edit failed "+str(step))
        if step==11:
            require(out["returncode"]==0 and result["output"].strip()==out["output"].strip(),"visible output")
        else:
            require(out["returncode"]==-1,"unexpected previous test")
    body=docker("exec","-w","/app",env.container_id,"bash","-ec",
        "export GIT_INDEX_FILE=/tmp/survey27-proof; git read-tree HEAD; git add -A; git diff --cached; rm -f /tmp/survey27-proof")
    require(body.count(b"diff --git ")==3 and all(b"diff --git a/lib/client/conntest/"+p+b" " in body
            for p in (b"database.go",b"database/sqlserver.go",b"database/sqlserver_test.go")),"unexpected paths")
    return sha(body)


class Boundary(BaseException):
    pass


def run(arm, probe):
    import fcntl, tempfile, images, routing
    references=images.refs(INDEX,1)
    import worker05 as w
    from minisweagent.agents.default import DefaultAgent
    from scripts import calibration_agent as ca
    import litellm
    root=w.here
    require(root.name=="survey05n" and (root/"node-id").read_text().strip()=="1"
            and all(sha((root/f).read_bytes())==pin for f,pin in PINS.items()),"host or deployment")
    task=w.base.cases[INDEX]["id"]
    source=root/"runs"/arm/task
    lock=(source/"worker.lock").open("r")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    require(not (source/"generated.json").exists() and not (source/"done.json").exists(),"already generated")
    attempts,choices,prefix,cost=read_history(source,arm)
    start=(source/"worker.lock").stat().st_mtime
    image=(root/"27.owned").read_text()
    require(image in references and images.exists(image),"image")
    session,key,n=H[arm][:3]
    step=choices[-1]
    work=root/"review-27"
    work.mkdir(exist_ok=True)
    proof=work/(arm+".probe.json")
    evidence=dict(arm=arm,session=session,key=key,step=n,cost=cost,start=start,
                  history=sha(json.dumps(prefix,sort_keys=True).encode()),prior_files=list(H[arm][3:]),
                  request_input=step["input_sha256"],image=image)
    if probe:
        def prevent(event,args):
            if event in ("socket.connect","socket.getaddrinfo"):
                raise RuntimeError("offline probe")
        sys.addaudithook(prevent)
        tmp=tempfile.TemporaryDirectory(dir=work)
        target=Path(tmp.name)/task
    else:
        require(proof.exists() and (work/"transport.pid").is_file(),"dry run required")
        target=work/"live"/arm/task
    target.mkdir(parents=True,exist_ok=False)
    for f in FILES[:2]:
        content=(source/f).read_bytes().splitlines(keepends=True)
        (target/f).write_bytes(b"".join(content[:-1]))
    w.arm=arm
    w.router=routing.Survey(arm)
    w.router.held=choices[-2]["effort"] if n>1 else None
    original=w.router.decide
    def resume_decision(messages,previous,request):
        require(messages==prefix and request==key and previous==(attempts[-2] if n>1 else {}),"wrong cursor")
        def prior_score(port,path,data,**kwargs):
            require(arm=="complexity" and port==28709 and path=="/decide" and data["id"]==key,"unexpected classifier")
            return step["judge"]
        with patch.object(routing,"post",side_effect=prior_score):
            computed=original(messages,previous,request)
        computed["latency_us"]=step["latency_us"]
        base={k:step[k] for k in ("calibration_id","session","attempt","step","policy","outcome")}
        require(dict(**base,**computed)==step,"different decision")
        w.router.decide=original
        return computed
    w.router.decide=resume_decision
    def initialize(model,env,**kwargs):
        agent=DefaultAgent(model,env,**kwargs)
        evidence["workspace"]=restore(env,w,prefix) if arm=="task" else None
        require(model.session==session and model.current=={} and agent.config.wall_time_limit_seconds==2940,
                "original configuration")
        model.step=n
        model.current=attempts[-2] if n>1 else {}
        agent.cost=cost
        agent.n_calls=n-1
        agent._start_time=start
        fn=model.query
        def first(messages,**kw):
            require(messages==prefix[:2],"template drift")
            messages[:]=prefix
            model.query=fn
            with patch.object(ca,"uuid4",return_value=UUID(hex=key)):
                return fn(messages,**kw)
        model.query=first
        if not probe:
            require(json.loads(proof.read_bytes())==evidence,"live environment differs from probe")
            require(time.time()-start<1600,"late continuation")
            (target/"before.json").write_text(json.dumps(evidence))
        return agent
    def intercept(**kw):
        require(kw["extra_headers"]["X-Router-Calibration-Id"]==key and
                int(kw["extra_headers"]["X-Agent-Step"])==n and
                kw["messages"]==model_messages(prefix),"wrong request body")
        raise Boundary()
    def model_messages(messages):
        from minisweagent.models.litellm_model import LitellmModel
        return LitellmModel._prepare_messages_for_api(current_model[0],messages)
    current_model=[]
    def factory(model,env,**kwargs):
        current_model.append(model)
        return initialize(model,env,**kwargs)
    begin=time.time()
    try:
        with patch.object(w.base,"DefaultAgent",factory):
            if probe:
                with patch.object(litellm,"completion",side_effect=intercept):
                    try:
                        w.base.run(task,image,target)
                    except Boundary:
                        require(json.loads((target/"choices.jsonl").read_bytes().splitlines()[-1])==step,"probe choice")
                        proof.write_text(json.dumps(evidence))
                        print("READY",arm,n,evidence["workspace"],flush=True)
                    else:
                        raise ValueError("never reached transport")
            else:
                w.base.run(task,image,target)
                row=json.loads((target/"generated.json").read_bytes())
                require(row["session"]==session,"final session")
                (target/"timing.json").write_text(json.dumps(dict(start=start,resumed=begin,end=time.time())))
                print("GENERATED",arm,row["status"],flush=True)
    finally:
        w.router.close()
        if probe:tmp.cleanup()
        lock.close()


if __name__=="__main__":
    require(sys.argv[1] in H and sys.argv[2] in ("probe","resume"),"arguments")
    run(sys.argv[1],sys.argv[2]=="probe")
