"""Survey entry point: only select a logical profile before the existing model call."""
import fcntl
from hashlib import sha256
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import time
from plan import ARMS, LEVELS, WORKER_SHA,TEMPLATE_SHA,CASES_SHA,PINS_SHA,ROUTER_SHA,PRIOR_SHA
from routing import Survey

here=Path(__file__).resolve().parent
home=here.parent
os.chdir(home)
sys.path.insert(0,str(home))
for path,digest in ((home/"worker_compare.py",WORKER_SHA),(home/"mini.yaml",TEMPLATE_SHA),
                    (home/"cases.json",CASES_SHA),(home/"pins.json",PINS_SHA),
                    (here/"router",ROUTER_SHA),(here/"prior.json",PRIOR_SHA)):
    if sha256(path.read_bytes()).hexdigest()!=digest: raise RuntimeError(f"unfrozen {path.name}")
assert importlib.metadata.version("mini-swe-agent")=="2.4.6"
os.environ.update(LUNA_ARM="low",LUNA_PORT="28708",LITELLM_LOCAL_MODEL_COST_MAP="True")
import worker_compare as base

def save(path,payload):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload,allow_nan=False))
    tmp.replace(path)

class SurveyModel(base.RoutedModel):
    def query(self,messages,**kwargs):
        self.original=messages
        self.prior=self.current
        self.dispatched=False
        return super().query(messages,**kwargs)

    def _query(self,messages,**kwargs):
        if self.dispatched: raise RuntimeError("implicit duplicate request")
        self.dispatched=True
        choice=router.decide(self.original,self.prior,self.current["calibration_id"])
        level=choice["effort"]
        self.profile=base.worker_profile(base.plan,level)
        self.config.model_name=level
        self.current.update(policy=arm,effort=level)
        with (self.directory/"choices.jsonl").open("a",encoding="utf-8") as f:
            print(json.dumps({**self.current,**choice},allow_nan=False),file=f)
        return super()._query(messages,**kwargs)

def build(task,directory,config):
    session=sha256(f"{here.name}/{arm}/{task}".encode()).hexdigest()[:32]
    kw=config["model"]["model_kwargs"]
    assert "reasoning_effort" not in kw and "reasoning" not in kw and kw["num_retries"]==0
    assert kw["api_base"]=="http://127.0.0.1:28708/v1" and kw["max_completion_tokens"]==16384
    assert config["agent"]["wall_time_limit_seconds"]==2940
    return SurveyModel(profile=base.profile,output_dir=directory,protocol="native",session=session,
                       model_name="low",**config["model"])

base.model=build

def smoke():
    global arm,router
    from tempfile import TemporaryDirectory
    import litellm
    import routing
    def fake(*args,**kw):
        assert "reasoning_effort" not in kw
        levels.append(kw["model"])
        return litellm.ModelResponse(model="gpt-6-luna",choices=[dict(index=0,finish_reason="tool_calls",
            message=dict(role="assistant",content="",tool_calls=[dict(id=str(len(levels)),type="function",
            function=dict(name="bash",arguments='{"command":"pytest"}'))]))],
            usage=dict(prompt_tokens=100,completion_tokens=10,total_tokens=110,
                prompt_tokens_details={"cached_tokens":0,"cache_write_tokens":0},completion_tokens_details={"reasoning_tokens":1}))
    def offline(port,path,payload,*args,**kw):
        if path=="/decide":
            q=payload["questions"]
            scores={k:{l:float(j==0) for j,l in enumerate(v["criteria"])} for k,v in q.items()}
            answers={k:dict(type="choice",probabilities=v,choice=next(iter(v)),confidence=1.) for k,v in scores.items()}
            return dict(id=payload["id"],arm=payload["arm"],state_hash=routing.judge.fingerprint(payload["text"]),
                        scores=scores,answers=answers,question_hash=routing.judge.fingerprint(q))
        assert path=="/v1/chat/completions" and payload["model"]=="none"
        return dict(choices=[dict(finish_reason="stop",message=dict(content='{"provider":"openai","model":"gpt-6-luna","thinking":"high"}'))],
                    usage={})
    litellm.completion=fake
    routing.post=offline
    opening="Please fix the issue described above."
    routing.SIGNAL[routing.sha(opening)]=dict(next(iter(routing.SIGNAL.values())))
    for arm in ARMS:
        router=Survey(arm,dict(decision=dict(effort="medium",reason="no_challenger")))
        levels=[]
        with TemporaryDirectory() as td:
            m=build("offline",Path(td),base.setup())
            messages=[dict(role="system",content="test"),dict(role="user",content=opening)]
            for j in range(4):
                response=m.query(messages)
                ok=j==2
                messages.extend([response,dict(role="tool",tool_call_id=str(j+1),
                    content=json.dumps(dict(returncode=0 if ok else 1,output="1 passed in 0.1s" if ok else "1 failed in 0.1s")),
                    extra={"returncode":0 if ok else 1})])
            assert len(levels)==4 and set(levels)<=set(LEVELS)
            if arm=="alias": assert levels==["low","medium","high","medium"],levels
            if arm=="catalog": assert levels==["medium"]*4,levels
            if arm=="complexity": assert levels==["low"]*4,levels
            router.close()
            print("SMOKE OK",arm,levels,flush=True)

def process():
    global router,arm
    mode=sys.argv[1]
    if mode=="smoke":
        smoke()
        return
    assert mode in ("generate","verify")
    arm=sys.argv[2]
    i=int(sys.argv[3])
    image=sys.argv[4]
    task=base.cases[i]["id"]
    assert arm in ARMS and image.endswith("@"+json.loads(Path("pins.json").read_bytes())[task])
    d=here/"runs"/arm/task
    d.mkdir(exist_ok=True,parents=True)
    with (d/"worker.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (d/"done.json").exists(): return
        if mode=="generate":
            if (d/"generated.json").exists(): return
            if (d/"choices.jsonl").exists() or (d/"attempts.jsonl").exists():
                raise RuntimeError("manual review required for partial generation")
            lease=json.loads((here/f"{i}.lease").read_bytes()) if arm=="adaptive" else None
            router=Survey(arm,lease)
            try:
                base.run(task,image,d)
            finally:
                router.close()
        else:
            if (d/"verification.log").exists(): raise RuntimeError("review verifier interruption first")
            row=base.measure(task,d)
            assert row["image"]==image and sha256((d/"model.patch").read_bytes()).hexdigest()==row["sha256"]
            start=time.monotonic()
            result=base.verify(task,image,d)
            row.update(index=i,arm=arm,resolved=result,verify_s=round(time.monotonic()-start,2))
            save(d/"done.json",row)

if __name__=="__main__": process()
