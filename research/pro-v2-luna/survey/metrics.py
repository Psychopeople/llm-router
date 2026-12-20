"""Public, prompt-free paired data for the five-project Pro V2 study."""
from collections import Counter
import csv
import json
import math
from pathlib import Path
import sys

import numpy as np
from audit_tests import check
import compare
from dynamic import audit as historical
from . import audit, crosscheck, native_paths, direct_input, decision_check, lite_trace, stage_replay, order_replay, replicates, gh_levels
from . import stream_replay, cache_turns, gh_defaults, openings, direct_contrast, gh_clock, gh_impact, lite_precedence, native_turns, vllm_openings
from .plan import ARMS, WORKERS, QUEUES, LEVELS, JEV
from . import cost_components, judge_time
from . import gh_controller, stage_session_replay, paired_outcomes, jev_systemone_replay, direct_windows, session_probe, lite_sessions

from .recovery import INDEX as INTERRUPTED
from .restore_edits import INDEX as SERVER_ERROR
from .readonly_timeout import INDEX as ADAPTIVE_TIMEOUT

HERE=audit.HERE
ROOT=HERE.parent
HISTORY=("none","low","medium","high","ladder","session")
ORDER=HISTORY+ARMS
COUNTS="calls unpriced main_calls router_calls judge_calls prompt hit write long output reasoning missing nano main_nano router_nano".split()
MOVES="low medium high up down changed retry".split()
DYNAMIC="wire_changes tool_calls multi incomplete latency_us jev_tokens logical compute_us queue_us".split()
BILL="prompt hit write long output reasoning missing nano".split()
RESAMPLES=20000
SEED=20261219

