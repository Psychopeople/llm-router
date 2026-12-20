"""Audit paid calls, route boundaries and external scores before aggregating outcomes."""
from collections import Counter
from hashlib import sha256
import gzip
import json
import math
from pathlib import Path
import re
import sys

from audit_tests import check, required_counts, unique
from dynamic.audit import bill, unique_id
from . import allocation, continuation, gh_runtime, recovery, vela_extra, verifier_deadline
from .plan import ARMS, WORKERS, LEVELS, JEV, RUN
from .replay import digest
from .submissions import before_grading

HERE=Path(__file__).resolve().parent
PRO=HERE.parent
CACHE=PRO/"local"/RUN
PINS=json.loads((HERE/"versions.json").read_bytes())
VELA=PRO/"vsr"/"signals.csv"
SHA=re.compile("[0-9a-f]{64}")
MODEL="gpt-6-luna"

def sid(key):
    return sha256(key.encode()).hexdigest()[:32]

def load():
    return [json.loads(gzip.decompress((CACHE/f"{i}.json.gz").read_bytes()),object_pairs_hook=unique)
            for i in range(5)]

def verify_preflight(data,final):
    """An input-cache miss ended before the first request, with no new agent action."""
    x=vela_extra
    check(not any("preflight39" in d for d in data[1:]),"39 号输入记录不在控制节点")
    if "preflight39" not in data[0]:
        check(not final or 39 not in data[0]["queue"],"缺失 39 号迁移前置记录")
        return
    doc=data[0]["preflight39"]
    attempt=dict(calibration_id=x.ID,session=x.SESSION,step=1,attempt=1,outcome="error",error_class="ValueError",
                 http_status=None,elapsed_s=0.0009)
    check(39 in data[0]["queue"] and data[0]["hashes"].get("vela_extra.py")==
          "7ca567379935c43c3a98cb682b8c351b4165359f67c86553bea0f108e82788a2" and
          doc==dict(files=x.FILES,log=x.LOG,attempt=attempt,opening=x.AFTER,feature=x.ROW),
          "39 号输入补充凭据不符")
    x.feature()
    check(x.ID not in data[3]["scores"] and all(v[k]!=x.ID for name,k in
          (("wire","id"),("routing","calibration_id"),("redeliveries","id")) for v in data[0][name]),
          "39 号未发送尝试出现上游回执")


def verify_deployment(data,final):
    files=PINS["files"]
    check(PINS["run"]==RUN and len(data)==5 and data[3]["pins"]==PINS["jev"],"部署或 Open-Jev 版本")
    for f in (PRO/"cases.json",PRO/"pins.json",VELA):
        check(sha256(f.read_bytes()).hexdigest()==files[f.name],f"{f.name} 已变化")
    queues=allocation.placement(data,final)
    verify_preflight(data,final)
    for node,s in enumerate(data):
        check(not node or not s["routing"] and not s["wire"] and not s["redeliveries"],f"{node} 意外网关")
        check(set(s["exported"])<=set(ARMS),f"{node} 策略变化")
        expected=files.keys() if node in WORKERS else ("judge.py",)
        for name in expected:
            if name=="run05.py" and not final and not s["exported"]:continue
            check(s["hashes"].get(name)==files[name],f"节点 {node} {name} 版本冲突")
    check(not data[3]["exported"],"判别服务不应生成补丁")
    return queues

