"""Run the original CodeWhale and LiteLLM user-input paths offline.

Formal episodes are never edited. The first user message goes through the
original CodeWhale Rust request builder. LiteLLM sees the prepared conversation
in its native pre-routing hook. Each opening is scored once, independently of
its formal summary, using only the pinned local Open-Jev checkpoint.
"""
import asyncio
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from .submissions import submitted
import sys
from unittest.mock import patch


def require(ok, why):
    if not ok:
        raise ValueError("native input replay: "+why)


def digest(value):
    return sha256(json.dumps(value,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def deny(*args, **kwargs):
    raise RuntimeError("no network in offline input replay")


def worker(payload,phase):
    # Invoked on the execution host. It never starts a task container.
    def guard(event,args):
        if event in ("socket.connect","socket.getaddrinfo"):
            deny()
    sys.addaudithook(guard)
    os.environ.update(LITELLM_LOCAL_MODEL_COST_MAP="True", HF_HUB_OFFLINE="1")
    for k in ("OPENAI_API_KEY","OPENAI_BASE_URL","OPENAI_API_BASE","LITELLM_PROXY_API_KEY"):
        os.environ.pop(k,None)
    import plan,routing as rt,yaml,litellm,importlib.metadata
    from minisweagent.models.litellm_model import LitellmModel
    rt.post=deny
    require(importlib.metadata.version("mini-swe-agent")=="2.4.6" and
            importlib.metadata.version("litellm")=="1.113.2","package versions")
    for name,pin in payload["litellm"].items():
        require(sha256((Path(litellm.__file__).parent/name).read_bytes()).hexdigest()==pin,name)
    template=Path("../mini.yaml").read_bytes()
    require(sha256(template).hexdigest()==plan.TEMPLATE_SHA,"template")
    config=yaml.safe_load(template)["model"]
    config.pop("model_class")
    config["model_kwargs"].pop("reasoning_effort",None)
    config["model_kwargs"].update(max_completion_tokens=16384,num_retries=0,timeout=15)
    agent=LitellmModel(model_name="openai/gpt-6-luna",**config)
    lite=rt.upstream.Complexity()
    require(lite.router.config.classification_mode=="every_request" and
            not lite.router.config.session_affinity,"unexpected outer policy")
    requests=[]
    results={}
    controls=set()
    returning=phase=="turn-return"
    def select(arm,task,entry,state,questions,summary,meta):
        key=entry["calibration_id"]
        old=entry["judge"]
        require(digest(questions)==old["question_hash"] and digest(summary)==old["state_hash"] and
                old["id"]==key and old["arm"]==arm and entry["step"]==entry["attempt"]==1,
                "formal classifier binding")
        row=dict(arm=arm,index=task,request_id=key,summary_hash=old["state_hash"],question_hash=digest(questions),
                 opening=entry["opening_sha256"],native_hash=digest(state),native_bytes=len(json.dumps(state).encode()),
                 **meta)
        if not returning:
            requests.append(dict(row=row,state=state,questions=questions,control=None if arm in controls else summary))
            controls.add(arm)
            return None
        # A live probe can finish after another episode. Never extend its cohort.
        if key not in payload["responses"]:
            return None
        record=payload["responses"][key]
        require(record["row"]==row,"worker input drift")
        return old if payload.get("probe") else record["native"]

    def load(path):
        d=path.parent
        row=submitted(path)
        raw=(d/"traj.json").read_bytes()
        events=[json.loads(v) for v in (d/"choices.jsonl").read_bytes().splitlines()]
        messages=json.loads(raw)["messages"]
        require(row["ids"]==[e["calibration_id"] for e in events] and
                [m["role"] for m in messages[:2]]==["system","user"] and
                rt.sha(messages[1]["content"])==events[0]["opening_sha256"],"trajectory head")
        return row["index"],events,messages,sha256(raw).hexdigest()

    for path in sorted(Path("runs/dual").glob("*/generated.json")):
        other=Path("runs/saving")/path.parent.name/"generated.json"
        if not other.exists():continue
        idx,one,messages,trace=load(path)
        task,two,second,trace2=load(other)
        require(idx==task and messages[1]["content"]==second[1]["content"] and
                all(one[0]["judge"][k]==two[0]["judge"][k]
                    for k in ("state_hash","question_hash","answers","logits","scores")),"paired CodeWhale inputs")
        content=messages[1]["content"]
        # Pass the user turn as one string even if it contains line breaks.
        state=rt.cw._call("request",latest_request=content,recent_context="")["state"]
        summary=rt.cw.state(rt.summary(messages[:2],rt.batch(messages[:2])))
        require(state["latest_request"]==content[:4000]+("..." if len(content)>4000 else "") and
                state["recent_context"]=="No prior context.","unexpected Rust input cutoff")
        meta=dict(trace=trace,saving_trace=trace2,saving_id=two[0]["calibration_id"],
                  user_chars=len(content),latest_chars=len(state["latest_request"]),cutoff=int(len(content)>4000))
        rec=select("dual",idx,one[0],state,rt.cw.questions(),summary,meta)
        if rec is not None:
            results[one[0]["calibration_id"]]={a:rt.cw_decision(rec,a=="saving") for a in ("dual","saving")}

    async def hook(prefix, observations, answer):
        prepared=agent._prepare_messages_for_api(deepcopy(prefix))
        with patch.object(litellm,"completion",side_effect=lambda **kw:kw):
            fields=agent._query(deepcopy(prepared))
        fields.pop("model")
        require(fields.pop("messages")==prepared and "reasoning_effort" not in fields and
                "reasoning" not in fields,"template override")
        def capture(state,questions):
            observations.append((state,questions))
            return answer
        lite.client.decide=capture
        out=await lite.router.async_pre_routing_hook("complexity",fields,messages=prepared,call_type="acompletion")
        require(out and out.model in ("luna-low","luna-medium","luna-high") and len(observations)<=1,"hook output")
        if observations:
            require(out.routing_decision["cause"]=="jev_classifier","unexpected outer decision")
        return out.model.removeprefix("luna-")

    async def run_lite():
        for path in sorted(Path("runs/complexity").glob("*/generated.json")):
            idx,choices,messages,trace=load(path)
            positions=[i for i,m in enumerate(messages) if m.get("extra",{}).get("calibration_id")]
            states=[]
            matched=[]
            first=None
            diverted=skipped=retry=0
            for pos,c in zip(positions,choices,strict=True):
                require(messages[pos]["extra"]["calibration_id"]==c["calibration_id"],"prefix")
                if c["reason"]=="format_retry":
                    retry+=1
                    continue
                seen=[]
                # Replay the recorded answer solely to inspect the native request,
                # never attribute its label to the new, differently shaped state.
                target=await hook(messages[:pos],seen,c["judge"])
                diverted+=int(target!=c["effort"])
                if not seen:
                    require(pos!=2,"no opening request")
                    skipped+=1
                    continue
                state,questions=seen[0]
                require(digest(questions)==c["judge"]["question_hash"],"different tier question")
                if first is None:
                    require(pos==2,"opening position")
                    first=seen[0]
                states.append(digest(state))
                if states[-1]==states[0]:
                    matched.append((pos,c["calibration_id"]))
            require(first is not None and len(states)+retry+skipped==len(choices),"missing LiteLLM request")
            clipped=rt.summary(messages[:2],rt.batch(messages[:2]))
            def old(text,q):
                require(digest(q)==choices[0]["judge"]["question_hash"],"summary question")
                prior.append(text)
                return choices[0]["judge"]
            prior=[]
            check=await asyncio.to_thread(lite.decide,clipped,old)
            require(check["effort"]==choices[0]["effort"] and len(prior)==1,
                    "summary replay")
            meta=dict(trace=trace,calls=len(states),same_as_opening=states.count(states[0]),
                      distinct=len(set(states)),state_chain=digest(states),prefix_states=states,retry=retry,
                      skipped=skipped,outer_changes=diverted)
            rec=select("complexity",idx,choices[0],*first,prior[0],meta)
            if rec is not None:
                replayed={}
                for pos,key in matched:
                    seen=[]
                    replayed[key]=await hook(messages[:pos],seen,rec)
                    require(seen==[first],"changed scoring input")
                target=replayed[choices[0]["calibration_id"]]
                results[choices[0]["calibration_id"]]=dict(complexity=dict(effort=target,
                    lite_alias="luna-"+target,reason="jev_classifier",tier=rec["answers"]["tier"]["choice"],
                    identical_input=replayed))

    # The inner upstream API owns a separate event loop. Keep that call out
    # of the async hook's loop by running each summary probe in a worker thread.
    asyncio.run(run_lite())
    return results if returning else requests


def collect(nodes,score=False,probe=False):
    from . import audit, lite_boundary, direct_contrast as dc
    from .submissions import remote_source
    args=dict(module=remote_source(__file__),litellm=lite_boundary.PINS)
    if score:
        require(not probe,"cannot save a probe")
        ledger=dc.closed_ledger()
    work=[]
    ids={}
    for n in nodes:
        block=dc.request(n,"turn-extract",args)
        ids[n]=[v["row"]["request_id"] for v in block]
        work.extend(block)
        print(n,len(block),"openings",sum(v["row"].get("calls",0) for v in block),"native hooks",flush=True)
    if score:
        dc.check_work(work,ids,ledger,turns=True)
    rows=dc.request(3,"turn-infer" if score else "turn-measure",
                    dict(pins=audit.PINS["jev"],judge_sha=audit.PINS["files"]["judge.py"],items=work,
                         assets=json.loads((audit.HERE/"jev_assets.json").read_bytes()) if score else None))
    require(len(rows)==len(work)==len({k for keys in ids.values() for k in keys}),"opening coverage")
    if score or probe:
        for n,keys in ids.items():
            parts={k:rows[k] for k in keys}
            selected=dc.request(n,"turn-return",dict(**args,responses=parts,probe=probe))
            require(set(selected)=={k for k,v in parts.items() if probe or v["native"] is not None},"online source coverage")
            for k,targets in selected.items():
                rows[k]["selected"]=targets
    for arm in ("dual","complexity"):
        subset=[v for v in rows.values() if v["row"]["arm"]==arm]
        print(arm,len(subset),"openings",sum(max(v["sizes"])<=dc.LIMIT for v in subset),"within limit",
              sum(v["row"].get("same_as_opening",0) for v in subset),"same as first",flush=True)
    if score:
        validate(rows,*ledger,True)
        out=audit.CACHE/"native-turns.json"
        tmp=out.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows,allow_nan=False))
        tmp.replace(out)
    return rows


