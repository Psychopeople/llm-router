"""Reconcile dynamic worker receipts, gateway accounting, outbound settings and first verdict."""
from collections import Counter
from hashlib import sha256
import gzip
import json
from pathlib import Path
import sys

import audit_tests
import compare
from .build import calibration
from .fleet import CACHE, RUN, HERE, QUEUES

ARMS=("ladder","session")
LEVELS=("low","medium","high")
ROOT=HERE.parent
check=audit_tests.check


def snapshot():
    return [json.loads(gzip.decompress((CACHE/f"{i}.json.gz").read_bytes()),object_pairs_hook=audit_tests.unique)
            for i in range(5)]


def unique_id(rows, field):
    records={}
    for row in rows:
        key=row[field]
        check(key and key not in records,f"请求重复 {key}")
        records[key]=row
    return records


def interrupted_opening(v,wires,receipts):
    """Allow an explicitly archived first-request 504 only. Never classify it as free."""
    key,task,arm=v["key"],v["task"],v["arm"]
    ctx=f"{arm} {task} {key} 首次请求中断"
    check(arm in ARMS and len(v["choices"])==len(v["attempts"])==1 and key in receipts and key in wires,ctx)
    a,c=v["attempts"][0],v["choices"][0]
    q,w=receipts.pop(key),wires.pop(key)
    session=sha256(f"{RUN}/{arm}/{task}".encode()).hexdigest()[:32]
    check(a["calibration_id"]==c["calibration_id"]==key and
          a["session"]==c["session"]==q["session_id"]==w["session"]==w["prompt_cache_key"]==session and
          a["policy"]==c["policy"]==arm and q["upstream_model"]==w["wire_model"]=="gpt-6-luna" and
          q["step_index"]==q["attempt_index"]==a["attempt"]==a["step"]==c["step"]==c["attempt"]==1 and
          c["evidence"]["kind"]=="opening" and not c["evidence"]["calls"] and not w["updates"] and
          c["effort"]==a["effort"]==q["profile"]==q["target_effort"]==q["recommended_profile"]==
          w["requested"]==w["wire_effort"]==w["baseline_effort"]=="low",ctx)
    check(a["outcome"]=="error" and a["error_class"]=="Timeout" and
          a["http_status"]==q["status_code"]==504 and q["http_status_code"] in (504,None) and
          "usage" not in a and a.get("estimate") is None and q["estimated_cost_usd"] is None and
          all(q[k+"_tokens"] is None for k in ("prompt","completion","cached","cache_write","cache_write_12h",
                                               "uncached","reasoning")),ctx+" 非无回执超时")


def bill(a, q, ctx):
    u=a["usage"]
    details=u["prompt_tokens_details"]
    split=details["cache_write_tokens_details"]
    r=u["completion_tokens_details"].get("reasoning_tokens")
    p,o,h,w,l=(u["prompt_tokens"],u["completion_tokens"],details["cached_tokens"],
               details["cache_write_tokens"],split["ttl_12h_tokens"])
    check(all(type(n) is int and n>=0 for n in (p,o,h,w,l)) and l<=w and h+w<=p and
          (r is None or type(r) is int and 0<=r<=o) and u["total_tokens"]==p+o and
          split["ttl_30m_tokens"]==w-l and details.get("cache_creation_tokens",w)==w,ctx+" 用量")
    expected=(p,o,h,w,l,r,p-h-w)
    check(expected==tuple(q.get(f+"_tokens") for f in
          ("prompt","completion","cached","cache_write","cache_write_12h","reasoning","uncached")),ctx+" 网关用量不符")
    nano=100*(p-h-w)+10*h+125*(w-l)+250*l+500*o
    check(round(a["estimate"]*1e9)==nano==round(q["estimated_cost_usd"]*1e9),ctx+" 费用不符")
    return Counter(calls=1,prompt=p,output=o,hit=h,write=w,long=l,reasoning=r or 0,
                   missing=int(r is None),nano=nano)