def table(path,rows):
    check(rows and all(row.keys()==rows[0].keys() for row in rows),"CSV format "+str(path))
    with path.open("w",encoding="utf8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=rows[0].keys(),lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

def usd(nano):
    return f"{nano/1e9:.9f}"

def history():
    cases,fixed,prior_extra,_=compare.audit(ROOT,True)
    dyn,steps=historical.audit(historical.snapshot(),True)
    groups={**fixed,**dyn}
    keys=set()
    with (ROOT/"dynamic/pairs.csv").open(encoding="utf8") as f:
        for row in csv.DictReader(f):
            arm,i=row["arm"],int(row["index"])
            c=groups[arm][i]
            check(cases[i]["id"]==row["task"] and (arm,i) not in keys and
                  all(c[k]==int(row[k]) for k in BILL+["solved","calls"] if k!="missing"),f"{arm} 历史对照 {i}")
            keys.add((arm,i))
            c.update(main_calls=c["calls"],main_nano=c["nano"])
            if arm in LEVELS:c[arm]=c["calls"]
    check(len(keys)==300,"历史数据缺行")
    return groups,prior_extra

def qtile(vals,q):
    return round(float(np.quantile(vals,q)),4) if len(vals) else None

def comparison(groups,arm,base,draws):
    ids=sorted(groups[arm])
    a,b=groups[arm],groups[base]
    check(all(i in b for i in ids),"not paired")
    rows=np.array([[a[i]["solved"]-b[i]["solved"],a[i]["nano"],b[i]["nano"]] for i in ids],dtype=np.int64)
    # Only non-negative, unobserved charges are possible. A matched reference
    # must be fully priced before a saving can be described as an upper bound.
    check(not any(b[i].get("unpriced",0) for i in ids),"参照组存在未计价请求")
    missing=sum(a[i].get("unpriced",0) for i in ids)
    known=int(rows[:,1].sum())
    reference=int(rows[:,2].sum())
    sample=rows[draws].sum(axis=1)
    delta=100*sample[:,0]/len(ids)
    saving=100*(1-sample[:,1]/sample[:,2])
    win=int((rows[:,0]>0).sum())
    loss=int((rows[:,0]<0).sum())
    n=win+loss
    # Exact two-sided McNemar, exploratory. In particular this does not
    # establish non-inferiority or account for selection among strategies.
    p=min(1.,sum(math.comb(n,i) for i in range(min(win,loss)+1))*2/2**n)
    return dict(arm=arm,baseline=base,n=len(ids),wins=win,losses=loss,ties=len(ids)-n,
        pp=round(100*(win-loss)/len(ids),4),pp_low=qtile(delta,.025),pp_high=qtile(delta,.975),
        unpriced=missing,cost_basis="known_subtotal" if missing else "complete",
        known_nano=known,reference_nano=reference,
        missing_to_parity_usd=usd(reference-known) if missing and reference>known else None,
        saved_pct=round(100*(1-known/reference),4),saved_low=qtile(saving,.025),
        saved_high=qtile(saving,.975),exact_p=round(p,6) if "adaptive" not in (arm,base) else None)

def paired(groups):
    rows=[]
    draws={}
    for arm in ARMS:
        size=len(groups[arm])
        if not size:continue
        if size not in draws:
            draws[size]=np.random.default_rng(SEED).integers(0,size,(RESAMPLES,size))
        refs=["medium","session","low","high"]
        if arm=="saving" and set(groups[arm])==set(groups["dual"]):refs.append("dual")
        for ref in refs:rows.append(comparison(groups,arm,ref,draws[size]))
    return rows

def sensitivity(groups):
    """Drop the same case from all arms. Keep the actual adaptive history."""
    ids=set(range(50))
    check(all(set(groups[a])==ids for a in ORDER),"敏感性分析必须有 17 组相同的 50 题")
    rows=[]
    keys=("solved","nano","prompt","hit","output","reasoning","calls")
    # Drop incidents symmetrically. Isolate the preflight replacement of case 39
    # here. Compare actual historical headers separately in openings.cohorts.
    priced={INTERRUPTED,SERVER_ERROR,ADAPTIVE_TIMEOUT}
    ungraded={i for g in groups.values() for i,v in g.items() if v.get("verifier_timeout")}
    omit_sets={"priced":priced,"clean":priced|{27},"common":priced|{27,39},
               "graded":priced|{27}|ungraded}
    totals={a:{k:sum(v[k] for v in groups[a].values()) for k in keys} for a in ORDER}
    for arm in ORDER:
        g=groups[arm]
        omit=g[INTERRUPTED]
        row=dict(arm=arm,excluded_index=INTERRUPTED,n=49,
                 excluded_solved=omit["solved"],excluded_nano=omit["nano"],
                 **{k:int(value-omit[k]) for k,value in totals[arm].items()})
        omitted=g[SERVER_ERROR]
        missing=sum(v["unpriced"] for v in g.values())
        incomplete=[missing-g[i]["unpriced"] for i in range(50)]
        row.update(unpriced=incomplete[INTERRUPTED],exclude_both_unpriced=incomplete[INTERRUPTED]-omitted["unpriced"],
                   leave_one_unpriced=sum(n>0 for n in incomplete))
        for prefix in ("","exclude_both_"):
            row[prefix+"cost_basis"]="known_subtotal" if row[prefix+"unpriced"] else "complete"
        row.update(usd=usd(row["nano"]),rate=round(100*row["solved"]/49,4),
                   exclude_both_n=48,exclude_both_solved=row["solved"]-omitted["solved"],
                   exclude_both_nano=row["nano"]-omitted["nano"],
                   exclude_both_usd=usd(row["nano"]-omitted["nano"]))
        for label,excluded in omit_sets.items():
            keep=ids-excluded
            row[label+"_n"]=len(keep)
            row[label+"_exclude"]="|".join(map(str,sorted(excluded)))
            for key in (*keys, "unpriced"):
                row[label+"_"+key]=sum(g[i][key] for i in keep)
            row[label+"_usd"]=usd(row[label+"_nano"])
            check(row[label+"_unpriced"]==0,"剔除后仍有未知费用")
            for base in ("medium","session"):
                base_nano=sum(groups[base][i]["nano"] for i in keep)
                row[base+"_"+label+"_saved_pct"]=round(100*(1-row[label+"_nano"]/base_nano),4)
        for base in ("medium","session"):
            b=groups[base]
            check(not any(x["unpriced"] for x in b.values()),"敏感性对照有未知费用")
            diffs=[]
            savings=[]
            for i in range(50):
                diffs.append(totals[arm]["solved"]-g[i]["solved"]-totals[base]["solved"]+b[i]["solved"])
                savings.append(100*(1-(totals[arm]["nano"]-g[i]["nano"])/(totals[base]["nano"]-b[i]["nano"])))
            candidates=[i for i in range(50) if diffs[i]>=0 and savings[i]>0]
            confirmed=sum(not incomplete[i] for i in candidates)
            reduced=totals[base]["nano"]-b[INTERRUPTED]["nano"]-b[SERVER_ERROR]["nano"]
            row.update({base+"_exclude_both_saved_pct":round(100*(1-row["exclude_both_nano"]/reduced),4),
                        base+"_diff":diffs[INTERRUPTED],base+"_saved_pct":round(savings[INTERRUPTED],4),
                        base+"_min_diff":min(diffs),base+"_max_diff":max(diffs),
                        base+"_min_saved_pct":round(min(savings),4),base+"_max_saved_pct":round(max(savings),4),
                        base+"_count_at_least_as_many_and_cheaper":confirmed,
                        base+"_possible_count":len(candidates)})
        rows.append(row)
    return rows

def compact(d):
    return json.dumps(d,ensure_ascii=False,separators=(",",":"),sort_keys=True,allow_nan=False)

def latency_scope(arm):
    if arm=="adaptive":return "worker_only_excludes_selector"
    if arm in ("table","task","mom"):return "worker_with_cached_vela"
    return "worker"


def step_row(event):
    c=event["choice"]
    j=c.get("judge",{})
    z=c.get("catalog_receipt",{})
    calls=c["evidence"]["calls"]
    ret={k:event[k] for k in ("arm","index","step","attempt","effort","previous","delta","change","expired_idle_s","committed","level0","updates","finish","status","elapsed_s")}
    ret.update(http_status=event["http_status"],session=c["session"],request_id=event["key"],opening_sha256=c["opening_sha256"],input_sha256=c["input_sha256"],
        state_sha256=c["state_sha256"],kind=c["evidence"]["kind"],reason=c["reason"],latency_us=c["latency_us"],
        latency_scope=latency_scope(event["arm"]),session_source=c.get("source_hash") if event["arm"]=="alias" else None,
        tools=len(calls),issues="|".join(x["issue"] for x in calls),source_label=c.get("label"),model_pair=c.get("source_pair"),
        vela_score=c.get("vela_score"),vela_lane=c.get("vela_lane"),tier=c.get("tier"),thinking=c.get("thinking"),
        effective_tier=c.get("effective_tier"),effective_thinking=c.get("effective_thinking"),
        accepted=c.get("tier_accepted"),thinking_accepted=c.get("thinking_accepted"),saving_gate=c.get("gated"),
        alias=c.get("alias",c.get("lite_alias")),judge_question=j.get("question_hash"),judge_input=j.get("state_hash"),
        judge_compute_ms=j.get("compute_ms"),queue_ms=j.get("queue_ms"),jev_tokens=j.get("processed"),logical=j.get("logical"),
        judge_answers=compact(j["answers"]) if j else None,
        routing_id=z.get("id"),routing_input=z.get("input_hash"),routing_output=z.get("output_hash"),
        routing_finish=z.get("finish"))
    for group,prefix in (("main",""),("extra","router_")):
        ret.update({prefix+k:event[group][k] for k in BILL})
    known=usd(event["main"]["nano"]+event["extra"]["nano"])
    unpriced=event["main"]["unpriced"]
    if unpriced:
        for k in BILL:ret[k]=None
    ret.update(usd=None if unpriced else known,unpriced=unpriced,known_usd=known)
    return ret

def summaries(groups,events,evidence,cases,queues=QUEUES):
    pairs=[]
    rows=[]
    for arm in ORDER:
        g=groups[arm]
        if not g:continue
        old=arm in HISTORY
        selected=[e for e in events if e["arm"]==arm]
        times=[e["choice"]["latency_us"]/1000 for e in selected if arm!="adaptive"
               and e["choice"]["reason"] not in ("task_hold","format_retry")]
        compute=[e["judge"]["compute_us"]/1000 for e in selected if e["judge"]]
        total=compare.aggregate(g,g.keys())
        primary={k:total[k]-sum(e["extra"][k] for e in selected) for k in ("hit","prompt")}
        def counts(c):
            r={k:c[k] for k in COUNTS+MOVES+DYNAMIC}
            if old:
                for key in DYNAMIC:r[key]=None
                if arm not in ("ladder","session"):
                    r["retry"]=None
                    if arm=="none":
                        for lv in LEVELS:r[lv]=None
            r.update(usd=usd(c["nano"]),router_usd=usd(c["router_nano"]),main_usd=usd(c["main_nano"]),
                     cost_basis="known_subtotal" if c["unpriced"] else "complete")
            return r
        timeouts=sum(c.get("verifier_timeout",0) for c in g.values())
        rows.append(dict(arm=arm,origin="history" if old else "survey05n",n=len(g),solved=total["solved"],
            graded=len(g)-timeouts,verifier_timeouts=timeouts,solved_upper=total["solved"]+timeouts,
            rate=round(total["solved"]/len(g)*100,4),**counts(total),per_case=usd(total["nano"]/len(g)),
            per_solved=usd(total["nano"]/total["solved"]) if total["solved"] else None,
            main_prompt=primary["prompt"],main_hit=primary["hit"],
            main_hit_pct=round(100*primary["hit"]/primary["prompt"],3),
            hit_pct=round(100*total["hit"]/total["prompt"],3),p50_ms=qtile(times,.5),p95_ms=qtile(times,.95),
            latency_scope=latency_scope(arm) if not old else None,
            jev_p50_ms=qtile(compute,.5),agent_s=round(total["seconds"],3) if not old else None,
            verify_s_known=round(total["verify_s"],3) if not old else None,
            verify_s=round(total["verify_s"],3) if not old and not timeouts else None))
        for i,c in sorted(g.items()):
            v=evidence.get(arm,{}).get(i,{})
            row=v.get("row",{})
            owner=next((n for n,q in queues.items() if i in q),None)
            check(old or owner is not None,"缺失实际执行节点")
            no_grade=bool(c.get("verifier_timeout"))
            pairs.append(dict(arm=arm,index=i,task=cases[i]["id"],solved=c["solved"],**counts(c),
                verification="history" if old else "verifier_timeout" if no_grade else "official",
                official_solved=None if no_grade else c["solved"],verify_limit_s=None if old else 3000,
                node=owner if not old else None,session=row.get("session"),patch=row.get("sha256"),
                passed=v.get("passed"),required=v.get("required"),agent_s=row.get("seconds"),verify_s=row.get("verify_s"),
                status=row.get("status"),export_recovery=row.get("export_recovery"),seconds_source=row.get("seconds_source"),
                continued_at=row.get("continued_at"),
                efforts="".join(x["effort"][0].upper() for x in v.get("choices",[]))))
    return rows,pairs

def behavior(arm,events):
    raw=[e for e in events if e["arm"]==arm]
    steps=[e for e in raw if e["choice"]["reason"] not in ("task_hold","format_retry")]
    choices=[e["choice"] for e in steps]
    flags=Counter(c["reason"] for c in choices)
    counter=lambda xs:dict(Counter(xs).most_common())
    out=dict(reason=dict(flags),actions=len(choices),hold=len(raw)-len(steps),
             opening=counter(e["effort"] for e in steps if e["choice"]["evidence"]["kind"]=="opening"),
             activated=counter(c["effort"] for c in choices),outcomes=counter(e["status"] for e in raw))
    if arm in ("dual","saving"):
        out.update(accepted=sum(c["tier_accepted"] for c in choices),reasoning_accepted=sum(c["thinking_accepted"] for c in choices),
            gated=sum(bool(c["gated"]) for c in choices),tier=counter(c["tier"] for c in choices),
            thought=counter(c["thinking"] for c in choices))
    elif arm=="complexity":out["tiers"]=counter(c["tier"] for c in choices)
    elif arm=="catalog":out["thought"]=counter(str(c.get("thinking")) for c in choices)
    elif arm=="table":out["labels"]=counter(c["label"] for c in choices)
    elif arm=="stage":out["holds"]=sum("hold" in c["reason"] for c in choices)
    elif arm=="adaptive":out["roles"]=counter(c["lease"]["decision"]["role"] for c in choices)
    if arm in JEV:
        out["queue_p50"]=qtile([c["judge"]["queue_ms"] for c in choices],.5)
        out["judge_p95"]=qtile([c["judge"]["compute_ms"] for c in choices],.95)
    # Only warm follow-up tool turns are relevant to the switch comparison.
    # Cache hit rates are descriptive. Prompt length, role and task are not controlled here.
    for switch,key in ((0,"stay"),(1,"switch"),(2,"expired")):
        xs=[e for e in raw if e["choice"]["evidence"]["kind"]=="tools" and e["status"]!="error"
            and (2 if e["expired_idle_s"] is not None else e["change"])==switch]
        hit=sum(e["main"]["hit"] for e in xs)
        p=sum(e["main"]["prompt"] for e in xs)
        out[key]=dict(calls=len(xs),hit=hit,prompt=p,rate=round(100*hit/p,3) if p else None)
    return out

def workflow(seq):
    rows=[]
    for e in seq:
        feedback=e.get("feedback")
        check(feedback is not None or e is seq[-1],"中间步骤缺少反馈")
        d=e["decision"]
        rows.append(dict(sequence=e["sequence"]+1,index=e["index"],effort=d["effort"],reason=d["reason"],
            role=d["role"],incumbent_before=d["incumbent_before"],incumbent_after=d["incumbent"],
            tests_used_before=d["tests_used"],prior_hash=e["prior_hash"],feedback_received=int(feedback is not None),
            solved=feedback["solved"] if feedback else None,usd=f'{feedback["usd"]:.9f}' if feedback else None,
            usd_basis=("known_subtotal" if e["index"]==ADAPTIVE_TIMEOUT else "complete") if feedback else None,
            patch=e.get("patch"),started=e["started"],finished=e.get("finished")))
    return rows

def publish(final):
    data=audit.load()
    new,events,evidence=audit.audit(data,final)
    earlier,extras=history()
    groups={**earlier,**new}
    dest=HERE if final else audit.CACHE/"preview"
    dest.mkdir(exist_ok=True,parents=True)
    archive=audit.CACHE/"order-replay.json"
    randomized=order_replay.load(groups,archive) if final or archive.exists() else []
    price_rows,prices=gh_levels.results(groups,audit.CACHE,randomized,final)
    if price_rows:table(dest/"orders.csv",price_rows)
    cases=json.loads((ROOT/"cases.json").read_bytes())
    queues={n:s["queue"] for n,s in enumerate(data)}
    summary,pairs=summaries(groups,events,evidence,cases,queues)
    invoices,components=cost_components.split(pairs,summary)
    table(dest/"cost_components.csv",invoices)
    overlap={}
    if final or len(pairs)==850:
        cells,overlap=paired_outcomes.summarize(pairs,ORDER)
        table(dest/"outcomes.csv",cells)
    handoffs=[dict(phase=phase,kernel="") | s[field]
              for phase,field in (("memory","handoff"),("disk","tail_handoff")) for s in data if field in s]
    if handoffs:table(dest/"allocation.csv",handoffs)
    order=sorted(events,key=lambda e:(ARMS.index(e["arm"]),e["index"],e["step"],e["attempt"]))
    steps=[step_row(e) for e in order]
    durations,time_parts=judge_time.summarize(steps)
    if durations:table(dest/"judge_time.csv",durations)
    cache_rows,cache=cache_turns.annotate(steps)
    if cache_rows:table(dest/"cache_turns.csv",cache_rows)
    if cache["within"]:table(dest/"cache_within.csv",cache["within"])
    channels=vllm_openings.checked_rows(vllm_openings.native_rows(),order,final)
    if channels:table(dest/"vllm_routes.csv",channels)
    controls=replicates.contrasts(groups)
    if controls:table(dest/'controls.csv',controls)
    compare_rows=paired(groups)
    seq=workflow(data[0]["adaptive"])
    fee_rows=gh_impact.replay(data[0]["adaptive"],events,final=final)
    if fee_rows:table(dest/"feedback_cost.csv",fee_rows)
    timing=audit.CACHE/"gh-clock.json"
    measurements=json.loads(timing.read_bytes()) if timing.exists() else []
    elapsed=gh_clock.validate(measurements,data[0]["adaptive"],final)
    if elapsed:
        check(len(elapsed)==len(seq),"工作流计时缺少历史")
        for row,rec,ms in zip(seq,measurements,elapsed,strict=True):
            row.update(offline_ns_1=rec["elapsed_ns"][0],offline_ns_2=rec["elapsed_ns"][1],
                       offline_ns_3=rec["elapsed_ns"][2],offline_median_ms=ms,
                       decision_hash=rec["decision_hash"])
    streams=stream_replay.compare(audit.CACHE,steps,seq,data[0]["adaptive"],qtile) if final else []
    if streams:table(dest/"streams.csv",streams)
    task_lookups=stream_replay.task_lookups(steps,qtile,final)
    outcomes={a:behavior(a,order) for a in ARMS}
    for arm in ARMS:
        outcomes[arm]["agent_status"]=dict(Counter(v["row"]["status"] for v in evidence[arm].values()))
    verification=audit.CACHE/"decision-check.json"
    proof=json.loads(verification.read_bytes()) if verification.exists() else []
    decisions=decision_check.validate(proof,order,final)
    if decisions:table(dest/"decision_check.csv",sorted(decisions,key=lambda r:(r["arm"],r["index"],r["request_id"])))
    direct_ids={e["key"] for e in order if e["arm"]=="classifier" and "judge" in e["choice"]}
    measured=[]
    for n in WORKERS:
        source=audit.CACHE/f"direct-{n}.json"
        if source.exists():
            measured.extend(r for r in json.loads(source.read_bytes()) if r["request_id"] in direct_ids)
    covered={r["request_id"] for r in measured}
    direct_stats=direct_input.stats(measured,[e for e in order if e["key"] in covered])
    direct_stats["unmeasured"]=len(direct_ids-covered)
    if measured and not final:table(dest/"direct_inputs.csv",sorted(measured,key=lambda x:(x["index"],x["step"],x["attempt"])))
    paired_direct=audit.CACHE/"direct-contrast.json"
    native_prefixes=direct_contrast.compare(
        json.loads(paired_direct.read_bytes()) if paired_direct.exists() else {},measured,order,queues,final)
    if native_prefixes:table(dest/"direct_contrast.csv",native_prefixes)
    direct_stats["comparison"]=direct_contrast.stats(native_prefixes)
    turns=native_paths.turns(order)
    if turns:table(dest/"turns.csv",turns)
    pool=native_paths.pool(order,cases)
    table(dest/"offers.csv",pool)
    turn_stats=native_paths.turn_stats(turns)
    pool_stats=native_paths.pool_stats(pool)
    defaults=gh_defaults.plain_table(pool) if final else []
    identity=gh_defaults.replay(seq,earlier) if final else []
    pipeline=gh_controller.replay(pool,seq,earlier,identity) if final else []
    if final:
        check(len(defaults)==200 and len(identity)==50,"gh-aw defaults")
        table(dest/"awf_labels.csv",defaults)
        table(dest/"awf_models.csv",identity)
        table(dest/"awf_controller.csv",pipeline)
    for arm,v in turn_stats.items():
        row=next((r for r in summary if r["arm"]==arm),None)
        if not row:continue
        check((v["n"],v["main_calls"],v["extra_calls"]+v["n"],v["first_nano"]+v["extra_nano"],v["different_cases"])==
              (row["n"],row["main_calls"],row["judge_calls"]+row["router_calls"],row["router_nano"],row["changed"]),
              f"{arm} 调用边界错误")
    check(pool_stats["table"]["n"]==len(new["table"]),"路由表开局缺失")
    cross=crosscheck.replay(order)
    dispatcher={}
    if final:
        from .cw_native import dispatch_replay
        cross=dispatch_replay.check(order,cross)
        dispatcher=dispatch_replay.summarize(cross)
    if cross:table(dest/"same_state.csv",cross)
    robust=sensitivity(groups) if final else []
    traces={}
    headers={}
    exact=[]
    probes=[]
    if final:
        check(not direct_stats["unmeasured"],"缺少结构化输入复核")
        table(dest/"sensitivity.csv",robust)
        check(len(summary)==17 and len(pairs)==850 and len(seq)==50 and len(compare_rows)==45,"缺少实验组")
        check(len(steps)==sum(r["main_calls"] for r in summary[6:]),"请求数不匹配")
        check(sum(s["unpriced"] for s in steps)==sum(r["unpriced"] for r in summary[6:]) and
              sum((s["nano"] or 0)+s["router_nano"] for s in steps)==sum(r["nano"] for r in summary[6:]),"账目不匹配")
        proofs=[]
        for n in WORKERS:
            rep=json.loads((audit.CACHE/f"replay-{n}.json").read_bytes())
            for sess,v in rep.items():proofs.append(dict(node=n,session=sess,**v))
        table(dest/"replay.csv",sorted(proofs,key=lambda r:(r["arm"],r["index"])))
        traces={r["session"]:r["trace_sha256"] for r in proofs}
        windows=direct_windows.validate(json.loads((audit.CACHE/"direct-windows.json").read_bytes()),
                                         order,queues,traces,measured)
        direct_stats["windows"]=direct_windows.stats(windows)
        table(dest/"direct_inputs.csv",windows)
        messages=openings.checked(audit.CACHE,cases,ARMS,steps,traces)
        headers,exact=openings.cohorts(messages,groups,ARMS)
        table(dest/"openings.csv",messages)
        table(dest/"matched.csv",exact)
        probes=session_probe.published(data,messages)
        for name,rows in zip(("session_probe","session_signals"),session_probe.tables(probes),strict=True):
            table(dest/(name+".csv"),rows)
    turn_file=audit.CACHE/"native-turns.json"
    raw_turns=json.loads(turn_file.read_bytes()) if turn_file.exists() else {}
    native_inputs=native_turns.validate(raw_turns,order,queues,traces,final)
    if native_inputs:table(dest/"native_inputs.csv",native_inputs)
    stage=[]
    forms=[]
    for n in WORKERS:
        side=audit.CACHE/f"stage-{n}.json"
        if side.exists():stage.extend(json.loads(side.read_bytes()))
        path=audit.CACHE/f"lite-{n}.json"
        if path.exists():forms.extend(json.loads(path.read_bytes()))
    paired_stage=stage_replay.validate(stage,order,traces,final)
    if paired_stage:table(dest/"stage_observations.csv",paired_stage)
    incremental=stage_session_replay.published(audit.CACHE,order,traces,queues) if final else []
    if incremental:table(dest/"stage_session.csv",incremental)
    systemone=jev_systemone_replay.validate(json.loads((audit.CACHE/"systemone.json").read_bytes()),
                                             order,queues,traces,True) if final else []
    if systemone:table(dest/"systemone.csv",systemone)
    native=lite_trace.validate(forms,order,traces,final)
    if native:table(dest/"lite_transport.csv",native)
    pins=lite_sessions.validate(json.loads((audit.CACHE/"lite-sessions.json").read_bytes()),
                                native_inputs,native) if final else []
    if pins:table(dest/"lite_sessions.csv",pins)
    overrides=lite_precedence.load(audit.CACHE,WORKERS,final)
    if overrides:table(dest/"lite_precedence.csv",overrides)
    lite={a:sum(r["arm"]==a for r in native) for a in ("alias","complexity")}
    for name,rs in (("summary",summary),("pairs",pairs),("steps",steps),("paired",compare_rows),("workflow",seq)):
        if rs:table(dest/(name+".csv"),rs)
    details=dict(streams=streams,cache=cache,task_lookups=task_lookups,overlap=overlap,components=components,
                 stage_session=stage_session_replay.stats(incremental) if incremental else {},
                 systemone=jev_systemone_replay.stats(systemone),
                 session_probe=session_probe.stats(probes) if probes else {},dispatcher=dispatcher,
                 lite_sessions=lite_sessions.stats(pins) if pins else {},judge_time=time_parts,
                 awf_controller=gh_controller.stats(pipeline) if pipeline else {},
                 awf_defaults=gh_defaults.pool_summary(defaults),awf_identity=gh_defaults.identity_summary(identity),
                 openings=headers,matched=exact,controls=controls,final=final,run=audit.RUN,behavior=outcomes,same_state=crosscheck.summary(cross),prior_extra=extras,seed=SEED,draws=RESAMPLES,
                 gh_selector=dict(n=len(elapsed),p50_ms=qtile(elapsed,.5),p95_ms=qtile(elapsed,.95)),
                 feedback_cost=gh_impact.summary(fee_rows),price_levels=prices,order_replay=order_replay.summarize(randomized,groups),
                 precedence=dict(n=len(overrides),overridden=sum(o["override"] for o in overrides)),
                 native_inputs=native_turns.summarize(native_inputs),vllm_openings=vllm_openings.summary(channels),
                 stage_observations=stage_replay.stats(paired_stage),lite_transport=lite,sensitivity=robust,turn_stats=turn_stats,pool_stats=pool_stats,direct_stats=direct_stats,decision_checks=len(decisions),
                 redeliveries=len(data[0]["redeliveries"]),statuses=Counter(str(r["status_code"]) for r in data[0]["routing"]),
                 unpriced=sum(r["unpriced"] for r in summary[len(HISTORY):]),
                 total_nano=sum(r["nano"] for r in summary[len(HISTORY):]),
                 task_count=sum(r["n"] for r in summary[len(HISTORY):]),
                 graded=sum(r["graded"] for r in summary[len(HISTORY):]),
                 verifier_timeouts=sum(r["verifier_timeouts"] for r in summary[len(HISTORY):]),
                 feedback_received=sum(e["feedback_received"] for e in seq))
    (dest/"details.json").write_text(json.dumps(details,ensure_ascii=False,indent=2,sort_keys=True)+"\n",encoding="utf8")
    print("final" if final else "preview",details["task_count"],"episodes,",len(steps),"requests,",
          len(seq),"selections,",sum(e["feedback_received"] for e in seq),"feedback events")
    return dest,details,summary,pairs,compare_rows,seq

if __name__=="__main__":publish("--final" in sys.argv)