def validate(measured, events, queues, traces, final):
    """Bind the native choice to its recorded opening and official source replay."""
    from . import audit, routing
    from .direct_contrast import LIMIT, LEVELS
    by_group={}
    for e in events:
        if e["arm"] in ("dual","saving","complexity"):
            by_group.setdefault((e["arm"],e["index"]),[]).append(e)
    expected={v[0]["key"] for (arm,i),v in by_group.items() if arm!="saving"}
    require(not final or (set(measured)==expected and len(expected)==100),"missing original inputs")
    output=[]
    controls=Counter()
    for key, proof in measured.items():
        meta=proof["row"]
        arm=meta["arm"]
        idx=meta["index"]
        owner=next(n for n,q in queues.items() if idx in q)
        group=by_group[arm,idx]
        require(arm in ("dual","complexity") and key==meta["request_id"]==group[0]["key"],"key or owner")
        if proof["control"]:
            controls[owner,arm]+=1
        sizes=proof["sizes"]
        require(len(sizes)==(4 if arm=="complexity" else 5) and
                all(type(n) is int and n>0 for n in sizes),"option lengths")
        eligible=max(sizes)<=LIMIT
        native=proof["native"]
        arms=("dual","saving") if arm=="dual" else ("complexity",)
        require(eligible==(native is not None)==("selected" in proof) and
                (not eligible or set(proof["selected"])==set(arms)),"unjustified skipped or substituted input")
        if eligible:
            require(native["question_hash"]==meta["question_hash"] and
                    native["state_hash"]==meta["native_hash"] and native["logical"]==sum(sizes),
                    "payload or token mismatch")
        if arm=="complexity":
            routed=meta["calls"]
            states=meta["prefix_states"]
            require(len(states)==routed and states and states[0]==meta["native_hash"] and
                    all(audit.SHA.fullmatch(h) for h in states) and
                    meta["state_chain"]==digest(states) and meta["distinct"]==len(set(states)) and
                    meta["same_as_opening"]==states.count(states[0]),"outer classifier input chain")
            require(meta["retry"]==sum(e["choice"]["reason"]=="format_retry" for e in group)
                    and routed+meta["retry"]+meta["skipped"]==len(group)
                    and 1<=meta["same_as_opening"]<=routed and 1<=meta["distinct"]<=routed
                    and 0<=meta["outer_changes"]<=routed+meta["skipped"],"hook accounting")
        else:
            require(meta["user_chars"]>0 and meta["cutoff"]==int(meta["user_chars"]>4000)
                    and meta["latest_chars"]==(4003 if meta["cutoff"] else meta["user_chars"]),
                    "original CodeWhale input size")
        for label in arms:
            episode=by_group[label,idx]
            start=episode[0]
            c=start["choice"]
            req=start["key"]
            source=c["judge"]
            trace=meta["saving_trace" if label=="saving" else "trace"]
            require(req==(meta["saving_id"] if label=="saving" else key) and
                    c["evidence"]["kind"]=="opening" and c["opening_sha256"]==meta["opening"] and
                    source["question_hash"]==meta["question_hash"] and source["state_hash"]==meta["summary_hash"]
                    and (not final or traces.get(c["session"])==trace),"wrong opening or source")
            target=tier=diff=delta=accepted=active_gate=None
            paired=changed=0
            matched_actions=None
            if eligible:
                selected=proof["selected"][label]
                target=selected["effort"]
                tier=selected["tier"]
                require(target in LEVELS,"effort")
                judged=dict(native,id=req,arm=label,queue_ms=0)
                audit.judge_check(label,dict(selected,judge=judged,calibration_id=req),{req:judged},"native "+req)
                if label=="complexity":
                    matched=selected["identical_input"]
                    actual={e["key"]:e["effort"] for e in episode if e["choice"].get("judge")}
                    if not meta["skipped"]:
                        require(set(matched)=={k for k,h in zip(actual,states,strict=True) if h==states[0]},
                                "hook request order")
                    require(set(matched)<=set(actual) and len(matched)==meta["same_as_opening"]
                            and matched.get(req)==target and set(matched.values())<=set(LEVELS)
                            and tier==native["answers"]["tier"]["choice"] and
                            {"SIMPLE":"low","MEDIUM":"medium","COMPLEX":"high","REASONING":"high"}[tier]==target,
                            "different request or tier")
                    paired=len(matched)
                    changed=sum(matched[k]!=actual[k] for k in matched)
                    matched_actions=len(set(matched.values()))
                else:
                    require(routing.cw_decision(native,label=="saving")==selected,"Rust selection")
                    accepted=int(selected["tier_accepted"])
                    active_gate=int(selected["gated"])
                diff=int(target!=start["effort"])
                delta=LEVELS.index(target)-LEVELS.index(start["effort"])
            output.append(dict(arm=label,index=idx,request_id=req,source_id=key,opening=meta["opening"],
                trace=trace,summary_hash=meta["summary_hash"],native_hash=meta["native_hash"],
                question_hash=meta["question_hash"],native_bytes=meta["native_bytes"],max_tokens=max(sizes),
                eligible=int(eligible),control=int(proof["control"] and label!="saving"),summary=start["effort"],
                native=target,different=diff,delta=delta,native_tier=tier,accepted=accepted,gate=active_gate,
                native_scores=json.dumps(native["scores"],separators=(",",":")) if eligible else None,
                compute_ms=native["compute_ms"] if eligible and label!="saving" else None,
                **{k:meta.get(k) for k in ("user_chars","latest_chars","cutoff","calls","same_as_opening","distinct",
                                          "outer_changes","retry","skipped","state_chain")},
                matched=paired,matched_changes=changed,matched_levels=matched_actions))
    if final:
        require(controls==Counter((n,arm) for n in audit.WORKERS for arm in ("dual","complexity")) and
                len(output)==150,"missing or duplicate controls")
    return sorted(output,key=lambda x:(x["arm"],x["index"]))