def judge_check(arm,chosen,records,ctx):
    rec=chosen["judge"]
    key=chosen["calibration_id"]
    check(key in records and records.pop(key)==rec and rec["arm"]==arm and rec["id"]==key and
          SHA.fullmatch(rec["state_hash"]) and SHA.fullmatch(rec["question_hash"]) and
          0<rec["processed"]<=rec["logical"] and rec["queue_ms"]>=0 and rec["compute_ms"]>0,ctx+" Jev 回执")
    expect={"tier","thinking"} if arm in ("dual","saving") else {"route"} if arm=="classifier" else None
    check(rec["scores"] and (not expect or set(rec["scores"])==expect) and
          rec["scores"].keys()==rec["answers"].keys()==rec["logits"].keys(),ctx+" 问题")
    for k,p in rec["scores"].items():
        out=rec["answers"][k]
        logits=rec["logits"][k]
        temp=PINS["jev"]["temperature"]
        exp=[math.exp((z-max(logits))/temp) for z in logits]
        check(len(p)==len(exp) and abs(sum(p.values())-1)<1e-5 and out["choice"] in p and
              p[out["choice"]]>=max(p.values())-1e-6 and 0<=out["confidence"]<=1 and
              p.keys()==out["probabilities"].keys() and all(0<=v<=1 and abs(v-z/sum(exp))<1e-5 and
              abs(v-out["probabilities"][name])<1e-5 for (name,v),z in zip(p.items(),exp)),ctx+" 概率 "+k)
        uniform=1/len(p)
        expected=(max(out["probabilities"].values())-uniform)/(1-uniform)
        check(abs(expected-out["confidence"])<1e-6,ctx+" 置信度 "+k)
    if arm=="classifier":
        check(chosen["effort"]==chosen["target"]==rec["answers"]["route"]["choice"],ctx+" libsy")
    elif arm=="complexity":
        check(chosen["lite_alias"]=="luna-"+chosen["effort"] and chosen["reason"]=="jev_classifier",ctx+" LiteLLM")
    else:
        accepted=not rec["answers"]["tier"].get("abstained") and chosen["tier_confidence_bp"]>=5000
        gated=arm=="saving" and accepted and chosen["tier"]=="strong" and chosen["tier_bp"]["strong"]<7500
        check(chosen["tier_accepted"]==accepted and chosen["gated"]==gated,ctx+" 门控记录与原始分类不符")
        check(chosen["saving"]==(arm=="saving") and chosen["min_confidence_bp"]==5000 and
              chosen["gate_bp"]==7500 and chosen["confidence_source"]=="format_response" and
              (not chosen["gated"] or arm=="saving" and chosen["tier_accepted"] and
               chosen["effective_tier"]=="fast"),ctx+" CodeWhale")
    return Counter(judge_calls=1,jev_tokens=rec["processed"],logical=rec["logical"],
                   compute_us=round(1000*rec["compute_ms"]),queue_us=round(1000*rec["queue_ms"]))

def paid(key,sess,level,step,attempt,wires,receipts,ctx,status=200):
    check(key in wires and key in receipts,ctx+" 缺失或重复的网关请求")
    w,q=wires.pop(key),receipts.pop(key)
    check(sess==w["session"]==w["prompt_cache_key"]==q["session_id"] and
          q["step_index"]==step and q["attempt_index"]==attempt and
          q["upstream_model"]==w["wire_model"]==MODEL and q["status_code"]==q["http_status_code"]==status,ctx+" 网关信息")
    check(level==w["requested"]==w["wire_effort"]==q["profile"]==q["target_effort"]==q["recommended_profile"] and
          not q["handoff_triggered"] and not q["masking_triggered"] and q["decision_path"]=="explicit",ctx+" 档位")
    return w,q

def catalog_charge(choice,wires,receipts,ctx):
    c=choice["catalog_receipt"]
    key=choice["calibration_id"]
    check(c["id"]==sid("catalog-id/"+key) and c["session"]==sid("catalog-session/"+key) and
          SHA.fullmatch(c["input_hash"]) and SHA.fullmatch(c["output_hash"]) and c["state_hash"]==choice["state_sha256"],
          ctx+" 清单请求 ID")
    ctx+=" 分类器 "+c["id"]
    w,q=paid(c["id"],c["session"],"none",1,1,wires,receipts,ctx)
    check(not w["updates"] and w["baseline_effort"]=="none" and not q["switch_triggered"] and q["prev_profile"] is None
          and c["usage"]["completion_tokens"]<=512,ctx+" 独立档位")
    if choice["reason"]=="cw_catalog":
        check(choice["provider"]=="openai" and choice["model"]==MODEL,ctx+" 清单候选")
    else: check(choice["reason"]=="invalid_catalog" and choice["effort"]=="medium",ctx+" 清单回退")
    return bill(dict(usage=c["usage"],estimate=q["estimated_cost_usd"]),q,ctx)

def episode(arm,i,task,v,required,pin,wires,receipts,scores):
    name=f"{arm} #{i} {task}"
    row=v["row"]
    if "verifier_timeout" in v:
        verifier_deadline.validate(arm,i,v)
        total,events=account(arm,i,task,v,pin,wires,receipts,scores)
        # This indicator counts solutions confirmed before the limit. It is not a reward.
        total.update(graded=0,verifier_timeout=1,solved=0)
        return total,events
    solved=row["resolved"]
    check(v["required"]==required and 0<=v["passed"]<=required and
          solved==v["reward"]==int(v["passed"]==required) and v["result"]==("PASSED" if solved else "FAILED"),
          name+" 官方判分")
    total,events=account(arm,i,task,v,pin,wires,receipts,scores)
    total.update(graded=1,solved=solved,verify_s=row["verify_s"])
    return total,events


