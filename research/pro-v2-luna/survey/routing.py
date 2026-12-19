"""Stateless projections and request-scoped adapters. Neither verdicts nor task IDs enter classifiers."""
import csv
from hashlib import sha256
import json
from pathlib import Path
import time
import urllib.request, urllib.error
from http.client import HTTPException
if __package__:
    from . import cw_native as cw, judge, native_adapters as upstream, gh_native as gh_routes
    from .plan import ARMS, LEVELS, JEV
    from dynamic.evidence import batch, _commands
    from dynamic.decision import Decisions
else:
    import cw, judge, native_adapters as upstream, gh_native as gh_routes
    from plan import ARMS, LEVELS, JEV
    from evidence import batch, _commands
    from decision import Decisions
HERE=Path(__file__).resolve().parent
SIGNALS=HERE/"signals.csv" if not __package__ else HERE.parent/"vsr"/"signals.csv"
with SIGNALS.open(encoding="utf-8") as f:
    SIGNAL={r["sha256"]:r for r in csv.DictReader(f)}
assert len(SIGNAL)==63
def sha(s):
    return sha256(s.encode("utf8","surrogatepass")).hexdigest()

def post(port, path, payload, headers=None, wait=240):
    body=json.dumps(payload,separators=(",",":")).encode()
    request=urllib.request.Request(f"http://127.0.0.1:{port}"+path,body,
        {"Content-Type":"application/json",**(headers or {})})
    end=time.monotonic()+wait
    while True:
        try:
            with urllib.request.urlopen(request,timeout=max(2,end-time.monotonic())) as r:
                return json.load(r)
        except urllib.error.HTTPError:
            raise
        except (OSError,HTTPException):
            if time.monotonic()>=end: raise
            time.sleep(1.5)

def vela(arm,opening,follow=False,tokens=0):
    digest=sha(opening)
    if digest not in SIGNAL:
        raise ValueError("Missing exact Vela input "+digest)
    sig=SIGNAL[digest]
    record=upstream.balance(sig,follow,tokens)
    score,ban,lane=record["score"],record["band"],record["lane"]
    if abs(score-float(sig["score"]))>1e-6: raise ValueError("Vela score drift")
    if arm=="mom":
        result=dict(reason="weighted_"+ban,effort={"off":"low","max":"high"}.get(ban,ban))
    elif arm=="task":
        choices={"agentic":"high","long_context":"high","facts":"low","recovery":"high","code":"medium",
                 "hard":"high","standard":"medium","frontier":"high","fast":"low"}
        result=dict(reason="lane_"+lane,effort=choices[lane])
    elif arm=="table":
        result=gh_routes.table(opening,sig)
    else: raise ValueError(arm)
    return dict(**result,vela_input=digest,vela_score=score,vela_lane=lane)