def summarize(rows):
    result={}
    for label in ("complexity","dual","saving"):
        subset=[r for r in rows if r["arm"]==label]
        valid=[r for r in subset if r["eligible"]]
        result[label]=dict(n=len(subset),scored=len(valid),changed=sum(r["different"] for r in valid),
                higher=sum(r["delta"]>0 for r in valid),levels=dict(Counter(r["native"] for r in valid)),
                matched_multi=sum((r["matched_levels"] or 0)>1 for r in valid),
                **{k:sum(r[k] or 0 for r in subset) for k in ("calls","same_as_opening","outer_changes",
                             "retry","skipped","matched","matched_changes","accepted","gate","control","cutoff")})
    return result


if __name__=="__main__":
    import argparse
    from .plan import WORKERS
    parser=argparse.ArgumentParser()
    parser.add_argument("--score",action="store_true")
    parser.add_argument("--probe",action="store_true",help="Test both calls with fixed stored answers only")
    parser.add_argument("nodes",type=int,nargs="*")
    args=parser.parse_args()
    if set(args.nodes)-set(WORKERS) or len(set(args.nodes))!=len(args.nodes) or args.nodes and args.score:
        parser.error("--score runs on all workers, measurement expects distinct worker IDs")
    collect(args.nodes or WORKERS,args.score,args.probe)
