"""Run a single preloaded independent case while the head waits for adaptive.

Use from the prepared survey05n directory on Linux. This file is deliberately
not part of normal startup. No task selection by outcome and no new leases.
"""
import ast
from hashlib import sha256
import os
from pathlib import Path
import shutil
import sys
import time

FROZEN = "a4bba3a66200b11936207a93199da686dffee0ac7a4fafb930de4d1a821b14b0"


def order(path):
    data = path.read_bytes().replace(b"\r\n", b"\n")
    if sha256(data).hexdigest() != FROZEN:
        raise RuntimeError("unknown scheduler")
    matches = [ast.literal_eval(n.value) for n in ast.walk(ast.parse(data))
               if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id=="order" for t in n.targets)]
    [arms] = matches
    if arms.count("adaptive") != 1 or len(set(arms))!=11:
        raise RuntimeError("unexpected strategy list")
    return [a for a in arms if a != "adaptive"]


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def validate(r, arms, head, target):
    require(set(arms)==set(r.ARMS)-{"adaptive"} and len(arms)==10,"arm list")
    require(head in r.queue and target in r.queue and r.queue.index(target)>r.queue.index(head), "order")
    for i in r.queue[:r.queue.index(target)+1]:
        if i == target:
            require(not any(r.where(i, a).exists() for a in r.ARMS), "case already started")
        else:
            require(all((r.where(i,a)/"done.json").exists() for a in arms), "independent work unfinished")
        if r.queue.index(i) < r.queue.index(head):
            require((r.where(i,"adaptive")/"done.json").exists() and Path(f"{i}.sent").is_file(),
                    "earlier unacknowledged feedback")
        else:
            require(not Path(f"{i}.lease").exists() and not Path(f"{i}.lease.tmp").exists() and
                    not r.where(i,"adaptive").exists(), "adaptive in flight")
    require(target != 47 and Path("full").is_file() and not Path("stop").exists(), "stop or special case")


def master(r, pid):
    import fcntl
    require(int(Path("run.pid").read_text())==pid, "supervisor changed")
    args=Path(f"/proc/{pid}/cmdline").read_bytes().rstrip(b"\0").split(b"\0")
    require(args[-2:]==[b"run05.py",str(r.node).encode()], "supervisor identity")
    require(Path(f"/proc/{pid}/cwd").resolve()==Path.cwd(), "supervisor cwd")
    with open("run.lock","r") as fd:
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
    raise RuntimeError("missing scheduler lock")


def execute(r, head, target):
    import fcntl
    require(Path.cwd().name=="survey05n" and int(Path("node-id").read_text())==r.node,"deployment")
    arms=order(Path("run05.py"))
    pid=int(Path("run.pid").read_text())
    with open("defer.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        master(r,pid)
        validate(r,arms,head,target)
        require(shutil.disk_usage(".").free>4_000_000_000, "disk")
        image=next((n for n in r.images.refs(target,r.node) if r.images.exists(n)),None)
        require(image is not None,"target image must already be present")
        require(r.ready(r.port) and r.ready(28709),"gateway or judge offline")
        pause=Path("pause")
        token=f"defer {os.getpid()} {head} {target}"
        with pause.open("x") as fp:
            fp.write(token)
        # The main scheduler checks pause at every generation boundary. It
        # never starts another case while its own adaptive is outstanding.
        started=False
        try:
            time.sleep(15)
            master(r,pid)
            validate(r,arms,head,target)
            require(pause.read_text()==token,"pause marker changed")
            r.pause=Path("defer.pause")
            require(not r.pause.exists(),"auxiliary paused")
            r.report("INDEPENDENT_START",head,target,arms)
            started=True
            require(r.pipeline(target,image,arms),"pipeline stopped")
            require(all((r.where(target,a)/"done.json").exists() for a in arms), "verdict gap")
            require(not r.where(target,"adaptive").exists(),"unexpected adaptive")
            r.report("INDEPENDENT_FINISH",head,target)
            started=False
        finally:
            # Any interrupted generation is left for manual inspection. Only
            # remove our own pause marker, never an operator's replacement.
            if not started and pause.exists() and pause.read_text()==token:
                pause.unlink()


if __name__=="__main__":
    import run05
    execute(run05,int(sys.argv[2]),int(sys.argv[3]))