def account(arm,i,task,v,pin,wires,receipts,scores):
    """Reconcile one generation using only requests and generation metadata."""
    name=f"{arm} #{i} {task}"
    row=v["submission"]
    sess=sid(f"{RUN}/{arm}/{task}")
    check((row["arm"],row["index"],row["id"],row["session"])==(arm,i,task,sess) and
          v["generated"] and row["image"].endswith("@"+pin) and row["sha256"]==v["patch"] and
          ("row" not in v or before_grading(v["row"])==row),name+" 执行信息")
    check(row["ids"] and all(row["ids"]==[a["calibration_id"] for a in v[x]] for x in ("choices","attempts")),name+" 请求链")
    total=Counter(seconds=row["seconds"])
    step=attempt=1
    prior=committed=baseline=None
    previous=Counter()
    last_receipt=None
    history=[]
    events=[]
    opening=v["choices"][0]["opening_sha256"]
    for c,a in zip(v["choices"],v["attempts"],strict=True):
        key=a["calibration_id"]
        ctx=f"{name} {key}"
        level=c["effort"]
        e=c["evidence"]
        kind="retry" if attempt>1 else "opening" if not prior else "tools"
        failed=key in recovery.ERRORS
        http_status=recovery.ERRORS[key][1] if failed else 200
        if failed:
            check(key==row["ids"][-1] and a["outcome"]=="error" and row.get("unpriced")==[key],ctx+" 终止位置")
        else:
            check(a["outcome"] in ("action","format_error") and a["model"]==MODEL,ctx+" 模型或结果")
        check(
              c["session"]==a["session"]==sess and c["step"]==a["step"]==step and
              c["attempt"]==a["attempt"]==attempt and c["policy"]==a["policy"]==arm and
              c["effort"]==a["effort"] in LEVELS,ctx+" 执行请求")
        check(e["kind"]==kind and bool(e["calls"])==(kind=="tools") and all(SHA.fullmatch(f["output_hash"]) for f in e["calls"])
              and SHA.fullmatch(c["input_sha256"]) and SHA.fullmatch(c["state_sha256"]) and c["opening_sha256"]==opening and
              (e["prompt"],e["output"],e["cached"])==(previous["prompt"],previous["output"],previous["hit"]),ctx+" 可见证据")
        check((kind!="retry" or level==prior) and (arm not in ("mom","adaptive","table") or not prior or level==prior),ctx+" 保持")
        if arm=="alias":check(c["alias"]=="luna-"+level and SHA.fullmatch(c["source_hash"]),ctx+" 别名")
        if arm in ("mom","table","task") and (kind=="opening" or arm=="task" and kind=="tools"):
            check(c["vela_input"]==opening,ctx+" Vela")
        w,q=paid(key,sess,level,step,attempt,wires,receipts,ctx,http_status)
        finish="http_error" if failed else a["finish"]
        check(failed or finish in ("stop","tool_calls","length","content_filter"),ctx+" 结束标记")
        complete=not failed and finish not in ("length","content_filter")
        expired=recovery.expiration(arm,i,step,attempt,last_receipt,q,w,committed,baseline,history)
        last_receipt=[q,w]
        if expired is not None:
            committed=baseline=None
            history=[]
        changed=committed is not None and level!=committed
        updates=w["updates"]
        check(q["prev_profile"]==committed and q["switch_triggered"]==changed and
              w["baseline_effort"]==(baseline or level) and len(updates)==len(history)+int(changed) and
              updates[:len(history)]==history and (not changed or updates[-1]["effort"]==level) and
              all(a1["index"]<a2["index"] for a1,a2 in zip(updates,updates[1:])),ctx+" 缓存重放")
        main=recovery.missing(arm,i,q,w,a,c) if failed else bill(a,q,ctx)
        requires=kind!="retry"
        check(("catalog_receipt" in c)==(arm=="catalog" and requires) and ("judge" in c)==(arm in JEV and requires),
              ctx+" 路由次数")
        extra=catalog_charge(c,wires,receipts,ctx) if "catalog_receipt" in c else Counter()
        j=judge_check(arm,c,scores,ctx) if "judge" in c else Counter()
        total.update(main)
        total.update(extra)
        total.update(j)
        delta=LEVELS.index(level)-LEVELS.index(prior or level)
        total.update({level:1,"main_calls":1,"main_nano":main["nano"],"router_calls":extra["calls"],"router_nano":extra["nano"],
            "up":int(delta>0),"down":int(delta<0),"wire_changes":int(changed),"retry":int(attempt>1),
            "latency_us":c["latency_us"],"tool_calls":len(e["calls"]),"multi":int(len(e["calls"])>1),
            "incomplete":int(not failed and not complete)})
        events.append(dict(arm=arm,index=i,key=key,step=step,attempt=attempt,effort=level,previous=prior,committed=committed,
            change=int(changed),expired_idle_s=expired,http_status=http_status,finish=finish,status=a["outcome"],delta=delta,level0=w["baseline_effort"],
            updates=len(updates),choice=c,main=main,extra=extra,judge=j,elapsed_s=a["elapsed_s"]))
        prior=level
        previous=main
        if complete:
            committed=level
            baseline=baseline or level
            history=updates
        if a["outcome"]=="action":step+=1;attempt=1
        else:attempt+=1
    estimate=sum(round(a.get("estimate",0)*1e9) for a in v["attempts"])
    check(total["main_nano"]==estimate and ("row" not in v or v["row"]["estimated_nano"]==estimate)
          and total["main_nano"]+total["router_nano"]==total["nano"],name+" 费用")
    if total["unpriced"]:
        expected=(recovery.server_error.ROUTER_NANO,30) if arm=="catalog" else (0,0)
        check(total["unpriced"]==1 and (total["router_nano"],total["router_calls"])==expected,name+" 中断分类费")
    total["changed"]=int(bool(total["up"] or total["down"]))
    return total,events

