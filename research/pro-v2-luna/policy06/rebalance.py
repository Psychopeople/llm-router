"""One-time handover of unstarted indices 5 and 42 from node 1 to 0. No worker changes."""
import fcntl
import json
from pathlib import Path
import os
import sys
import time

node = int(sys.argv[1])
after = json.loads(sys.argv[2])
before = json.loads(Path("queue.json").read_bytes())
cases = json.loads(Path("../cases.json").read_bytes())
assert node in (0,1) and not Path("stop").exists()
assert (node == 1 and before == after + [5,42]) or (node == 0 and after == before + [5,42])


def dirs(k):
    return [Path("runs")/a/cases[k]["id"] for a in ("C", "E")]


def untouched():
    return not any(d.exists() for k in (5,42) for d in dirs(k))


assert untouched()
if node == 1:
    assert "RELEASE 35" in Path("advance-35.log").read_text()
    Path("stop").touch(exist_ok=False)
else:
    assert Path("accepted.json").read_bytes() == b"[5, 42]"
    while not all(d.exists() for d in dirs(46)):
        if Path("stop").exists():
            raise SystemExit("stopping")
        time.sleep(10)
    if not Path("5.pull").exists():
        import images
        images.load(5, node)

# The scheduler closes the loopback relay only after its in-flight jobs finish.
with open("run.lock","a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    assert untouched()
    assert not any(d.exists() and not (d/"done.json").exists() for k in before for d in dirs(k))
    assert not any("REVIEW" in line for line in Path("run.log").read_text().splitlines())
    if node == 0:
        assert all((d/"done.json").exists() for k in before for d in dirs(k))
        assert not Path("stop").exists()
    else:
        Path("stop").unlink()
    Path("queue.before.json").write_text(json.dumps(before))
    Path("queue.next").write_text(json.dumps(after))
    Path("queue.next").replace("queue.json")
    print("QUEUE",node,before,after,time.time(),flush=True)
fd=os.open("run.log",os.O_WRONLY|os.O_APPEND)
os.dup2(fd,1)
os.dup2(fd,2)
os.execv(sys.executable,[sys.executable,"-Bu","run04.py",str(node)])
