"""Exercise two native gh-aw entry paths hidden by the single-model adapters.

No changes to the deployed driver, the benchmark or its outcomes. Go receives
no classification at all. JS runs a separate one-base-model decision history.
"""
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import gh_native as gh, gh_luna, gh_runtime
from audit_tests import check


def plain_table(offers):
    """Cross the original and projected candidate pools with two authored messages."""
    selected=sorted((r for r in offers if r["origin"]=="table"),key=lambda r:r["index"])
    if not selected:return []
    source=gh_luna.resolve([v["opening_sha256"] for v in selected])
    queries=[]
    for opening,signal in source:
        queries.extend([{"text":gh._query(opening,signal)["text"]},{"text":opening}])
    answers=gh_luna._run(queries,defaults=True)
    check(len(answers)==4*len(selected),"missing native heuristic responses")
    table=json.loads((gh.root()/"cost-balanced.json").read_bytes())
    cells={k:s["choices"] for s in table["rankings"] for k in s["applies_to"]}
    results=[]
    for pos,v in enumerate(selected):
        for j,k in enumerate(("issue","full")):
            for m,pool in enumerate(("projected","luna")):
                response=answers[pos*4+j*2+m]
                label=response["label"]
                check(response["all_openai"]==(m==0) and response["mask"]==7 and
                      label.endswith("/unknown") and label in cells,"heuristic label/pool")
                prefix="openai/" if not m else gh_luna.LUNA+":"
                allowed=[p for p in cells[label] if p.startswith(prefix) and p.rsplit(":",1)[1] in gh.LEVELS]
                base=v["actual"] if not m else v["strict"]
                before=v["projection_source"] if not m else gh_luna.LUNA+":"+base
                check(response["ranked"]==allowed and response["source_pair"]==allowed[0] and
                      response["effort"]==allowed[0].rsplit(":",1)[1] and
                      response["position"]==cells[label].index(allowed[0]),"unclassified rank drift")
                if k=="issue":
                    check(label.rsplit("/",1)[0]==v["label"].rsplit("/",1)[0],"unexpected issue labels")
                text=queries[2*pos+j]["text"]
                results.append(dict(index=v["index"],opening_sha256=v["opening_sha256"],
                                    text_sha256=sha256(text.encode()).hexdigest(),input=k,pool=pool,
                                    with_difficulty=v["label"],native_label=label,prior_pair=before,
                                    native_pair=allowed[0],prior=base,native=response["effort"],
                                    changed=int(response["effort"]!=base)))
    return results


def pool_summary(rows):
    result={}
    for p in ("projected","luna"):
        group=[r for r in rows if r["pool"]==p]
        by={k:{r["index"]:r for r in group if r["input"]==k} for k in ("issue","full")}
        a,b=by["issue"],by["full"]
        check(len(group)==2*len(a) and a.keys()==b.keys(),"heuristic pool coverage")
        for i,v in a.items():
            check(v["prior"]==b[i]["prior"] and v["opening_sha256"]==b[i]["opening_sha256"]==b[i]["text_sha256"],
                  "unmatched authored message")
        result[p]=dict(n=len(a),difficulty=sum(v["changed"] for v in a.values()),
                       full=sum(v["changed"] for v in b.values()),
                       text=sum(a[i]["native"]!=b[i]["native"] for i in a),
                       text_labels=sum(a[i]["native_label"]!=b[i]["native_label"] for i in a),
                       issue_effort=dict(Counter(r["native"] for r in a.values())),
                       full_effort=dict(Counter(r["native"] for r in b.values())))
    return result


@contextmanager
def single_model():
    """Exchange only the logical model identifier. No edits to upstream JavaScript."""
    root=gh.root()
    gh.verify(root,gh.JS)
    pins=json.loads((gh.HERE/"versions.json").read_bytes())["files"]
    body=(gh.HERE/"gh_driver.cjs").read_bytes().replace(b"\r\n",b"\n")
    rule=b"const alias = t => 'openai/luna-' + t + '@' + t;"
    check(sha256(body).hexdigest()==pins["gh_driver.cjs"] and body.count(rule)==1,"unrecognized alias adapter")
    plain=b"const alias = t => 'openai/gpt-6-luna@' + t;"
    with TemporaryDirectory(prefix="awf-base-") as tmp:
        path=Path(tmp)/"entry.cjs"
        path.write_bytes(body.replace(rule,plain))
        args=[gh_runtime.node(),path,root]
        yield lambda histories:gh._call(args,histories)


def replay(seq,fixed):
    # A second policy cannot be credited with another policy's outcomes after
    # divergence. Select on separate fixed-arm histories in the real task order.
    if not seq:return []
    check([v["sequence"] for v in seq]==list(range(1,len(seq)+1))
          and len({v["index"] for v in seq})==len(seq),"workflow order")
    streams=[[],[]]
    rows=[]
    with single_model() as native:
        for step in seq:
            p=step["sequence"]
            idx=step["index"]
            a,=gh_runtime.decisions([streams[0]])
            b,=native([streams[1]])
            row=dict(sequence=p,index=idx)
            for name,response,history in (("aliased",a,streams[0]),("same_model",b,streams[1])):
                e=response["effort"]
                check(e in gh.LEVELS and response["role"] in ("serve","test"),"unexpected history response")
                cell=fixed[e][idx]
                check("solved" in cell and cell["solved"] in (0,1) and cell["nano"]>0 and
                      not cell.get("unknown",0) and not cell.get("unpriced",0),"incomplete historical cell")
                history.append(dict(effort=e,solved=int(cell["solved"]),usd=cell["nano"]/1e9))
                row.update({name:e,name+"_role":response["role"],name+"_reason":response["reason"],
                            name+"_solved":cell["solved"],name+"_nano":cell["nano"]})
            rows.append(row)
    return rows


def identity_summary(rows):
    result={"n":len(rows),"different":sum(r["aliased"]!=r["same_model"] for r in rows),
            "first":next((r["sequence"] for r in rows if r["aliased"]!=r["same_model"]),None)}
    for k in ("aliased","same_model"):
        result[k]=dict(efforts=dict(Counter(r[k] for r in rows)),tests=sum(r[k+"_role"]=="test" for r in rows),
                       solved=sum(r[k+"_solved"] for r in rows),nano=sum(r[k+"_nano"] for r in rows))
    return result
