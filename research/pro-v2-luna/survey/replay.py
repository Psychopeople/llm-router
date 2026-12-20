"""Reconstruct native choices on the original host with paid and Jev transports disabled."""
import gzip
import hashlib
import json
import os
from pathlib import Path
from .submissions import submitted
import sys

def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()

def run_remote():
    os.environ.update(LITELLM_LOCAL_MODEL_COST_MAP="True")
    import routing as rt
    if Path("review-39").exists():
        import vela_extra
        vela_extra.inspect_archive(Path("review-39/not-sent"),Path("review-39/not-sent.log"))
        vela_extra.install(rt)
    from plan import ARMS
    import importlib.metadata
    if importlib.metadata.version("litellm")!="1.113.2":
        raise ValueError("LiteLLM deployment")
    def frozen(port,path,data,*args,**kwargs):
        if path!="/decide" or port!=28709 or data["id"]!=key: raise RuntimeError("offline only")
        return chosen["judge"]
    def catalog(text,request):
        # The upstream text was retained only as a hash. Reconstruct the input,
        # and check the selection from the already parsed thinking label.
        rec=chosen["catalog_receipt"]
        data=dict(model="none",messages=rt.cw.catalog(text),max_completion_tokens=512,stream=False)
        if request!=key or rec["input_hash"]!=rt.judge.fingerprint(data) or rec["state_hash"]!=rt.judge.fingerprint(text):
            raise ValueError("wrong catalog context")
        if chosen["reason"]=="invalid_catalog":
            answer=dict(effort="medium",reason="invalid_catalog")
        else:
            answer=rt.cw.parse(json.dumps(dict(provider="openai",model="gpt-6-luna",thinking=chosen["thinking"])))
        return dict(**answer,catalog_receipt=rec)
    rt.post=frozen
    rt.catalog=catalog
    result={}
    for arm in ARMS:
        for source in sorted(Path("runs",arm).glob("*/generated.json")):
            d=source.parent
            row=submitted(source)
            msgs=json.loads((d/"traj.json").read_bytes())["messages"]
            def read(k):
                return [json.loads(x) for x in (d/(k+".jsonl")).read_bytes().splitlines()]
            choices,attempts=read("choices"),read("attempts")
            ids=[]
            lease=json.loads(Path(str(row["index"])+".lease").read_bytes()) if arm=="adaptive" else None
            router=rt.Survey(arm,lease)
            previous={}
            try:
                positions=[j for j,m in enumerate(msgs) if m.get("extra",{}).get("calibration_id")]
                if attempts[-1]["outcome"]=="error":
                    # The provider returned no assistant message. Rebuild the
                    # final decision from the prefix before the exit record.
                    if msgs[-1]["role"]!="exit" or row["unpriced"]!=[attempts[-1]["calibration_id"]]:
                        raise ValueError("unbound final error")
                    positions.append(len(msgs)-1)
                for chosen,a,j in zip(choices,attempts,positions,strict=True):
                    key=chosen["calibration_id"]
                    observed=(row["unpriced"][0] if msgs[j]["role"]=="exit" else msgs[j]["extra"]["calibration_id"])
                    if not (key==a["calibration_id"]==observed):
                        raise ValueError((arm,row["index"],key,"position"))
                    new=router.decide(msgs[:j],previous,key)
                    omit={"step","attempt","outcome","policy","session","calibration_id","latency_us"}
                    got={k:v for k,v in new.items() if k not in omit}
                    wanted={k:v for k,v in chosen.items() if k not in omit}
                    if got!=wanted:
                        raise ValueError((arm,row["index"],key,"mismatch",
                                          [k for k in set(got)|set(wanted) if got.get(k)!=wanted.get(k)]))
                    previous=a
                    ids.append(key)
            finally:
                router.close()
            if ids!=row["ids"]: raise ValueError("request sequence")
            result[row["session"]]=dict(index=row["index"],arm=arm,calls=len(ids),
                evidence=digest([row,choices,attempts]),trace_sha256=hashlib.sha256((d/"traj.json").read_bytes()).hexdigest())
    sys.stdout.buffer.write(gzip.compress(json.dumps(result).encode()))

def local():
    import concurrent.futures as cf
    from .fleet import CACHE, remote, PY, RUN, WORKERS
    from .submissions import remote_source
    program=remote_source(__file__).encode()
    def collect(i):
        data=remote(i,f"cd {RUN}; nice -n 15 timeout --kill-after=20s 900s {PY[i]} -B -",program)
        rows=json.loads(gzip.decompress(data))
        path=CACHE/f"replay-{i}.json"
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows,sort_keys=True))
        tmp.replace(path)
        print(i,"replayed",len(rows),sum(row["calls"] for row in rows.values()),flush=True)
    with cf.ThreadPoolExecutor(4) as pool:
        list(pool.map(collect,list(map(int,sys.argv[1:])) or WORKERS))

if __name__=="__main__":
    if __package__: local()
    else: run_remote()