def verify_workflow(sequence,episodes,final):
    check(len({e["index"] for e in sequence})==len(sequence)<=50,"工作流重复反馈")
    last=0
    history=[]
    inputs=[]
    for n,e in enumerate(sequence):
        i=e["index"]
        prior=sha256(json.dumps(history,sort_keys=True).encode()).hexdigest()
        ctx=f"adaptive #{i} 反馈 {n}"
        check(e["sequence"]==n and e["started"]>=last and e["prior_hash"]==prior and i in range(50),ctx+" 顺序")
        inputs.append(history.copy())
        if "feedback" in e:
            check(e["finished"]>=e["started"],ctx+" 时间")
            last=e["finished"]
            history.append(e["feedback"])
        else:
            terminal=n+1==len(sequence)
            check(terminal and (not final or i in episodes and
                  verifier_deadline.last_decision(e,episodes[i])),ctx+" 悬空")
        if i not in episodes:
            check(not final,ctx+" 缺少判分")
            continue
        v=episodes[i]
        lease=v["choices"][0]["lease"]
        check(lease=={k:v1 for k,v1 in e.items() if k not in ("feedback","finished","patch")} and
              lease["decision"]["effort"]==v["choices"][0]["effort"],ctx+" 选档")
        if "feedback" in e:
            check("verifier_timeout" not in v,ctx+" 无判分不得入账")
            check(e["feedback"]==dict(effort=lease["decision"]["effort"],solved=v["reward"],usd=v["row"]["estimated_nano"]/1e9)
                  and e["patch"]==v["patch"],ctx+" 判分或成本")
    if final:
        pending=sum("verifier_timeout" in v for v in episodes.values())
        check(len(sequence)==50 and pending<=1 and len(history)==50-pending,"工作流未完成")
    if inputs:
        rebuilt=gh_runtime.decisions(inputs)
        for e,decision in zip(sequence,rebuilt,strict=True):
            check(e["decision"]==decision,f'adaptive #{e["index"]} 上游 JS 决策不一致')

def generation_events(data):
    """Require the full, closed request ledger without requiring grades or importing outcomes."""
    queues=verify_deployment(data,True)
    index={r["id"]:i for i,r in enumerate(json.loads((PRO/"cases.json").read_bytes()))}
    pins=json.loads((PRO/"pins.json").read_bytes())
    wires=unique_id(data[0]["wire"],"id")
    receipts=unique_id(data[0]["routing"],"calibration_id")
    scores=dict(data[3]["scores"])
    events=[]
    seen=set()
    for node,s in enumerate(data):
        check(not s["interruptions"],f"节点 {node} 有未处理的中断")
        for arm,g in s["exported"].items():
            for task,v in g.items():
                i=index[task]
                check(i in queues[node] and (arm,i) not in seen and "submission" in v,
                      f"{arm} #{i} 节点 {node} 缺少生成记录或重复")
                seen.add((arm,i))
                _,steps=account(arm,i,task,v,pins[task],wires,receipts,scores)
                events.extend(steps)
    check(seen=={(a,i) for a in ARMS for i in range(50)},"生成记录未齐")
    check(not receipts and not wires and not scores,"仍有未关联请求或判别回执")
    check(Counter(e["key"] for e in events if e["main"]["unpriced"])==Counter(recovery.ERRORS.keys()),
          "异常请求未对齐")
    return events


