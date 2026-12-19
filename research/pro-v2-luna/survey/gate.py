"""Offline sensitivity check with the actual Open-Jev formatter and CodeWhale executable."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

def probe():
    root=Path("/root/workspace/open-jev-bf16/open-jev")
    sys.path.insert(0,str(root))
    from jev.api import format_response
    pins={f.name:sha256(f.read_bytes()).hexdigest() for f in (
        root/"jev/api.py",root/"jev/metrics.py",Path("cw-native"))}
    record=[dict(id="tier",kind="choice",answer_keys=["fast","strong"])]
    ordinary=[i/10000 for i in range(10001)]
    near=[i/1_000_000 for i in range(749900,750101)]
    tally={}
    examples=[]
    for label,ps in [("open_jev",ordinary),("near_boundary",near),("independent_confidence_control",ordinary)]:
        items=[]
        for p in ps:
            f=format_response(record,[[1-p,p]])
            a=f["answers"]["tier"]
            assert abs(a["confidence"]-abs(2*p-1))<=1e-10
            if label=="independent_confidence_control":a["confidence"]=.9
            items.append(json.dumps(dict(op="select",saving=True,response=f)))
        result=subprocess.run(["./cw-native"],input=("\n".join(items)+"\n").encode(),capture_output=True,check=True)
        out=[json.loads(s)["result"] for s in result.stdout.splitlines()]
        count=0
        for p,v in zip(ps,out,strict=True):
            d=v["decision"]
            count+=bool(d.get("cost_saving_kept_fast"))
            if label=="near_boundary" and p in (.749949,.749950,.749974,.749975,.75):
                examples.append(dict(strong_prob=p,confidence_bp=d["confidence_bp"],strong_bp=d["probabilities_bp"]["strong"],
                                      accepted=v["tier"] is not None,gated=bool(d.get("cost_saving_kept_fast"))))
        tally[label]=dict(points=len(ps),gated=count)
        assert count==(2499 if label=="independent_confidence_control" else 0)
    return dict(sha256=pins,sweep=tally,edge=examples)

def run():
    from .fleet import remote,RUN
    from .audit import PINS
    path=Path(__file__)
    result=json.loads(remote(3,"cd "+RUN+";nice -n 17 /root/workspace/open-jev-bf16/env/bin/python -B -",path.read_bytes()))
    assert result["sha256"]["api.py"]==PINS["jev"]["hashes"]["open-jev/jev/api.py"]
    assert result["sha256"]["cw-native"]==PINS["files"]["cw-native"]
    assert result["sha256"]["metrics.py"]=="cb460c78b877a24708a0a8f8ca6b51f9602491f6ea24cd14e9a828c03d92f78b"
    path.with_suffix(".json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf8")
    print(result["sweep"],result["edge"])

if __name__=="__main__":
    if __package__:run()
    else:print(json.dumps(probe()))
