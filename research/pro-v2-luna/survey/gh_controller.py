"""Offline, causal pairing of native AWF table ranks and its routing controller.

The JS side sees one opening at a time, then the selected historical arm's
observation only. No future results, model credentials, or live solver calls.
"""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from unittest.mock import patch

from . import gh_luna, gh_runtime, gh_native as gh
from .gh_pipeline_build import workspace, require
from .native_stream import Pipe

MODES=("aliases_fixed","aliases_ranked","aliases_cold","model_fixed","model_ranked","model_cold")
FIXED=("medium","low","high")
ENTRY=Path(__file__).with_suffix(".cjs")


def project(offers,seq):
    chosen=[r for r in offers if r["origin"]=="table"]
    table={r["index"]:r for r in chosen}
    require([r["sequence"] for r in seq]==list(range(1,51)) and
            len(chosen)==len(table)==50 and set(table)=={s["index"] for s in seq}==set(range(50)),
            "incomplete AWF schedule or catalogue")
    cases=[table[s["index"]] for s in seq]
    sources=gh_luna.resolve([v["opening_sha256"] for v in cases])
    ranked=gh_luna.batch(sources)
    entries=[]
    for step,item,(opening,sig),native in zip(seq,cases,sources,ranked,strict=True):
        interest=gh._query(opening,sig)["text"]
        require(item["strict"]==native["effort"] and item["label"]==native["label"]
                and item["opening_sha256"]==native["opening_sha256"],"rank, label or opening")
        rank=[v.rsplit(":",1)[1] for v in native["ranked"]]
        entries.append(dict(op="decide",sequence=step["sequence"],index=step["index"],
                            issue=interest,issueHash=sha256(interest.encode()).hexdigest(),
                            rank=rank,label=native["label"],block=None))
    return entries


@contextmanager
def channel(root,mode):
    require(mode in MODES,"unrecognized input")
    args=[str(gh_runtime.node()),str(ENTRY),str(root),str(gh.root()),mode]
    # This CLI is isolated and serial. No caller-defined Node loader, provider
    # credentials or router settings are inherited by the child.
    env={k:v for k,v in os.environ.items() if k.upper() in {"SYSTEMROOT","TEMP","TMP","WINDIR","LANG"}}
    with patch.dict(os.environ,env,clear=True):
        child=Pipe(args)
    def exchange(doc):
        raw=json.dumps(doc,allow_nan=False,separators=(",",":")).encode()
        try:
            return json.loads(child.ask(raw,30))
        except Exception as exc:
            raise ValueError(f"AWF {mode} {doc['op']} #{doc['sequence']} rejected") from exc
    try:
        yield exchange
    finally:
        child.close()


def play(entries,mode,cells,ask):
    history=[]
    tests=0
    for n,entry in enumerate(entries,1):
        i=entry["index"]
        require(entry["sequence"]==n and entry["block"] is None,"expected one unblocked historical case")
        result=ask(entry)
        rank=list(FIXED) if mode.endswith("_fixed") else entry["rank"]
        require((result["sequence"],result["index"])==(n,i) and result["tests"]==tests and
                result["guard_order"]=="|".join(rank) and result["ordinary"]==rank[0] and
                result["effort"] in FIXED and result["role"] in {"test","serve"} and
                re.fullmatch("[0-9a-f]{64}",result["receipt_sha256"]),"unbound controller selection")
        tests+=result["role"]=="test"
        effort=result["effort"]
        # Lookup happens only after the immutable upstream selection is returned.
        sample=cells[effort][i]
        require(not sample.get("unknown") and not sample.get("unpriced") and sample["nano"]>0
                and sample["solved"] in (0,1),"incomplete historical feedback")
        bill=dict(solved=int(sample["solved"]),nano=int(sample["nano"]))
        ack=ask(dict(op="feedback",sequence=n,index=i,effort=effort,**bill))
        require(ack=={"confirmed":n},"unbound feedback")
        history.append(dict(mode=mode,label=entry["label"],issue_sha256=entry["issueHash"],
                            table_order="|".join(entry["rank"]),**result,**bill))
    return history


def replay(offers,seq,cells,original):
    entries=project(offers,seq)
    rows=[]
    with workspace() as root:
        for mode in MODES:
            with channel(root,mode) as ask:
                rows.extend(play(entries,mode,cells,ask))
    validate(rows,seq,cells,original)
    return rows


def validate(rows,seq,cells,original):
    require(len(original)==len(seq)==50 and len(rows)==len(MODES)*len(seq),"coverage")
    for j,mode in enumerate(MODES):
        group=rows[j*50:(j+1)*50]
        source={"aliases_fixed":"aliased","model_fixed":"same_model"}.get(mode)
        tests=0
        for n,(r,ref,s) in enumerate(zip(group,original,seq,strict=True)):
            i=s["index"]
            require((r["mode"],r["index"],r["sequence"])==(mode,i,n+1) and
                    r["tests"]==tests and r["effort"] in FIXED and r["role"] in ("test","serve"),
                    mode+" selector order")
            tests+=r["role"]=="test"
            require(tests<=20 and r["table_order"].split("|")==rows[n]["table_order"].split("|")
                    and sorted(r["table_order"].split("|"))==sorted(FIXED)
                    and r["issue_sha256"]==rows[n]["issue_sha256"] and r["label"]==rows[n]["label"],
                    mode+" input, rank or exploration limit")
            if source:
                require(all(r[k]==ref[source+suffix] for k,suffix in
                            (("effort",""),("role","_role"),("reason","_reason"))),
                        mode+" full controller changed the reference path")
            expected=cells[r["effort"]][i]
            require(r["nano"]==expected["nano"] and r["solved"]==expected["solved"],
                    "different historical observation")


def stats(rows):
    result={}
    for mode in MODES:
        data=[r for r in rows if r["mode"]==mode]
        ref=rows[:len(data)]
        result[mode]=dict(n=len(data),solved=sum(v["solved"] for v in data),
                          nano=sum(v["nano"] for v in data),tests=sum(v["role"]=="test" for v in data),
                          from_table=sum(v["effort"]!=v["table_order"].split("|")[0] for v in data),
                          from_reference=sum(v["effort"]!=q["effort"] for v,q in zip(data,ref,strict=True)),
                          **{e:sum(v["effort"]==e for v in data) for e in FIXED})
    return result


if __name__=="__main__":
    from . import audit,metrics,native_paths,gh_defaults
    d=audit.load()
    events=audit.generation_events(d)
    seq=metrics.workflow(d[0]["adaptive"])
    offers=native_paths.pool(events,json.loads((audit.PRO/"cases.json").read_bytes()))
    fixed,_=metrics.history()
    controls=gh_defaults.replay(seq,fixed)
    output=replay(offers,seq,fixed,controls)
    for key,val in stats(output).items():
        print(key,val)
