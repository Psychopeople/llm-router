"""Linux paired execution. Resume verification only, never overwrite an attempt."""
import concurrent.futures as cf
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import time
import urllib.request

import images

node = int(sys.argv[1])
cases = json.loads(Path("../cases.json").read_bytes())
queue = json.loads(Path("queue.json").read_bytes())
arms = ("ladder", "session")
port = 28697 if node else 28696


def ready():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=8) as req:
            return json.load(req) == dict(ready=True, smoke=False)
    except (OSError, ValueError):
        return False


def done(i, arm):
    return Path("runs")/arm/cases[i]["id"]/"done.json"


def run(arm):
    if done(i, arm).exists():
        return True
    with open(f"{i}-{arm}.log", "ab") as log:
        rc = sp.call([sys.executable,"-Bu","worker04.py","run",arm,str(i),image],
                     stdout=log,stderr=sp.STDOUT)
    ok = rc == 0 and done(i, arm).exists()
    print("DONE" if ok else "ERROR",i,arm,rc,flush=True)
    return ok


if __name__ == "__main__":
    lock = open("run.lock","a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    Path("run.pid").write_text(str(os.getpid()))
    for arm in arms:
        assert "SMOKE OK "+arm in Path(f"smoke-{arm}.log").read_text()
    with open("channel.log","ab") as log:
        proxy = sp.Popen([sys.executable,"-Bu","channel.py",str(node)],stdout=log,stderr=sp.STDOUT)
    try:
        time.sleep(1)
        with cf.ThreadPoolExecutor(3) as pool:
            for pos,i in enumerate(queue):
                if all(done(i,a).exists() for a in arms):
                    continue
                if Path("stop").exists():
                    break
                image = images.load(i,node)
                while Path("pause").exists() or not ready():
                    if Path("stop").exists():
                        sys.exit(0)
                    time.sleep(4)
                assert proxy.poll() is None
                print("RUN",i,time.time(),flush=True)
                jobs = [pool.submit(run,arm) for arm in arms]
                free = shutil.disk_usage(".").free
                if pos+1<len(queue) and free > (9,9,10,16,16)[node]*10**9:
                    pool.submit(images.load,queue[pos+1],node)
                results=[p.result() for p in jobs]
                if all(results):
                    images.release(i,image,node)
                else:
                    print("REVIEW",i,flush=True)
                    break
            else:
                print("COMPLETE",node,flush=True)
    finally:
        proxy.terminate()
        proxy.wait()
