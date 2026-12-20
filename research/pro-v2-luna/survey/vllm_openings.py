"""Isolate the conditions behind Balance's agentic lane on the real openings.

Run the compiled upstream SystemOne predicates. Never query a solver or hide
tools from an actual agent. These probes apply only to the selector.
"""
from collections import Counter
from copy import deepcopy
import csv
from hashlib import sha256
from . import vela_extra, vllm_check as native

# Digests of the two executables used in this study. Upstream source and
# compiler instructions are in vllm_check.py and build_mom.py.
BINARIES = {"balance-check.exe":"909cb63f23b5b40e2dff2d6772b1132791aec1d03d3216cb45eeedcf264ce4a5",
            "mom-native.exe":"9069c14f608d7a9109b571dae299cdebb33550bcd3d401bae15ddd516748dc06"}


def require(ok, msg):
    if not ok:
        raise ValueError("Balance opening: "+msg)


def probes(query):
    require(not query["Active"] and query["Tokens"] == 0, "expected opening")
    rows = dict(original=query, no_tools=dict(query,NoTools=True),
                disabled=dict(query,Disabled=True), active=dict(query,Active=True),
                long_input=dict(query,Active=True,Tokens=200000))
    for role in ("task","tools","use","none"):
        q=deepcopy(query)
        if role!="task":
            q["Task"]="writing"
        if role!="tools":
            q["Values"]["systemone:needs:tools"]=0.
        if role!="use":
            q["Values"]["systemone:tool_use"]=0.
        rows[role+"_only"]=q
    return rows


def native_rows():
    for exe in (native.LIVE,native.NATIVE):
        if exe.name in BINARIES:
            require(sha256(exe.read_bytes()).hexdigest()==BINARIES[exe.name],"changed "+exe.name)
    with (native.HERE.parent/"vsr/signals.csv").open(encoding="utf8") as f:
        info=list(csv.DictReader(f))+[vela_extra.feature()]
    samples=list(native.signals())
    queries=[probes(q) for q in samples[::3]]
    require(len(info)==len(queries)==64 and len(samples)==192,"missing input")
    deployed=native.call(native.LIVE,samples)
    checked=native.call(native.NATIVE,[q for subset in queries for q in subset.values()])
    size=len(queries[0])
    lookup={}
    for n,(record,query) in enumerate(zip(info,queries,strict=True)):
        x=dict(zip(query,checked[n*size:(n+1)*size],strict=True))
        require([x[k] for k in ("original","active","long_input")]==deployed[n*3:(n+1)*3],
                "different native and formal route")
        require(len({(v["score"],v["band"]) for v in x.values()})==1, "non-tool score changed")
        opening=x["original"]
        h=record["sha256"]
        require(h not in lookup and abs(opening["score"]-float(record["score"]))<1e-6 and
                opening["lane"]==record["lane"],"wrong signal identity")
        lookup[h]=dict(index=int(record["index"]), opening_sha256=h, score=opening["score"],
                       band=opening["band"], task_label=record["task"],
                       needs_tools=float(record["needs.tools"]), tool_use=float(record["tool_use"]),
                       **{k+"_lane":v["lane"] for k,v in x.items()})
    return lookup


def checked_rows(lookup, events, final):
    by_arm={a:{} for a in ("task","mom","table")}
    for event in events:
        arm=event["arm"]
        if arm in by_arm:
            by_arm[arm].setdefault(event["index"],[]).append(event)
    overlap=set.intersection(*(set(g) for g in by_arm.values()))
    require(not final or overlap==set(range(50)), "missing matched tasks")
    result=[]
    for i in sorted(overlap):
        episodes={arm:g[i] for arm,g in by_arm.items()}
        entry=episodes["task"][0]["choice"]
        h=entry["opening_sha256"]
        require(h in lookup and lookup[h]["index"]==i, f"#{i} unknown opening")
        record=lookup[h]
        counts=Counter()
        for arm,history in episodes.items():
            for j,event in enumerate(history):
                c=event["choice"]
                kind=c["evidence"]["kind"]
                require((kind=="opening")== (j==0) and c["opening_sha256"]==h,f"#{i} {arm} mixed prefixes")
                if kind=="retry" or j and arm!="task":
                    continue
                expected=("original" if not j else "long_input" if c["evidence"]["prompt"]>=200000 else "active")
                lane=record[expected+"_lane"]
                require(c["vela_input"]==h and c["vela_score"]==record["score"] and c["vela_lane"]==lane,
                        f"#{i} {arm} {event['key']} signal mismatch")
                if arm=="mom":
                    require(c["reason"]=="weighted_"+record["band"], f"#{i} wrong band")
                if arm=="task":
                    require(c["reason"]=="lane_"+lane, f"#{i} wrong channel")
                    counts[expected]+=1
        result.append(dict(**record,mom_effort=episodes["mom"][0]["effort"],
                           task_effort=episodes["task"][0]["effort"],table_effort=episodes["table"][0]["effort"],
                           task_decisions=sum(counts.values()), active_turns=counts["active"],long_turns=counts["long_input"]))
    return result


def summary(rows):
    if not rows:
        return {"n":0}
    return dict(n=len(rows),min_score=min(v["score"] for v in rows),max_score=max(v["score"] for v in rows),
                tools_alone=sum(v["tools_only_lane"]=="agentic" for v in rows),
                task_alone=sum(v["task_only_lane"]=="agentic" for v in rows),
                use_alone=sum(v["use_only_lane"]=="agentic" for v in rows),
                none=sum(v["none_only_lane"]=="agentic" for v in rows),
                undeclared=dict(Counter(v["no_tools_lane"] for v in rows)),
                disabled=dict(Counter(v["disabled_lane"] for v in rows)),
                task_decisions=sum(v["task_decisions"] for v in rows))


if __name__=="__main__":
    from . import audit
    _,events,_=audit.audit(audit.load())
    print(summary(checked_rows(native_rows(),events,False)))
