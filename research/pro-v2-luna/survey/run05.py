"""One image per matched group. Bound CPU-heavy grading separately from generation."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import threading
import time
import urllib.request
from plan import ARMS, JEV
import images
from routing import post

node=int(sys.argv[1])
port=28707 if node else 28706
cases=json.loads(Path("../cases.json").read_bytes())
queue=json.loads(Path("queue.json").read_bytes())
failure=threading.Event()
stop=Path("stop")
pause=Path("pause")
def ready(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health",timeout=7) as r:
            reply=json.load(r)
            return reply["ready"] and not reply.get("smoke")
    except Exception:
        return False

def report(*args):
    print(round(time.time()),*args,flush=True)

def where(i,arm):
    return Path("runs")/arm/cases[i]["id"]

def active():
    return not failure.is_set() and not stop.exists()

def run(i,arm,image,mode):
    log=Path(f"{i}-{arm}.log")
    with log.open("ab") as dst:
        report(mode.upper(),i,arm)
        result=sp.call([sys.executable,"-Bu","worker05.py",mode,arm,str(i),image],stdout=dst,stderr=sp.STDOUT)
    if result or not (where(i,arm)/("generated.json" if mode=="generate" else "done.json")).exists():
        failure.set()
        raise RuntimeError(f"review {log} {mode} ({result})")
    report("OK",i,arm,mode)

def notify(i):
    d=where(i,"adaptive")
    r=json.loads((d/"done.json").read_bytes())
    if sha256((d/"model.patch").read_bytes()).hexdigest()!=r["sha256"]: raise ValueError("patch")
    if r["resolved"]!=int((d/"verifier/reward.txt").read_text()):raise ValueError("verdict")
    v=Path(f"{i}.lease")
    choice=json.loads(v.read_bytes())
    levels={json.loads(s)["effort"] for s in (d/"attempts.jsonl").read_bytes().splitlines()}
    if levels!={choice["decision"]["effort"]}:raise ValueError("adaptive effort")
    fb=dict(effort=levels.pop(),solved=r["resolved"],usd=r["estimated_nano"]/1e9)
    reply=post(port,"/workflow/finish",dict(index=i,feedback=fb,patch=r["sha256"]))
    assert reply["feedback"]==fb
    Path(f"{i}.sent").write_text(str(reply["sequence"]))

def pipeline(i,image,arms):
    # The order of unrelated groups can affect runtime, but must not affect the
    # adaptive selector. Take just one lease across the fleet until its verdict.
    cap=1 if node==0 or i==47 else 2
    gen_cap=1 if i==47 else 2
    finished={a for a in arms if (where(i,a)/"done.json").exists()}
    if "adaptive" in finished and not Path(f"{i}.sent").exists(): notify(i)
    verifying={}
    generating={}
    pending=[a for a in arms if a not in finished]
    backlog=[a for a in pending if (where(i,a)/"generated.json").exists()]
    pending=[a for a in pending if a not in backlog]
    def drain():
        for pool,todo in ((generating,backlog),(verifying,None)):
            for a,f in list(pool.items()):
                if not f.done():continue
                f.result()
                del pool[a]
                if todo is not None:
                    if a=="adaptive":todo.insert(0,a)
                    else:todo.append(a)
                else:
                    finished.add(a)
                    if a=="adaptive":notify(i)
    with ThreadPoolExecutor(cap+gen_cap) as jobs:
        checked=0
        nextlease=0
        while len(finished)<len(arms):
            drain()
            if failure.is_set():
                for p in list(generating.values())+list(verifying.values()):
                    if p.done():p.result()
                raise RuntimeError(f"failure {i}")
            if stop.exists(): return False
            if backlog and len(verifying)<cap:
                a=backlog.pop(0)
                verifying[a]=jobs.submit(run,i,a,image,"verify")
                continue
            if not pending or len(generating)>=gen_cap or pause.exists():
                time.sleep(1)
                continue
            if time.monotonic()>checked:
                if not ready(port) or not ready(28709):
                    time.sleep(3)
                    continue
                checked=time.monotonic()+25
            if shutil.disk_usage(".").free<1_700_000_000:raise RuntimeError("low disk")
            if i==47 and verifying:
                time.sleep(2);continue
            chosen=None
            if "adaptive" in pending and time.monotonic()>=nextlease:
                lease=post(port,"/workflow/start",dict(index=i))
                nextlease=time.monotonic()+12
                if not lease.get("wait"):
                    assert "feedback" not in lease and lease["index"]==i
                    temp=Path(f"{i}.lease.tmp")
                    temp.write_text(json.dumps(lease))
                    temp.replace(Path(f"{i}.lease"))
                    chosen="adaptive"
            if chosen is None:
                eligible=[a for a in pending if a!="adaptive" and (a not in JEV or not set(JEV).intersection(generating))]
                if not eligible:
                    time.sleep(2);continue
                chosen=eligible[0]
            pending.remove(chosen)
            generating[chosen]=jobs.submit(run,i,chosen,image,"generate")
        return finished==set(arms)

if __name__=="__main__":
    lock=open("run.lock","a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    Path("run.pid").write_text(str(os.getpid()))
    assert all("SMOKE OK "+a+" " in Path("smoke.log").read_text() for a in ARMS)
    with open("channel.log","ab") as log:
        proxy=sp.Popen([sys.executable,"-Bu","channel.py",str(node)],stdout=log,stderr=sp.STDOUT)
    try:
        time.sleep(1)
        order=["classifier","stage","dual","mom","saving","alias","complexity","catalog","table","task","adaptive"]
        assert sorted(order)==sorted(ARMS)
        for pos,i in enumerate(queue):
            if all((where(i,a)/"done.json").exists() for a in ARMS):
                if not Path(f"{i}.sent").exists():notify(i)
                continue
            if not active():break
            assert proxy.poll() is None
            image=images.load(i,node)
            report("RUN",i)
            if not Path("full").exists():
                if not pipeline(i,image,["mom","stage"]):break
                report("PILOT_DONE",i)
                while not Path("full").exists() and active():time.sleep(3)
            if not active():break
            if pos+1<len(queue) and shutil.disk_usage(".").free>(12,13,14,15,16)[node]*10**9:
                with open("pre.log","ab") as dst:
                    sp.Popen([sys.executable,"-Bu","-c",f"import images;images.load({queue[pos+1]},{node})"],
                             stdout=dst,stderr=sp.STDOUT,stdin=sp.DEVNULL)
            if not pipeline(i,image,order):break
            assert all((where(i,a)/"done.json").exists() for a in ARMS)
            images.release(i,image,node)
            report("MATCHED",i)
        else:
            report("COMPLETE",node)
    finally:
        proxy.terminate()
        proxy.wait()
