"""Separate the earlier wiring checks from all scored native episodes."""
from collections import Counter
import csv
import gzip
import json
from pathlib import Path
from dynamic.audit import bill, unique_id
from dynamic.fleet import remote
from .plan import RUN

HERE=Path(__file__).resolve().parent
ORIGINAL=HERE.parent/"local"/"survey05"
# Replay only visible prefixes, never an evaluation log. Neither policy calls an API.
REPLAY="""
from pathlib import Path
import routing, json
result={}
for d in Path('../survey05/runs').glob('*/*'):
 if not d.is_dir():continue
 arm=d.parent.name
 assert arm in ('mom','stage')
 messages=json.loads((d/'traj.json').read_bytes())['messages']
 choices=[json.loads(s) for s in (d/'choices.jsonl').read_bytes().splitlines()]
 router=routing.Survey(arm)
 prev={}
 for c,m in zip(choices,[j for j,x in enumerate(messages) if x.get('extra',{}).get('calibration_id')],strict=True):
  k=c['calibration_id']
  assert messages[m]['extra']['calibration_id']==k and k not in result
  result[k]=router.decide(messages[:m],prev,k)['effort']
print(json.dumps(result))
"""

def snapshot(i):
    return json.loads(gzip.decompress((ORIGINAL/f"{i}.json.gz").read_bytes()))

def collect():
    fleet=snapshot(0)
    q=unique_id(fleet["routing"],"calibration_id")
    w=unique_id(fleet["wire"],"id")
    for i in (0,2):
        prod=json.loads(remote(i,"cd "+RUN+";python3 -B -", REPLAY.encode()))
        for arm,group in sorted(snapshot(i)["exported"].items()):
            for task,v in group.items():
                counts=Counter()
                for c,a in zip(v["choices"],v["attempts"],strict=True):
                    key=a["calibration_id"]
                    rec=q.pop(key)
                    wire=w.pop(key)
                    assert key==c["calibration_id"] and rec["session_id"]==wire["session"]==a["session"]
                    assert a["effort"]==c["effort"]==wire["wire_effort"]==rec["profile"]
                    counts.update(bill(a,rec,key))
                    counts["match"]+=int(prod.pop(key)==a["effort"])
                assert counts["nano"]==v["row"]["estimated_nano"]
                yield dict(node=i,index=v["row"]["index"],arm=arm,session=v["row"]["session"],
                    calls=counts["calls"],matches=counts["match"],prompt=counts["prompt"],output=counts["output"],
                    hit=counts["hit"],write=counts["write"],reasoning=counts["reasoning"],
                    cost_usd=f'{counts["nano"]/1e9:.9f}',patch_sha256=v["patch"])
        assert not prod
    assert not q and not w

if __name__=="__main__":
    data=list(collect())
    assert len(data)==4 and sum(r["calls"] for r in data)==55
    with (HERE/"pilot.csv").open("w",encoding="utf8",newline="") as f:
        table=csv.DictWriter(f,fieldnames=list(data[0]),lineterminator="\n")
        table.writeheader()
        table.writerows(data)
    for r in data: print(r["index"],r["arm"],r["matches"],r["calls"],r["cost_usd"])
