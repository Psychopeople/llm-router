"""Operator-only quarantine of a confirmed first-call timeout. Does not run a model."""
import json
import sys

from .audit import ARMS, ROOT, QUEUES, RUN, interrupted_opening, snapshot, unique_id
from .fleet import remote


def quarantine(i):
    data=snapshot()
    task=json.loads((ROOT/"cases.json").read_bytes())[i]["id"]
    node=next(n for n,queue in enumerate(QUEUES) if i in queue)
    receipts=unique_id(data[0]["routing"],"calibration_id")
    wires=unique_id(data[0]["wire"],"id")
    interrupted=[]
    for arm in ARMS:
        v=data[node]["exported"].get(arm,{}).get(task)
        if not v or "row" in v or v["generated"]:
            continue
        key=v["attempts"][0]["calibration_id"]
        record=dict(key=key,arm=arm,task=task,choices=v["choices"],attempts=v["attempts"])
        interrupted_opening(record,wires,receipts)
        interrupted.append(record)
    if not interrupted:
        raise ValueError("no interrupted opening")
    check_code=f"""
from pathlib import Path
import fcntl,json,re
lock=open('run.lock','a')
fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
todo=[]
for record in {interrupted!r}:
    key,task,arm=record['key'],record['task'],record['arm']
    assert re.fullmatch('[a-f0-9]{{32}}',key) and task==Path(task).name
    src=Path('runs')/arm/task
    dst=Path('interruptions')/key/arm/task
    assert src.resolve().is_relative_to(Path('runs').resolve()) and not dst.exists()
    assert dst.resolve().is_relative_to(Path.cwd())
    assert set(f.name for f in src.iterdir()) <= {{'attempts.jsonl','choices.jsonl','traj.json','worker.lock'}}
    for name in ('attempts','choices'):
        assert [json.loads(x) for x in (src/(name+'.jsonl')).read_bytes().splitlines()]==record[name]
    todo.append((src,dst))
for src,dst in todo:
    dst.parent.mkdir(parents=True,exist_ok=True)
    src.rename(dst)
    print('archived',dst)
"""
    print(remote(node,f"cd {RUN};python3 -B -",check_code.encode()).decode())


if __name__=="__main__":
    quarantine(int(sys.argv[1]))
