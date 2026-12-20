"""Offline, paired Switchyard counterfactual. Never query a model.

For every real stage decision, repeat the native prefix evaluation with the
visible tool text intact, but without the execution-status header. This tests
the contribution of translating the mini return code for libsy, not pass rate.
"""
from copy import deepcopy
import gzip
from hashlib import sha256
import json
from pathlib import Path
from .submissions import submitted
import sys


def projected(history):
    # Match the pinned Rust normalizer on fields seen in SWE. No tool ID,
    # role, assistant text or invocation is edited. The raw trace is immutable.
    out=[]
    status=[]
    for msg in history:
        if msg["role"]!="tool":
            out.append(msg)
            continue
        doc=msg["content"]
        if isinstance(doc,str):
            try:doc=json.loads(doc)
            except ValueError:doc={}
        if not isinstance(doc,dict):doc={}
        code=doc.get("returncode")
        if type(code) is not int:code=msg.get("extra",{}).get("returncode")
        if type(code) is not int:
            out.append(msg)
            continue
        if isinstance(doc.get("output"),str):
            body=doc["output"]
        elif "output_head" in doc or "output_tail" in doc:
            body=(doc.get("output_head") or "")+"\n"+(doc.get("output_tail") or "")+"\n"
        else:
            body=msg["content"]
        # A second nested status object would be normalized again in libsy.
        # Reject ambiguity rather than silently treating this case as masked.
        try:parsed=json.loads(body)
        except ValueError:parsed=None
        if isinstance(parsed,dict) and type(parsed.get("returncode")) is int:
            raise ValueError("nested tool status")
        row=deepcopy(msg)
        row["content"]=body
        row.get("extra",{}).pop("returncode",None)
        out.append(row)
        status.append(code)
    return out,status


def remote_rows():
    from native_adapters import libsy
    records=[]
    for source in sorted(Path("runs/stage").glob("*/generated.json")):
        d=source.parent
        row=submitted(source)
        raw=(d/"traj.json").read_bytes()
        trace=sha256(raw).hexdigest()
        msgs=json.loads(raw)["messages"]
        choices=[json.loads(line) for line in (d/"choices.jsonl").read_bytes().splitlines()]
        positions=[i for i,m in enumerate(msgs) if m.get("extra",{}).get("calibration_id")]
        if [c["calibration_id"] for c in choices]!=row["ids"]:
            raise ValueError("stage submission request order")
        for c,j in zip(choices,positions,strict=True):
            key=c["calibration_id"]
            if row["session"]!=c["session"] or msgs[j]["extra"]["calibration_id"]!=key:
                raise ValueError("step binding")
            if c["evidence"]["kind"]=="retry":continue
            original=libsy(msgs[:j],"stage")
            if any(c[k]!=v for k,v in original.items()):raise ValueError("original stage mismatch "+key)
            plain,codes=projected(msgs[:j])
            result=libsy(plain,"stage")
            if not codes and original!=result:raise ValueError("unexpected change without any status")
            calls=c["evidence"]["calls"]
            o,z=original["diagnostics"],result["diagnostics"]
            records.append(dict(request_id=key,session=row["session"],index=row["index"],step=c["step"],
                  attempt=c["attempt"],trace_sha256=trace,input_sha256=c["input_sha256"],
                  current_tools=len(calls),current_nonzero=sum(a.get("returncode") not in (0,None) for a in calls),
                  prefix_tools=len(codes),prefix_nonzero=sum(n!=0 for n in codes),
                  effort=original["effort"],plain_effort=result["effort"],
                  reason=original["reason"],plain_reason=result["reason"],
                  severity=o["severity"],plain_severity=z["severity"],
                  score=o["signed_score"],plain_score=z["signed_score"],
                  severity_changed=int(o["severity"]!=z["severity"]),score_changed=int(o["signed_score"]!=z["signed_score"]),
                  effort_changed=int(original["effort"]!=result["effort"])))
    return records


def validate(rows,events,traces,final):
    need={e["key"]:e for e in events if e["arm"]=="stage" and e["choice"]["evidence"]["kind"]!="retry"}
    keys={r["request_id"] for r in rows}
    if len(keys)!=len(rows) or final and keys!=set(need):raise ValueError("incomplete or duplicate stage proofs")
    kept=[]
    for r in rows:
        e=need.get(r["request_id"])
        if e is None:continue
        c=e["choice"]
        diag=c["diagnostics"]
        if not (all(r[k]==e[k] for k in ("index","step","attempt","effort")) and
                r["input_sha256"]==c["input_sha256"] and r["session"]==c["session"] and
                r["reason"]==c["reason"] and r["score"]==diag["signed_score"] and r["severity"]==diag["severity"] and
                r["current_tools"]==len(c["evidence"]["calls"]) and
                r["current_nonzero"]==sum(a.get("returncode") not in (0,None) for a in c["evidence"]["calls"]) and
                r["plain_effort"] in ("low","medium","high") and
                all(r[k+"_changed"]==int(r[k]!=r["plain_"+k]) for k in ("score","severity","effort")) and
                (not final or r["trace_sha256"]==traces.get(r["session"]))):
            raise ValueError("stage evidence mismatch "+e["key"])
        kept.append(r)
    return sorted(kept,key=lambda r:(r["index"],r["step"],r["attempt"]))


def stats(rows):
    tool=[r for r in rows if r["current_tools"]]
    changed=[r for r in tool if r["effort_changed"]]
    ranking=("low","medium","high")
    return dict(checked=len(rows),batches=len(tool),multiple=sum(r["current_tools"]>1 for r in tool),
        nonzero=sum(r["current_nonzero"]>0 for r in tool),severity=sum(r["severity_changed"] for r in tool),
        score=sum(r["score_changed"] for r in tool),different=len(changed),cases=len({r["index"] for r in changed}),
        higher=sum(ranking.index(r["effort"])>ranking.index(r["plain_effort"]) for r in changed))


def collect(nodes):
    from .fleet import remote,RUN,PY,CACHE
    from .plan import WORKERS
    for node in nodes or WORKERS:
        from .submissions import remote_source
        data=remote(node,f"cd {RUN};nice -n 17 timeout --kill-after=20s 900s {PY[node]} -B -",
                    remote_source(__file__).encode())
        rows=json.loads(gzip.decompress(data))
        dst=CACHE/f"stage-{node}.json"
        tmp=dst.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows,sort_keys=True))
        tmp.replace(dst)
        print(node,stats(rows),flush=True)


if __name__=="__main__":
    if __package__:collect(list(map(int,sys.argv[1:])))
    else:sys.stdout.buffer.write(gzip.compress(json.dumps(remote_rows()).encode()))
