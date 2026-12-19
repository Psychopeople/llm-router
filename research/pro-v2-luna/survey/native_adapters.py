"""Minimal I/O at official routing boundaries. No fallback to the Python replicas."""
import asyncio
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess as sp

HERE=Path(__file__).resolve().parent
BIN=HERE.parent/"local"/"survey05" if __package__ else HERE
@lru_cache(maxsize=256)
def project(encoded):
    name="mom-native.exe" if os.name=="nt" else "mom-native"
    p=sp.run([str(BIN/name)],input=encoded,capture_output=True,timeout=30,check=True)
    return json.loads(p.stdout)

def balance(sig,active=False,tokens=0):
    keys=("needs.tools","needs.verification","needs.deliberation","difficulty","correction","tool_use","precise_facts")
    values={"systemone:"+k.replace(".",":"):float(sig[k]) for k in keys}
    req=dict(Task=sig["task"],Values=values,Brief=bool(int(sig["brief"])),Active=active,
             Tokens=200000 if tokens>=200000 else 0)
    return project(json.dumps(req,sort_keys=True).encode())

def visible(messages):
    result=[]
    for m in messages:
        row={k:m[k] for k in ("role","content","tool_calls","tool_call_id","is_error") if k in m}
        ext=m.get("extra",{})
        row["extra"]={k:ext[k] for k in ("interrupt_type","returncode") if k in ext}
        result.append(row)
    return result

def libsy(messages,mode,answer=None):
    if mode not in ("stage","classifier"):raise ValueError(mode)
    p=sp.Popen([str(BIN/"stage05"),mode],stdin=sp.PIPE,stdout=sp.PIPE)
    def exchange(data):
        p.stdin.write(json.dumps(data,separators=(",",":")).encode()+b"\n")
        p.stdin.flush()
        line=p.stdout.readline()
        if not line: raise RuntimeError("empty Switchyard reply")
        item=json.loads(line)
        if "error" in item: raise ValueError(str(item["error"])[:250])
        return item
    try:
        item=exchange(visible(messages))
        if mode=="classifier":
            resp=answer(item)
            target=resp["answers"]["route"]["choice"]
            item=exchange(dict(target=target))
            if item["effort"]!=target: raise ValueError("Switchyard target mismatch")
            item.update(judge=resp,target=target)
        return item
    finally:
        p.stdin.close()
        try: p.wait(timeout=5)
        except sp.TimeoutExpired:
            p.kill()
            p.wait()
        p.stdout.close()

class LiteJudge:
    """The upstream async Jev backend interface. Only its HTTP transport changes."""
    async def evaluate(self,request,timeout_s,request_kwargs=None):
        from litellm.router_strategy.complexity_router.jev_classifier import JevSystemOneResponse
        obj=request.model_dump(mode="json")
        self.response=self.decide(obj["state"],obj["questions"])
        return JevSystemOneResponse(answers=self.response["answers"],model="open-jev-2b")

class Complexity:
    def __init__(self):
        import litellm
        from litellm.router_api import RoutingContext
        from litellm.router_strategy.complexity_router.complexity_router import ComplexityRouter
        self.client=LiteJudge()
        tiers=dict(SIMPLE="luna-low",MEDIUM="luna-medium",COMPLEX="luna-high",REASONING="luna-high")
        cfg={"classifier_type":"jev","jev_classifier_config":{"timeout_ms":180000},"tiers":tiers}
        self.router=ComplexityRouter("complexity",RoutingContext(litellm.Router(model_list=[],num_retries=0)),
                                     cfg,jev_client=self.client,derive_savings_baseline=False)

    def decide(self,state,answer):
        self.client.response=None
        self.client.decide=answer
        out=asyncio.run(self.router.aclassify(state,request_kwargs={}))
        if out.cause!="jev_classifier" or not self.client.response:
            raise RuntimeError("unexpected LiteLLM classifier path "+str(out.cause))
        alias=self.router.get_model_for_tier(out.tier)
        return dict(effort=alias.removeprefix("luna-"),reason=out.cause,tier=out.tier.value,
                    judge=self.client.response,lite_alias=alias)
