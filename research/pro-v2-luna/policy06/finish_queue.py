"""Transfer the unstarted Tuta pair to its original experiment 004 host after draining."""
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


assert node in (0, 4)
assert not any(p.exists() for p in tasks(39))
if node == 4:
    assert Path("stop").exists()
else:
    assert Path("accept-39").exists() and not Path("stop").exists()
    while not all(p.exists() for p in tasks(42)):
        if Path("stop").exists():
            raise SystemExit("inspection required")
        time.sleep(10)
    images.load(39,node)

with open("run.lock","a") as lock:
    fcntl.flock(lock,fcntl.LOCK_EX)
    before = json.loads(Path("queue.json").read_bytes())
    assert not any(p.exists() for p in tasks(39))
    assert all(not p.exists() or (p/"done.json").exists() for k in before for p in tasks(k))
    if node == 4:
        assert before == after+[39] and all((p/"done.json").exists() for p in tasks(21))
    else:
        assert after == before+[39] and all((p/"done.json").exists() for p in tasks(42))
    Path("queue.before39.json").write_text(json.dumps(before))
    Path("queue.after39.json").write_text(json.dumps(after))
    Path("queue.after39.json").replace("queue.json")
    print("MOVE",node,39,before,after,flush=True)
    if node == 4:
        Path("stop").unlink()
        Path("released-39").write_text(cases[39]["id"])
        # On this node the first three pairs used sequential grading. The
        # original worker always serializes index 47 even when the flag exists.
        Path("parallel-verify").touch()
        images.load(33,1)
fd=os.open("run.log",os.O_WRONLY|os.O_APPEND)
os.dup2(fd,1)
os.dup2(fd,2)
os.execv(sys.executable,[sys.executable,"-Bu","run04.py",str(node)])
