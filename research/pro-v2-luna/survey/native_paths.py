"""Offline matched-input checks for selection boundaries changed by the study."""
from collections import Counter, defaultdict
from hashlib import sha256
import json

from audit_tests import check
from . import gh_luna

CW = ("dual","saving","catalog")


def turns(events):
    """One real user prompt per SWE episode. Keep the first observed decision.

    No model is called. This only attributes selector overhead and divergent
    decisions at recorded prefixes. It never produces hypothetical grades.
    """
    grouped=defaultdict(list)
    for event in events:
        if event["arm"] in CW:
            grouped[event["arm"],event["index"]].append(event)
    rows=[]
    for (arm,idx),group in sorted(grouped.items()):
        group.sort(key=lambda r:(r["step"],r["attempt"]))
        kinds=[e["choice"]["evidence"]["kind"] for e in group]
        check(kinds.count("opening")==1 and kinds[0]=="opening",f"{arm} #{idx} user boundary")
        first=group[0]["effort"]
        changed=[i for i,e in enumerate(group) if e["effort"]!=first]
        cost=Counter()
        for n,(e,k) in enumerate(zip(group,kinds,strict=True)):
            c=e["choice"]
            call=("catalog_receipt" if arm=="catalog" else "judge") in c
            check(k in ("opening","tools","retry") and call==(k!="retry"),f"{arm} #{idx} classifier frequency")
            if not call:
                check(e["effort"]==group[n-1]["effort"],f"{arm} #{idx} retry changed effort")
                continue
            if n:
                cost["extra_calls"]+=1
                cost["extra_nano"]+=e["extra"]["nano"]
                cost["extra_compute_us"]+=e["judge"]["compute_us"]
                cost["extra_latency_us"]+=c["latency_us"]
                cost["extra_prompt"]+=e["extra"]["prompt"]
                cost["extra_output"]+=e["extra"]["output"]
            else:
                cost["first_nano"]+=e["extra"]["nano"]
            if arm=="catalog":
                cost["nonstop"]+=int(c["catalog_receipt"]["finish"]!="stop")
                cost["fallback"]+=int(c["reason"]=="invalid_catalog")
                cost["missing_thinking"]+=int(c["reason"]!="invalid_catalog" and not c.get("thinking"))
        rows.append(dict(arm=arm,index=idx,first=first,main_calls=len(group),retry=kinds.count("retry"),
            extra_calls=cost["extra_calls"],different_steps=len(changed),
            first_difference=changed[0]+1 if changed else None,first_nano=cost["first_nano"],
            extra_nano=cost["extra_nano"],extra_prompt=cost["extra_prompt"],extra_output=cost["extra_output"],
            extra_compute_us=cost["extra_compute_us"],extra_latency_us=cost["extra_latency_us"],
            nonstop=cost["nonstop"],fallback=cost["fallback"],missing_thinking=cost["missing_thinking"]))
    return rows


def turn_stats(rows):
    fields=("main_calls","retry","extra_calls","different_steps","first_nano","extra_nano",
            "extra_prompt","extra_output","extra_compute_us","extra_latency_us",
            "nonstop","fallback","missing_thinking")
    out={}
    for a in CW:
        group=[r for r in rows if r["arm"]==a]
        out[a]=dict(n=len(group),different_cases=sum(bool(r["different_steps"]) for r in group),
                    **{k:sum(r[k] for r in group) for k in fields})
    return out


def pool(events,cases):
    """Compare native single-model offers to the observed OpenAI projection.

    Resolve using the exact opening for each arm. The historical High inputs
    are a reference for route equality, not a new trial of the strict offers.
    """
    index={c["id"]:i for i,c in enumerate(cases)}
    prompts=json.loads((gh_luna.VSR/"boundaries.json").read_bytes())
    historic=[(index[x["task"]],sha256(x["opening"].encode()).hexdigest()) for x in prompts if x["arm"]=="high"]
    check(sorted(i for i,_ in historic)==list(range(len(cases))),"high boundaries")
    head=[e for e in events if e["arm"]=="table" and e["choice"]["evidence"]["kind"]=="opening"]
    inputs=[("high_history",i,h,None) for i,h in sorted(historic)]
    inputs.extend(("table",e["index"],e["choice"]["opening_sha256"],e["choice"]) for e in head)
    outputs=gh_luna.from_hashes([h for _,_,h,_ in inputs])
    rows=[]
    for (origin,i,key,c),r in zip(inputs,outputs,strict=True):
        check(r["opening_sha256"]==key,f"{origin} #{i} input changed")
        if c is not None:
            check((c["label"],c["difficulty"])==(r["label"],r["difficulty"]),f"table #{i} input labels")
        actual=c["effort"] if c else "high"
        rows.append(dict(origin=origin,index=i,opening_sha256=key,label=r["label"],difficulty=r["difficulty"],
                         actual=actual,projection_source=c["source_pair"] if c else "",
                         strict=r["effort"],different=int(actual!=r["effort"])))
    return rows


def pool_stats(rows):
    def stats(origin):
        g=[r for r in rows if r["origin"]==origin]
        return dict(n=len(g),different=sum(r["different"] for r in g),
                    strict=dict(Counter(r["strict"] for r in g)),
                    actual=dict(Counter(r["actual"] for r in g)),
                    sources=dict(Counter(r["projection_source"] for r in g if r["projection_source"])))
    return {a:stats(a) for a in ("high_history","table")}
