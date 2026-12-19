"""Same-state diagnostic. Run both original Rust paths on each saved Jev response."""
from collections import Counter
import json
import subprocess

from . import cw_native
from audit_tests import check

def replay(events):
    src=[]
    inputs=[]
    for e in events:
        if e["arm"] not in ("dual","saving") or not e["judge"]:continue
        chosen=e["choice"]
        saved=chosen["judge"]
        questions={}
        for q,scores in saved["scores"].items():
            a=saved["answers"][q]
            questions[q]=dict(type="choice",choice=a["choice"],probabilities=scores,
                              confidence=a["confidence"],abstained=a.get("abstained",False))
        for saving in (False,True):
            inputs.append(json.dumps(dict(op="select",saving=saving,response=dict(answers=questions)),allow_nan=False))
        src.append(e)
    if not src:return []
    p=subprocess.run([str(cw_native.binary())],input=("\n".join(inputs)+"\n").encode(),timeout=100,
                     capture_output=True,check=True)
    lines=p.stdout.splitlines()
    check(len(lines)==2*len(src),"Jev 交叉核验缺少结果")
    rows=[]
    for j,e in enumerate(src):
        a,b=(json.loads(v)["result"] for v in lines[2*j:2*j+2])
        actual=e["choice"]
        def effort(r,backup):
            tier=r["tier"] or backup
            thinking=r["decision"].get("thinking",r["default_thinking"])
            return cw_native.JOINT[tier][thinking]
        dual=effort(a,"strong")
        saving=effort(b,"fast")
        gate=bool(b["decision"].get("cost_saving_kept_fast"))
        fallback=a["tier"] is None
        reason="no_change" if dual==saving else "fallback" if fallback else "gate" if gate else "unexplained"
        check((dual if e["arm"]=="dual" else saving)==actual["effort"] and
              fallback==(b["tier"] is None)==(not actual["tier_accepted"]) and reason!="unexplained",
              f'{e["arm"]} #{e["index"]} {e["key"]} 双路径回放不符')
        rows.append(dict(arm=e["arm"],index=e["index"],id=e["key"],tier=actual["tier"],
            confidence_bp=actual["tier_confidence_bp"],strong_bp=actual["tier_bp"]["strong"],dual=dual,saving=saving,
            accepted=int(not fallback),gate=int(gate),difference=reason))
    return rows

def summary(rows):
    out={}
    for arm in ("dual","saving"):
        group=[v for v in rows if v["arm"]==arm]
        counts=Counter(v["difference"] for v in group)
        out[arm]=dict(requests=len(group),same=counts["no_change"],by_fallback=counts["fallback"],
                      by_gate=counts["gate"],gated=sum(x["gate"] for x in group))
    return out