def clip(text,n):
    text=" ".join(text.split())
    if len(text)<=n: return text
    return text[:n//2]+" ... "+text[-(n-n//2-5):]

def summary(messages,info):
    opening=messages[1]["content"]
    issue=opening.partition("<pr_description>")[2].partition("</pr_description>")[0] or opening
    rows=["Coding task: "+clip(issue,780 if info["kind"]=="opening" else 465)]
    steps=sum(m.get("role")=="assistant" for m in messages)
    rows.append(f"Completed assistant turns: {steps}. Next step follows the visible state.")
    if info["calls"]:
        commands=_commands(messages[-1-len(info["calls"])])
        rows.append("Latest tool batch: "+",".join(c["issue"] for c in info["calls"])[:90])
        for m,c in list(zip(messages[-len(info["calls"]):],info["calls"]))[-2:]:
            cmd=commands.get(m.get("tool_call_id"),"")
            rows.append(f"Command: {clip(cmd,100)}. Exit: {c['returncode']}. Output: {clip(c['output'],178)}")
    return "\n".join(rows)[:1500]

def consult(arm,key,text,questions):
    obj=dict(id=key,arm=arm,text=text,questions=questions)
    response=post(28709,"/decide",obj,wait=480)
    if (response["id"]!=key or response["state_hash"]!=judge.fingerprint(text)
            or response["arm"]!=arm or response["question_hash"]!=judge.fingerprint(questions)):
        raise ValueError("Open-Jev request mismatch")
    for k,q in questions.items():
        vals=response["scores"][k]
        if (set(q["criteria"])!=set(vals) or abs(sum(vals.values())-1)>1e-4
                or not all(0<=v<=1 for v in vals.values())):
            raise ValueError("Invalid scores")
    return response

def cw_decision(resp,saving):
    answers=resp["answers"]
    return cw.select(resp["scores"],saving,confidence={k:v["confidence"] for k,v in answers.items()},
            choices={k:v["choice"] for k,v in answers.items()},abstained=[k for k,v in answers.items() if v.get("abstained")])

def catalog(text,key):
    cid=sha("catalog-id/"+key)[:32]
    session=sha("catalog-session/"+key)[:32]
    data=dict(model="none",messages=cw.catalog(text),max_completion_tokens=512,stream=False)
    headers={"X-Session-Id":session,"X-Agent-Step":"1","X-Agent-Attempt":"1","X-Router-Calibration-Id":cid}
    out=post(28708,"/v1/chat/completions",data,headers,wait=232)
    item=out["choices"][0]
    raw=item["message"].get("content") or ""
    try: answer=cw.parse(raw)
    except ValueError: answer=dict(effort="medium",reason="invalid_catalog")
    rec=dict(id=cid,session=session,usage=out["usage"],finish=item["finish_reason"],output_hash=sha(raw),
             input_hash=judge.fingerprint(data),state_hash=judge.fingerprint(text))
    return dict(**answer,catalog_receipt=rec)

def aliases():
    import litellm
    entries=[dict(model_name="luna-"+level,litellm_params=dict(
        model="openai/gpt-6-luna",reasoning_effort=level,api_key="offline")) for level in LEVELS]
    reg=litellm.Router(model_list=entries,num_retries=0)
    mapping={x["model_name"]:x["litellm_params"]["reasoning_effort"] for x in reg.model_list
             if x["litellm_params"]["model"]=="openai/gpt-6-luna"}
    if mapping!={"luna-"+lv:lv for lv in LEVELS}: raise ValueError("alias configuration")
    return mapping

class Survey:
    def __init__(self,arm,lease=None):
        assert arm in ARMS
        self.arm,self.lease=arm,lease
        self.core=Decisions("session",HERE) if arm=="alias" else None
        self.mapping=aliases() if self.core else {}
        self.held=None
        self.lite=upstream.Complexity() if arm=="complexity" else None

    def close(self):
        if self.core: self.core.close()

    def decide(self,messages,previous,key):
        t=time.perf_counter_ns()
        arm=self.arm
        info=batch(messages)
        kind=info["kind"]
        assert (self.held is None)==(kind=="opening")
        opening=messages[1]["content"]
        digest=sha(opening)
        prior=previous.get("usage") or {}
        base=dict(prompt=prior.get("prompt_tokens",0),output=prior.get("completion_tokens",0),
                  cached=(prior.get("prompt_tokens_details") or {}).get("cached_tokens",0))
        state=summary(messages,info)
        payload=dict(summary=state,opening=digest,kind=kind,calls=info["calls"],**base)
        fingerprint=judge.fingerprint(payload)
        for c in info["calls"]: c["output_hash"]=sha(c.pop("output"))
        if self.core:
            answer=self.core.decide(messages,previous)
            name="luna-"+answer["effort"]
            result=dict(effort=self.mapping[name],reason=answer["reason"],alias=name,
                        session_trace=answer.get("utility"),source_hash=answer["input_sha256"])
        elif kind=="retry":
            result=dict(effort=self.held,reason="format_retry")
        elif self.held and arm in ("mom","table","adaptive"):
            result=dict(effort=self.held,reason="task_hold")
        elif arm in ("mom","task","table"):
            result=vela(arm,opening,kind!="opening",base["prompt"])
        elif arm=="adaptive":
            d=self.lease["decision"]
            result=dict(effort=d["effort"],reason=d["reason"],lease=self.lease)
        elif arm=="stage":
            result=upstream.libsy(messages,"stage")
        elif arm=="classifier":
            # Switchyard supplies the direct-mode question; only the local
            # encoder input is compacted, using the same bounds as other arms.
            def direct(req):
                if not req["input"]: raise ValueError("empty Switchyard input")
                response=consult(arm,key,state,req["questions"])
                return response
            result=upstream.libsy(messages,"classifier",direct)
        elif arm in ("dual","saving"):
            response=consult(arm,key,cw.state(state),cw.questions())
            result=dict(**cw_decision(response,arm=="saving"),judge=response)
        elif arm=="complexity":
            result=self.lite.decide(state,lambda text,qs:consult(arm,key,text,qs))
        elif arm=="catalog":
            result=catalog(state,key)
        else: raise ValueError(arm)
        assert result["effort"] in LEVELS
        if kind=="retry": assert result["effort"]==self.held
        self.held=result["effort"]
        return dict(**result,evidence={**info,**base},input_sha256=fingerprint,opening_sha256=digest,
                    state_sha256=judge.fingerprint(state),latency_us=round((time.perf_counter_ns()-t)/1000))
