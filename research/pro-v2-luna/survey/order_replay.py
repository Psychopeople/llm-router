"""Counterfactual order check using the frozen gh-aw JS and historical fixed arms.

No comparison row from this exercise represents a new solve. The policy is
called on strictly earlier observations; task indices never enter JS.
"""
from collections import Counter
from hashlib import sha256
import json
import random
from pathlib import Path
import sys

from audit_tests import check
from . import gh_native as gh, gh_runtime
from .plan import LEVELS

SEED=20261220
SAMPLES=1000
HERE=Path(__file__).resolve().parent
SYMBOL={a:a[0].upper() for a in LEVELS}
EFFORT={s:a for a,s in SYMBOL.items()}


def cohort(arms):
    g={}
    for a in LEVELS:
        check(set(arms[a])==set(range(50)),f"missing fixed {a}")
        g[a]={}
        for i,r in arms[a].items():
            solved,nano=r["solved"],r["nano"]
            check(type(solved) is int and solved in (0,1) and type(nano) is int and nano>0,"invalid outcome")
            g[a][i]=(solved,nano)
    return g


def orders(n=SAMPLES):
    base=list(range(50))
    rng=random.Random(SEED)
    return [base,base[::-1]]+[rng.sample(base,len(base)) for _ in range(n)]


def assemble(g,trial,order,levels,roles):
    check(sorted(order)==list(range(50)) and len(levels)==len(roles)==50,"expected 50 tasks")
    check(set(levels)<=set(EFFORT) and levels.startswith("M") and set(roles)<={"s","t"} and
          roles.startswith("s") and roles.count("t")<=20,"invalid route or test budget")
    selected=[g[EFFORT[level]][i] for i,level in zip(order,levels,strict=True)]
    solved=sum(v for v,c in selected)
    nano=sum(c for v,c in selected)
    return dict(trial=trial,kind="given" if trial==0 else "reverse" if trial==1 else "permutation",
                order=" ".join(map(str,order)),efforts=levels,roles=roles,solved=solved,nano=nano,
                usd=f"{nano/1e9:.9f}",tests=roles.count("t"),
                **{a:levels.count(s) for a,s in SYMBOL.items()})


def play(g,schedule,offset=0,selector=gh_runtime.decisions):
    # Read the selected cell only after the unmodified JS has decided.
    history=[[] for _ in schedule]
    levels=[""]*len(history)
    roles=[""]*len(history)
    for step in range(50):
        decisions=selector(history)
        for k,(observations,d) in enumerate(zip(history,decisions,strict=True)):
            check(d["tests_used"]==roles[k].count("t") and d["role"] in ("serve","test"),"feedback sequence")
            effort=d["effort"]
            solved,nano=g[effort][schedule[k][step]]
            observations.append(dict(effort=effort,solved=solved,usd=nano/1e9))
            levels[k]+=SYMBOL[effort]
            roles[k]+=d["role"][0]
    return [assemble(g,offset+k,order,levels[k],roles[k]) for k,order in enumerate(schedule)]


def fingerprints(g):
    pins=json.loads((HERE/"versions.json").read_bytes())["files"]
    gh.verify(gh.root(),gh.JS)
    for f in ("gh_driver.cjs","gh_native.py"):
        check(gh.digest(HERE/f)==pins[f],"frozen gh-aw driver changed")
    return dict(seed=SEED,samples=SAMPLES,driver=pins["gh_driver.cjs"],
                feedback_sha256=sha256(json.dumps(g,sort_keys=True,separators=(",",":")).encode()).hexdigest())


def simulate(groups,folder):
    g=cohort(groups)
    metadata=fingerprints(g)
    schedule=orders()
    rows=[]
    for k in range(0,len(schedule),250):
        rows.extend(play(g,schedule[k:k+250],k))
        print(len(rows),"native JS histories",flush=True)
    data=dict(**metadata,rows=rows)
    path=folder/"order-replay.json"
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,sort_keys=True,allow_nan=False),encoding="utf8")
    tmp.replace(path)
    return rows


def load(groups,path,level=None):
    g=cohort(groups)
    data=json.loads(path.read_bytes())
    rows=data.pop("rows")
    check(data.pop("level",None)==level,"unexpected AWF level")
    check(data==fingerprints(g) and len(rows)==SAMPLES+2,"order provenance")
    for k,(row,order) in enumerate(zip(rows,orders(),strict=True)):
        check(row==assemble(g,k,order,row["efforts"],row["roles"]),"order row "+str(k))
    return rows


def summarize(rows,groups):
    permutations=[r for r in rows if r["kind"]=="permutation"]
    if not permutations:return {}
    out={"samples":len(permutations),"seed":SEED}
    for k in ("solved","nano","low","medium","high","tests"):
        x=sorted(r[k] for r in permutations)
        n=len(x)
        out[k]=dict(min=x[0],p05=x[(n-1)//20],median=(x[(n-1)//2]+x[n//2])/2,
                    p95=x[(n-1)*19//20],max=x[-1])
    for a in ("medium","session"):
        reference={k:sum(c[k] for c in groups[a].values()) for k in ("solved","nano")}
        out[a+"_meets"]=sum(r["solved"]>=reference["solved"] and r["nano"]<reference["nano"] for r in permutations)
    return out


if __name__=="__main__":
    from . import metrics
    g,_=metrics.history()
    p=metrics.audit.CACHE
    if "--verify" not in sys.argv:simulate(g,p)
    print(summarize(load(g,p/"order-replay.json"),g))
