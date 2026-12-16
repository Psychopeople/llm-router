"""Local operator for isolated Pro V2 runs. No upstream secret on workers."""
from pathlib import Path
import concurrent.futures as cf
import io
import gzip
import json
import os
import subprocess as sp
import sys
import tarfile
import time

BASE = "/root/workspace/pro-v2-luna50-r1"
RUN = "dynamic04"
HERE = Path(__file__).resolve().parent
CACHE = HERE.parent / "local" / RUN
CACHE.mkdir(exist_ok=True,parents=True)
# Final assignment after moving unstarted pairs to nodes with faster image access.
QUEUES = [[4, 1, 5, 16, 24, 37, 42, 46, 13, 29, 41, 45, 34, 32, 38, 20, 39, 47, 25],
          [3, 6, 14, 23, 26, 31, 35, 44, 15, 49, 8, 9, 22, 36],
          [0, 7, 17, 28, 43, 48, 10],
          [11, 12, 19, 27, 30],
          [2, 18, 21, 33, 40]]
assert sorted(sum(QUEUES, [])) == list(range(50))


def ssh(i):
    jump = os.environ.get(f"PRO_JUMP_{i}")
    via = ["-J", jump] if jump else []
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=18", "-o", "ServerAliveInterval=9",
            "-o", "ServerAliveCountMax=3", *via, f"llm-router-{i}" if i else "deepswe"]


def remote(i, cmd, data=b""):
    for k in range(12):
        p = sp.run(ssh(i) + [f"set -e;umask 077;cd {BASE};" + cmd], input=data, capture_output=True)
        if p.returncode != 255:
            break
        time.sleep(min(k + 2, 9))
    if p.returncode:
        raise RuntimeError(i, p.stderr.decode(errors="replace")[-480:])
    return p.stdout


def pack(names):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name in names:
            p = Path(name)
            tf.add(p, arcname=p.name)
    return buf.getvalue()


def job(i, stage):
    root = f"mkdir -p {RUN};cd {RUN};"
    py = "/root/swe-venv/bin/python" if not i else "../runtime/swe/bin/python"
    if stage == "tunnel":
        target = "127.0.0.1:28696:127.0.0.1:28696"
        flag = ["-R", target.replace("28696","28697",1)] if i else ["-L",target]
        cmd = ssh(i)
        stop=CACHE/"stop"
        while not stop.exists():
            p=sp.Popen(cmd[:-1]+["-o","ExitOnForwardFailure=yes","-N"]+flag+cmd[-1:],stdin=sp.DEVNULL)
            while p.poll() is None:
                if stop.exists():
                    p.terminate()
                    return
                time.sleep(2)
            time.sleep(3)
        return
    if stage == "prefetch":
        cmd = (root + "tar xzf -;test -e queue.json || echo '" + json.dumps(QUEUES[i]) + "' >queue.json;"
               f"nohup python3 -Bu images.py {i} </dev/null >>pull.log 2>&1 & echo $!")
        b = remote(i, cmd, pack([HERE/"images.py"]))
    elif stage == "status":
        b = remote(i, root + "df -h /|tail -1; tail -3 pull.log;tail -5 run.log 2>/dev/null||true;"
                   "find runs -name done.json 2>/dev/null|wc -l")
    else:
        return operate(i, stage, root, py)
    print(i, b.decode(errors="replace").strip(), flush=True)


def operate(i,stage,root,py):
    port = 28697 if i else 28696
    if stage == "deploy":
        names=[HERE/name for name in ("evidence.py","decision.py","channel.py","worker04.py","images.py")]
        names.extend([CACHE/"router",CACHE/"prior.json"])
        cmd=root+"tar xzf -; chmod 700 router; "+f"for a in ladder session; do {py} -Bu worker04.py smoke $a >smoke-$a.log 2>&1 || "+ \
            "{ tail -12 smoke-$a.log;exit 0; };tail -1 smoke-$a.log;done"
        b=remote(i,cmd,pack(names))
    elif stage=="diagnose":
        doc=json.loads(remote(i,root+"python3 -B -",(HERE/"diagnose.py").read_bytes()))
        (CACHE/f"{i}-tools.json").write_text(json.dumps(doc))
        print(i,{arm:len(tasks) for arm,tasks in doc.items()},flush=True)
        return
    elif stage=="snapshot":
        blob=remote(i,root+"python3 -",(HERE/"snapshot.py").read_bytes())
        doc=json.loads(gzip.decompress(blob))
        tmp=CACHE/f"{i}.partial"
        tmp.write_bytes(blob)
        tmp.replace(CACHE/f"{i}.json.gz")
        scores=[]
        for arm in ("ladder","session"):
            runs=list(doc["exported"].get(arm,{}).values())
            graded=[x["row"]["resolved"] for x in runs if x.get("row")]
            scores.append(f"{arm} {sum(graded)}/{len(graded)} steps="+str([len(x["attempts"]) for x in runs if not x.get("row")]))
        print(i,*scores,round(doc["free"]/1e9,1),"GB"," ".join(doc["log"][-3:]),flush=True)
        return
    elif stage=="check-gateway":
        assert i==0
        buf=io.BytesIO()
        with tarfile.open(fileobj=buf,mode="w:gz") as tar:
            tar.add(HERE/"gateway04.py",arcname="gateway04.py")
            for name in ("api.py","gateway.py","__init__.py"):
                tar.add(HERE.parents[2]/"studies/step06/bridge"/name,arcname="bridge/"+name)
        b=remote(i,root+"test ! -s routing.jsonl;tar xzf -; /root/llm-router/.venv/bin/python -Bu gateway04.py check",buf.getvalue())
    elif stage=="parallel-verify":
        b=remote(i,root+"touch parallel-verify;echo 'separate verifier slots'")
    elif stage=="start":
        b=remote(i,root+f"tar xzf -;nohup {py} -Bu run04.py {i} </dev/null >>run.log 2>&1 & echo $!",pack([HERE/"run04.py"]))
    elif stage=="gateway":
        assert i==0
        b=remote(i,root+"nohup /root/llm-router/.venv/bin/python -Bu gateway04.py live </dev/null >gateway.log 2>&1 & echo $! >gateway.pid; cat gateway.pid")
    elif stage=="link":
        b=remote(i,root+f"curl -fsS --max-time 12 http://127.0.0.1:{port}/health || echo pending;echo;tail -3 gateway.log 2>/dev/null||true")
    else:
        raise ValueError(stage)
    print(i,b.decode(errors="replace"),flush=True)


def main():
    ids = list(map(int, sys.argv[2:])) or list(range(5))
    with cf.ThreadPoolExecutor(5) as pool:
        list(pool.map(lambda i: job(i, sys.argv[1]), ids))


if __name__ == "__main__":
    main()
