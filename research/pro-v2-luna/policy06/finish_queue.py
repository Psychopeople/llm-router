"""Reassign one unstarted pair after the scheduler has drained. Preserve the gateway."""
import fcntl
import json
from pathlib import Path
import os
import sys
import time
import images

node = int(sys.argv[1])
after = json.loads(sys.argv[2])
cases = json.loads(Path("../cases.json").read_bytes())


def tasks(i):
    return [Path("runs") / a / cases[i]["id"] for a in ("C", "E")]


item = int(sys.argv[3]) if len(sys.argv) > 3 else 39
assert item in (39,47) and node in (4,0 if item == 39 else 2)
assert not any(p.exists() for p in tasks(item))
if node == 4:
    assert Path("stop").exists()
else:
    assert Path(f"accept-{item}").read_text() == cases[item]["id"] and not Path("stop").exists()
if node == 0:
    while not all(p.exists() for p in tasks(42)):
        if Path("stop").exists():
            raise SystemExit("inspection required")
        time.sleep(10)
    images.load(39,node)

with open("run.lock","a") as lock:
    fcntl.flock(lock,fcntl.LOCK_EX)
    before = json.loads(Path("queue.json").read_bytes())
    assert not any(p.exists() for p in tasks(item))
    assert all(not p.exists() or (p/"done.json").exists() for k in before for p in tasks(k))
    if node == 4:
        assert before == after+[item] and all((p/"done.json").exists() for p in tasks(21))
    else:
        assert after == before+[item] and all((p/"done.json").exists() for p in tasks(before[-1]))
    Path(f"queue.before{item}.json").write_text(json.dumps(before))
    tmp = Path(f"queue.after{item}.json")
    tmp.write_text(json.dumps(after))
    tmp.replace("queue.json")
    print("MOVE",node,item,before,after,flush=True)
    if node == 4:
        Path("stop").unlink()
        Path(f"released-{item}").write_text(cases[item]["id"])
        # On this node the first three pairs used sequential grading. The
        # original worker always serializes index 47 even when the flag exists.
        Path("parallel-verify").touch()
        if not all((p/"done.json").exists() for p in tasks(33)):
            images.load(33,1)
        else:
            images.load(40,1)
fd=os.open("run.log",os.O_WRONLY|os.O_APPEND)
os.dup2(fd,1)
os.dup2(fd,2)
os.execv(sys.executable,[sys.executable,"-Bu","run04.py",str(node)])