def episode(arm,i,task,v,required,pin,wires,receipts):
    name=f"{arm} #{i} "
    row=v["row"]
    session=sha256(f"{RUN}/{arm}/{task}".encode()).hexdigest()[:32]
    check((row["arm"],row["index"],row["id"],row["session"])==(arm,i,task,session) and
          row["image"].endswith("@"+pin) and row["sha256"]==v["patch"] and v["generated"],name+" 执行信息")
    reward=row["resolved"]
    check(v["required"]==required and 0<=v["passed"]<=required and
          reward==v["reward"]==int(v["passed"]==required) and
          v["result"]==("PASSED" if reward else "FAILED"),name+" 官方判分")
    check(row["ids"] and all(row["ids"]==[a["calibration_id"] for a in v[k]]
                               for k in ("choices","attempts")),name+" 请求链不一致")
    total=Counter(graded=1,solved=reward)
    step=attempt=1
    prev=None
    committed=None
    history=[]
    events=[]
    last=None
    for choice,a in zip(v["choices"],v["attempts"]):
        key=a["calibration_id"]
        ctx=name+key
        check(key in receipts and key in wires,ctx+" 缺少或重复回执")
        q=receipts.pop(key)
        wire=wires.pop(key)
        check(q["http_status_code"]==q["status_code"]==200 and
              a["outcome"] in ("action","format_error") and
              a["model"]==wire["wire_model"]==q["upstream_model"]=="gpt-6-luna",ctx+" 模型或响应")
        check(choice["session"]==a["session"]==wire["session"]==q["session_id"]==wire["prompt_cache_key"]==session and
              arm==a["policy"]==choice["policy"] and
              q["step_index"]==a["step"]==choice["step"]==step and
              q["attempt_index"]==a["attempt"]==choice["attempt"]==attempt,ctx+" 会话或步次")
        level=choice["effort"]
        ev=choice["evidence"]
        kind="retry" if attempt>1 else "opening" if not prev else "tools"
        check(ev["kind"]==kind and bool(ev["calls"])==(kind=="tools") and
              len(ev["calls"])==len(choice["tests"]) and len(choice["input_sha256"])==64,ctx+" 工具边界")
        if last is not None:
            check((ev["prompt"],ev["output"],ev["cached"],ev["micro"])==
                  (last["prompt"],last["output"],last["hit"],last_micro),ctx+" 上步用量")
        check(level in LEVELS and level==a["effort"]==wire["requested"]==wire["wire_effort"]==
              q["profile"]==q["target_effort"]==q["recommended_profile"] and wire["baseline_effort"]=="low" and
              q["decision_path"]=="explicit" and not q["handoff_triggered"] and not q["masking_triggered"],
              ctx+" 决策与上游不符")
        delta=LEVELS.index(level)-LEVELS.index(prev or "low")
        # A length-limited response is billed, but does not advance gateway history.
        # The worker retains the requested effort across the official format retry.
        check(a["finish"] in ("tool_calls","stop","length","content_filter"),ctx+" 未知结束标记")
        complete=a["finish"] not in ("length","content_filter")
        switch=level!=(committed or "low")
        check(abs(delta)<=1 and (kind=="tools" or not delta) and q["prev_profile"]==committed and
              switch==q["switch_triggered"],ctx+" 换档时机")
        if delta:
            check(choice["move"]==("LadderMoveEffortUp" if delta>0 else "LadderMoveEffortDown"),ctx+" 换档方向")
        proposed=history+([level] if switch else [])
        check(proposed==[x["effort"] for x in wire["updates"]],ctx+" 档位重放")
        last=bill(a,q,ctx)
        last_micro=round(a["estimate"]*1e6)
        last.update({level:1,"up":int(delta>0),"down":int(delta<0),"retry":int(attempt>1),
                     "switched_nano":last["nano"] if delta else 0})
        total.update(last)
        events.append(dict(arm=arm,index=i,step=step,attempt=attempt,effort=level,previous=prev,
                           request_id=key,input_sha256=choice["input_sha256"],
                           gateway_previous=committed,wire_switch=int(switch),finish=a["finish"],committed=int(complete),
                           reason=choice["reason"],delta=delta,latency_us=choice["latency_us"],
                           calls=len(ev["calls"]),issues=[c["issue"] for c in ev["calls"]],
                           tests=choice["tests"],status=a["outcome"],counts=last))
        prev=level
        if complete:
            committed,history=level,proposed
        if a["outcome"]=="action":
            step+=1
            attempt=1
        else:
            attempt+=1
    check(total["nano"]==row["estimated_nano"],name+" 总费用不符")
    total["changed"]=int(bool(total["up"] or total["down"]))
    total["touched_high"]=int(bool(total["high"]))
    return total,events


def audit(data,final=False):
    index,required=audit_tests.required_counts(ROOT)
    pins=json.loads((ROOT/"pins.json").read_bytes())
    digest=sha256((CACHE/"router").read_bytes()).hexdigest()
    prior=calibration()
    wires=unique_id(data[0]["wire"],"id")
    receipts=unique_id(data[0]["routing"],"calibration_id")
    check(all(x["id"] in wires for x in data[0]["redeliveries"]),"未知重传")
    groups={a:{} for a in ARMS}
    events=[]
    if final:
        check(len(data)==len(QUEUES),"节点数量异常")
    for node,s in enumerate(data):
        check(s["router"]==digest and s["prior"]==prior and set(s["exported"])<=set(ARMS),f"节点 {node} 版本")
        check(not node or not s["routing"] and not s["wire"],f"节点 {node} 意外网关")
        for interrupted in s.get("interruptions",[]):
            check(index[interrupted["task"]] in QUEUES[node],f"节点 {node} 中断记录位置异常")
            interrupted_opening(interrupted,wires,receipts)
        for arm,tasks in s["exported"].items():
            for task,v in tasks.items():
                i=index[task]
                if final:
                    check(i in QUEUES[node],f"{arm} #{i} 节点 {node} 与配对计划不符")
                check(i not in groups[arm],f"{arm} #{i} 重复")
                if "row" not in v:
                    check(not final,f"{arm} #{i} 尚未完成")
                    continue
                counts,logs=episode(arm,i,task,v,required[task],pins[task],wires,receipts)
                groups[arm][i]=counts
                events.extend(logs)
    if final:
        check(all(len(g)==50 for g in groups.values()),"缺题")
        check(not receipts and not wires,f"未关联请求 {list(receipts)[:3]} {list(wires)[:3]}")
    return groups,events


if __name__=="__main__":
    data=snapshot()
    groups,events=audit(data,"--final" in sys.argv)
    for a,g in groups.items():
        s=compare.aggregate(g,g.keys())
        print(a,compare.score(s),s["calls"],compare.usd(s),"changed",s["changed"],"moves",s["up"],s["down"])
    print("gateway",Counter(r["status_code"] for r in data[0]["routing"]),"retransmit",len(data[0]["redeliveries"]))
