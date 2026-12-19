"""Isolate the three native AWF failure prices without changing the paid run.

Use the exact same units per dollar and historical permutations for each level.
Only the study's level argument varies. Native selectAdaptive, buildSummary
and applyRun are loaded from the frozen JS artifacts for all levels.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile

from audit_tests import check
from . import order_replay as replay, gh_native as gh

LEVELS=("economy","balanced","robust")
EXPECTED={"economy":100,"balanced":500,"robust":2500}


def driver(level):
    check(level in LEVELS,"unsupported level")
    original=(gh.HERE/"gh_driver.cjs").read_bytes()
    body=original.replace(b"\r\n",b"\n")
    config=b"const level = 'balanced';\nconst unitsPerDollar = awf.PRICE[level] / 0.005;"
    check(body.count(config)==1,"changed price adapter")
    arg=f"const level = '{level}';\nconst unitsPerDollar = awf.PRICE.balanced / 0.005;"
    for k,v in EXPECTED.items():
        arg+=f"\nif (awf.PRICE.{k}!=={v}) throw Error('unverified failure price');"
    return body.replace(config,arg.encode())


@contextmanager
def selector(level):
    folder=gh.root()
    gh.verify(folder,gh.JS)
    with tempfile.TemporaryDirectory(prefix="gh-aw-level-") as td:
        path=Path(td)/"gh_driver.cjs"
        path.write_bytes(driver(level))
        args=[os.environ.get("GH_NODE") or "node",path,folder]
        yield lambda histories:gh._call(args,histories)


def boundary(groups):
    g=replay.cohort(groups)
    replay.fingerprints(g)
    schedule=replay.orders(14)
    evolving=[[] for _ in schedule]
    with selector("balanced") as select:
        for j in range(10):
            expected=gh._adaptives(evolving)
            check(select(evolving)==expected,"balanced driver diverged")
            for i,(d,h) in enumerate(zip(expected,evolving,strict=True)):
                a=d["effort"]
                solved,nano=g[a][schedule[i][j]]
                h.append(dict(effort=a,solved=solved,usd=nano/1e9))
    return len(evolving)*10


def simulate(groups,folder,level):
    check(level in ("economy","robust"),"balanced uses the live driver")
    g=replay.cohort(groups)
    metadata=replay.fingerprints(g)
    schedule=replay.orders()
    rows=[]
    with selector(level) as select:
        for k in range(0,len(schedule),250):
            rows.extend(replay.play(g,schedule[k:k+250],k,select))
            print(level,len(rows),"native JS histories",flush=True)
    path=folder/f"orders-{level}.json"
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(**metadata,level=level,rows=rows),sort_keys=True,allow_nan=False))
    tmp.replace(path)
    return rows


def results(groups,folder,balanced,final):
    matched={"balanced":balanced}
    for level in ("economy","robust"):
        path=folder/f"orders-{level}.json"
        if path.exists() or final:matched[level]=replay.load(groups,path,level)
    if not balanced:return [],{}
    table=[]
    summaries={}
    for level in LEVELS:
        if level not in matched:continue
        rows=matched[level]
        s=replay.summarize(rows,groups)
        s["price_usd"]=EXPECTED[level]/100000
        s["all_after_first_low"]=sum(r["low"]==49 for r in rows[2:])
        s["changed"]=sum(r["efforts"]!=b["efforts"] for r,b in zip(rows[2:],balanced[2:],strict=True))
        summaries[level]=s
        for r,b in zip(rows,balanced,strict=True):
            check(r["order"]==b["order"],"unpaired schedule")
            table.append(dict(level=level,**r))
    return table,summaries


if __name__=="__main__":
    from . import metrics
    groups,_=metrics.history()
    dest=metrics.audit.CACHE
    baseline=replay.load(groups,dest/"order-replay.json")
    if "--verify" not in sys.argv:
        print("balanced equality",boundary(groups),flush=True)
        for level in ("economy","robust"):simulate(groups,dest,level)
    _,summaries=results(groups,dest,baseline,True)
    for k,s in summaries.items():
        print(k,s["solved"],s["nano"],s["low"]["median"],s["high"]["median"],s["medium_meets"],s["changed"])