def audit(data,final=False):
    queues=verify_deployment(data,final)
    index,required=required_counts(PRO)
    pins=json.loads((PRO/"pins.json").read_bytes())
    wires=unique_id(data[0]["wire"],"id")
    receipts=unique_id(data[0]["routing"],"calibration_id")
    scores=dict(data[3]["scores"])
    check(all(x["id"] in wires for x in data[0]["redeliveries"]),"未知重传")
    groups={arm:{} for arm in ARMS}
    evidence={arm:{} for arm in ARMS}
    events=[]
    for node,s in enumerate(data):
        check(not s["interruptions"],f"节点 {node} 需要单独核对异常")
        if final and node in WORKERS:
            replays=json.loads((CACHE/f"replay-{node}.json").read_bytes(),object_pairs_hook=unique)
        else:replays={}
        for arm,g in s["exported"].items():
            for task,v in g.items():
                i=index[task]
                ctx=f"{arm} #{i} 节点 {node}"
                check(i in queues[node] and i not in groups[arm],ctx+" 题目归属或重复")
                if "verifier_timeout" in v:
                    v=verifier_deadline.record(node,arm,i,v)
                if "row" not in v:
                    check(not final,ctx+" 未完成")
                    continue
                if not final and any(k not in receipts or k not in wires or (arm in JEV and c.get("judge") and k not in scores)
                                     for k,c in zip(v["row"]["ids"],v["choices"])):
                    # Snapshots query different hosts a few seconds apart.
                    continue
                if "preflight39" in data[0]:
                    check(bool(v["choices"]) and
                          (v["choices"][0]["opening_sha256"]==vela_extra.AFTER)==(i==39),
                          ctx+" 迁移后的开局不符")
                counts,steps=episode(arm,i,task,v,required[task],pins[task],wires,receipts,scores)
                recovery.verify(arm,i,v)
                if final:
                    rep=replays.pop(v["row"]["session"],{})
                    check(rep.get("evidence")==digest([before_grading(v["row"]),v["choices"],v["attempts"]]) and
                          rep["calls"]==len(steps) and rep["arm"]==arm and rep["index"]==i and
                          SHA.fullmatch(rep["trace_sha256"]) and rep["trace_sha256"]==v["trace_sha256"],
                          ctx+" 原生回放错误")
                groups[arm][i]=counts
                evidence[arm][i]=v
                events.extend(steps)
        check(not replays,f"多余的回放 {node}")
    continuation.verify(data,evidence,final)
    verify_workflow(data[0].get("adaptive",[]),evidence["adaptive"],final)
    if final:
        check(all(len(g)==50 for g in groups.values()),"缺少试验结果")
        check(all(c["graded"]+c["verifier_timeout"]==1 for g in groups.values() for c in g.values()),
              "判分状态不唯一")
        expected={verifier_deadline.CASE} if verifier_deadline.PIN else set()
        check({(a,i) for a,g in groups.items() for i,c in g.items() if c["verifier_timeout"]}==expected,
              "未判分题目与存档不符")
        recovery.archive(data,evidence)
        check(Counter(e["key"] for e in events if e["main"]["unpriced"])==Counter(recovery.ERRORS.keys()),
              "未计价请求 ID 或数量不符")
        check(sum(e["expired_idle_s"] is not None for e in events)==1,"会话过期次数与记录不符")
        check(not receipts and not wires and not scores,
              f"未关联请求 {list(receipts)[:2]} {list(wires)[:2]} {list(scores)[:2]}")
    return groups,events,evidence

if __name__=="__main__":
    data=load()
    groups,events,evidence=audit(data,"--final" in sys.argv)
    for arm,g in groups.items():
        total=Counter()
        for v in g.values(): total.update(v)
        print(arm,len(g),total["main_calls"],total["router_calls"],total["judge_calls"],
              "moves",total["up"],total["down"],"usd",total["nano"]/1e9)
    print("audited",sum(map(len,groups.values())),"episodes",
          sum(c["graded"] for g in groups.values() for c in g.values()),"official verdicts",
          sum(c["verifier_timeout"] for g in groups.values() for c in g.values()),"verifier timeouts",
          len(events),"executions",
          "all statuses",Counter(q["status_code"] for q in data[0]["routing"]),
          "redeliveries",len(data[0]["redeliveries"]))
