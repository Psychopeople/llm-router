"""Keep both runs of index 27 on one 5.15 host with enough space for the Go builds."""
import fcntl
import json
from pathlib import Path
import os
import shutil
import sys
import time
import images

node = int(sys.argv[1])
assert node in (1, 3)
after = json.loads(sys.argv[2])
before = json.loads(Path("queue.json").read_bytes())
cases = json.loads(Path("../cases.json").read_bytes())


def dirs(k):
    return [Path("runs")/a/cases[k]["id"] for a in ("C","E")]


assert not any(d.exists() for d in dirs(27))
if node == 3:
    assert after == [i for i in before if i != 27] and 27 in before
    assert Path("stop").is_file() and Path("pause").is_file()
else:
    assert after == before + [27] and Path("released-27").is_file()
    while not all((d/"done.json").exists() for d in dirs(9)):
        if Path("stop").exists():
            raise SystemExit("inspection required")
        time.sleep(10)
    if shutil.disk_usage(".").free > 22_000_000_000:
        images.load(27, node)

with open("run.lock", "a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    assert not any(d.exists() for d in dirs(27))
    assert all(not d.exists() or (d/"done.json").exists() for i in before for d in dirs(i))
    if node == 3:
        image = Path("27.owned").read_text()
        assert image in images.refs(27,node)
        images.release(27,image,node)
        assert not images.exists(image)
    else:
        assert all((d/"done.json").exists() for i in before for d in dirs(i))
        assert not Path("stop").exists()
    Path("queue.before27.json").write_text(json.dumps(before))
    Path("queue.after27.json").write_text(json.dumps(after))
    Path("queue.after27.json").replace("queue.json")
    print("MOVE",node,27,before,after,flush=True)
    if node == 3:
        Path("pause").unlink()
        Path("stop").unlink()
        Path("released-27").write_text(image)
        images.load(30,1)
fd=os.open("run.log",os.O_WRONLY|os.O_APPEND)
os.dup2(fd,1)
os.dup2(fd,2)
os.execv(sys.executable,[sys.executable,"-Bu","run04.py",str(node)])
