"""Independent source-level validation starting at raw local Open-Jev logits.

Never sends a model request. Decision context contains only recorded scores,
hashes and the selector's choice. This does not reconstruct the original text.
"""
import base64
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import zlib

PAYLOAD = None
SYNTHETIC = "Check the shape of the router question without requesting inference."


def require(ok,msg):
    if not ok:
        raise ValueError(msg)


def fingerprint(v):
    return sha256(json.dumps(v,separators=(",",":")).encode()).hexdigest()


def decision(row):
    skip={"calibration_id","outcome","policy","judge","upstream"}
    return {k:v for k,v in row["choice"].items() if k not in skip}


def calibration_digest(key, rec):
    return fingerprint(dict(id=key,questions=rec["question_hash"],scores=rec["scores"],answers=rec["answers"]))


def validate_selection(row, selected):
    a=row["arm"]
    chosen=decision(row)
    selected={k:v for k,v in selected.items() if k!="judge"}
    require(selected and "effort" in selected and "reason" in selected and
            chosen==selected,"selector differs "+a+" "+row["key"])
    return fingerprint(dict(id=row["key"],arm=a,selection=chosen))


def select(rows):
    # Run in a separate worker process with no solver import or real client.
    os.environ.update(LITELLM_LOCAL_MODEL_COST_MAP="True")
    import routing as rt
    def deny(*args,**kwargs):
        raise RuntimeError("unexpected online request")
    rt.post=deny
    lite=rt.upstream.Complexity()
    contexts=[dict(role="system",content="local check"),dict(role="user",content=SYNTHETIC)]
    bank={}
    digests={}
    for row in rows:
        arm=row["arm"]
        rec=row["choice"]["judge"]
        key=row["key"]
        def saved(q):
            require(fingerprint(q)==rec["question_hash"],"changed original question "+key)
            require(bank.setdefault(arm,q)==q,"multiple question contracts")
            return rec
        if arm=="classifier":
            chosen=rt.upstream.libsy(contexts,arm,lambda req:saved(req["questions"]))
            # Only validate the selected model and source. Diagnostics about
            # input length depend on the original, unavailable message text.
            chosen={k:chosen[k] for k in ("target","effort","reason")}
        elif arm in ("dual","saving"):
            chosen=rt.cw_decision(saved(rt.cw.questions()),arm=="saving")
        elif arm=="complexity":
            chosen=lite.decide(SYNTHETIC,lambda text,q:saved(q))
        else:
            raise ValueError("unsupported local classifier")
        require(key not in digests,"duplicate selection")
        digests[key]=validate_selection(row,chosen)
    return dict(bank=bank,selected=digests)


def calibrated(row, questions, compile_request, format_response, torch, temperature):
    old=row["choice"]["judge"]
    key=row["key"]
    require(fingerprint(questions)==old["question_hash"] and key==old["id"] and row["arm"]==old["arm"],"identity "+key)
    records=compile_request(SYNTHETIC,questions)
    scores={}
    for r in records:
        logits=torch.tensor(old["logits"][r["id"]],dtype=torch.float32)
        values=torch.softmax(logits/temperature,0).tolist()
        scores[r["id"]]=dict(zip(r["answer_keys"],values,strict=True))
    result=format_response(records,[list(scores[r["id"]].values()) for r in records])["answers"]
    require(old["scores"]==scores and old["answers"]==result,"Open-Jev calibration differs "+key)
    return fingerprint(dict(id=key,questions=old["question_hash"],scores=scores,answers=result))


def calibrate(bundle):
    root=Path("/root/workspace/open-jev-bf16")
    pins=json.loads(Path("judge-pins.json").read_bytes())
    require(pins==bundle["pins"],"wrong judge metadata")
    for rel in ("open-jev/jev/api.py","data/jev/package/checkpoint/temperature.json"):
        require(sha256((root/rel).read_bytes()).hexdigest()==pins["hashes"][rel],"wrong source "+rel)
    sys.path.insert(0,str(root/"open-jev"))
    import torch
    torch.set_num_threads(1)
    require(str(torch.__version__)==pins["torch"],"torch version")
    from jev.api import compile_request,format_response
    result={}
    for row in bundle["rows"]:
        key=row["key"]
        require(key not in result and json.loads((Path("scores")/(key+".json")).read_bytes())==row["choice"]["judge"],
                "missing or duplicate original score "+key)
        result[key]=calibrated(row,bundle["bank"][row["arm"]],compile_request,format_response,torch,pins["temperature"])
    return result


def pack_rows(events):
    omit={"session","step","attempt","input_sha256","state_sha256","opening_sha256","evidence","latency_us"}
    rows=[]
    for e in events:
        if "judge" not in e["choice"]:continue
        c={k:v for k,v in e["choice"].items() if k not in omit}
        rows.append(dict(arm=e["arm"],key=e["key"],index=e["index"],choice=c))
    return rows


def validate(proof, events, final):
    rows=pack_rows(events)
    if final:require(len(rows)==len(proof),"incomplete decision proof")
    by_id={v["request_id"]:v for v in proof}
    require(len(by_id)==len(proof),"duplicate evidence")
    selected=[]
    for r in rows:
        p=by_id.get(r["key"])
        if p is None and not final:continue
        require(p and r["arm"]==p["arm"] and p["index"]==r["index"] and p["input"]==fingerprint(r)
                and p["calibration"]==calibration_digest(r["key"],r["choice"]["judge"])
                and p["decision"]==validate_selection(r,decision(r)),"decision evidence mismatch "+r["key"])
        selected.append(p)
    return selected


def local(node,submitted_only=False):
    from .fleet import remote,RUN,PY,CACHE
    from . import audit
    require(node in (0,1,2,4),"expected worker")
    m=audit.load()
    if submitted_only:
        events=audit.generation_events(m)
    else:
        _,events,_=audit.audit(m)
    rows=pack_rows(events)
    require(rows,"empty selection")
    def invoke(n,mode,packet):
        python=PY[n] if n!=3 else "/root/workspace/open-jev-bf16/env/bin/python"
        enc=base64.b64encode(zlib.compress(json.dumps(packet).encode(),3))
        src=Path(__file__).read_bytes()
        require(src.count(b"PAYLOAD = "+b"None")==1,"program")
        src=src.replace(b"PAYLOAD = "+b"None",b"PAYLOAD = "+repr(enc).encode(),1)
        raw=remote(n,f"cd {RUN};nice -n 17 {python} -B - {mode}",src)
        return json.loads(zlib.decompress(raw))
    a=invoke(node,"select",rows)
    b=invoke(3,"calibrate",dict(pins=m[3]["pins"],bank=a["bank"],rows=rows))
    out=[dict(arm=r["arm"],index=r["index"],request_id=r["key"],input=fingerprint(r),
              decision=a["selected"][r["key"]],calibration=b[r["key"]]) for r in rows]
    require(len(out)==len(a["selected"])==len(b),"count mismatch")
    validate(out,events,True)
    dst=CACHE/"decision-check.json"
    tmp=dst.with_suffix(".tmp")
    tmp.write_text(json.dumps(out))
    tmp.replace(dst)
    print("PASS original Open-Jev calibration and source selection",len(out),dict(Counter(r["arm"] for r in out)))


if __name__=="__main__":
    if __package__:
        import argparse
        parser=argparse.ArgumentParser()
        parser.add_argument("node",nargs="?",type=int,default=1)
        parser.add_argument("--submissions",action="store_true",
                            help="Check all generation receipts while the independent verifier is running")
        args=parser.parse_args()
        local(args.node,args.submissions)
    else:
        bundle=json.loads(zlib.decompress(base64.b64decode(PAYLOAD)))
        fn={"select":select,"calibrate":calibrate}[sys.argv[1]]
        sys.stdout.buffer.write(zlib.compress(json.dumps(fn(bundle)).encode()))
