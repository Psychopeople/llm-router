"""Local, bounded job runner. No credential is copied from the gateway."""
import concurrent.futures as cf
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tarfile
import time
from dynamic.fleet import remote,pack,ssh
from .plan import ARMS,WORKERS,QUEUES,RUN
from . import gh_native
HERE=Path(__file__).resolve().parent
PRO=HERE.parent
CACHE=PRO/"local"/RUN
DYN=PRO/"dynamic"
PY=("/root/swe-venv/bin/python",)+("../runtime/swe/bin/python",)*4

def tunnel(i):
    # Separate tunnels isolate slow Jev inference from main model accounting.
    opts=["-o","ExitOnForwardFailure=yes","-N"]
    if i==0: opts+=["-L","127.0.0.1:28706:127.0.0.1:28706"]
    if i==3: opts+=["-L","127.0.0.1:28709:127.0.0.1:28709"]
    if i not in (0,3): opts+=["-R","127.0.0.1:28707:127.0.0.1:28706"]
    if i!=3: opts+=["-R","127.0.0.1:28709:127.0.0.1:28709"]
    cmd=ssh(i)
    stop=CACHE/"stop"
    while not stop.exists():
        with (CACHE/f"ssh-{i}.log").open("ab") as dst:
            p=sp.Popen(cmd[:-1]+opts+cmd[-1:],stdin=sp.DEVNULL,stderr=dst,stdout=dst)
            while p.poll() is None:
                if stop.exists():
                    p.terminate()
                    p.wait()
                    return
                time.sleep(3)
        time.sleep(4)

NATIVE=PRO/"local"/"survey05"

def native_pack():
    # Large binaries can be copied once before smoke checks. The workers never
    # receive cloud credentials or repository access tokens.
    out=io.BytesIO()
    with tarfile.open(fileobj=out,mode="w:gz") as tar:
        for x in gh_native.deployment(): tar.add(x,arcname=x.name)
        for x in ("mom-native","stage05","cw-native-linux"):
            tar.add(NATIVE/x,arcname=x.removesuffix("-linux"))
    return out.getvalue()

def gateway_bytes():
    src=(DYN/"gateway04.py").read_text(encoding="utf8")
    assert src.count('if effort not in ("low","medium","high")')==1
    src=src.replace('if effort not in ("low","medium","high")','if effort not in ("low","medium","high","none")')
    # Standalone CodeWhale catalog classifier has reasoning disabled.
    # No new profile is reachable by the executing agent.
    inject='    low=next(p for p in cfg["profiles"] if p["id"]=="low")\n    cfg["profiles"].append(dict(low,id="none",extra_body={"reasoning_effort":"none"}))\n'
    return src.replace('    prefix = "check-"',inject+'    prefix = "check-"').encode()

def bundle(node):
    io_buf=io.BytesIO()
    with tarfile.open(fileobj=io_buf,mode="w:gz") as tar:
        for name in ("plan.py","worker05.py","routing.py","judge.py","native_adapters.py","gh_native.py","gh_driver.cjs","control.py"):
            tar.add(HERE/name,arcname=name)
        tar.add(HERE/"cw_native/__init__.py",arcname="cw.py")
        setup=gateway_bytes()
        entry=tarfile.TarInfo("gateway04.py")
        entry.size=len(setup)
        tar.addfile(entry,io.BytesIO(setup))
        for name in ("decision.py","evidence.py","images.py"):
            tar.add(DYN/name,arcname=name)
        relay=(DYN/"channel.py").read_text(encoding="utf-8")
        relay=relay.replace("28697","28707").replace("28696","28706").replace("28698","28708")
        content=relay.encode()
        entry=tarfile.TarInfo("channel.py")
        entry.size=len(content)
        tar.addfile(entry,io.BytesIO(content))
        tar.add(PRO/"vsr/signals.csv",arcname="signals.csv")
        if node==0:
            for name in ("api.py","gateway.py","__init__.py"):
                tar.add(PRO.parents[1]/"studies/step06/bridge"/name,arcname="bridge/"+name)
    return io_buf.getvalue()

def job(i,stage):
    root=f"mkdir -p {RUN};cd {RUN};"
    py=PY[i]
    if stage=="tunnel":return tunnel(i)
    port=28707 if i else 28706
    def run(cmd,b=b""):
        print(i,remote(i,root+cmd,b).decode(errors="replace").strip(),flush=True)
    if stage=="native":
        run("test ! -e run.pid;tar xzf -;chmod 700 stage05 gh-table cw-native mom-native;sha256sum stage05 gh-table cw-native mom-native",native_pack())
    elif stage=="prepare":
        run(f"""test ! -e run.pid
tar xzf -
test -e queue.json || echo '{json.dumps(QUEUES[i])}' >queue.json
echo {i} >node-id
nohup python3 -Bu -c 'import images;images.load({QUEUES[i][0]},{i})' </dev/null >pre.log 2>&1 & echo $!""",pack([DYN/"images.py",HERE/"plan.py"]))
    elif stage=="deploy":
        run(f"""test ! -e run.pid; test ! -s routing.jsonl; tar xzf -
cp ../dynamic04/router ../dynamic04/prior.json .
chmod 700 router stage05 gh-table cw-native mom-native
echo '{json.dumps(QUEUES[i])}' >queue.json
echo {i} >node-id
sha256sum stage05 cw-native mom-native gh-table|cut -c1-14
nohup {py} -Bu worker05.py smoke </dev/null >smoke.log 2>&1 & echo $!
""",bundle(i))
    elif stage=="judge":
        assert i==3
        run("""test ! -e judge.pid;tar xzf -
nohup env MALLOC_ARENA_MAX=2 /root/workspace/open-jev-bf16/env/bin/python -Bu judge.py </dev/null >judge.log 2>&1 & echo $! >judge.pid; cat judge.pid""",pack([HERE/"judge.py"]))
    elif stage=="check":
        assert i==0
        run("test ! -s routing.jsonl; /root/llm-router/.venv/bin/python -Bu gateway04.py check >check.log 2>&1 || tail -10 check.log; tail -1 check.log")
    elif stage=="gateway":
        assert i==0
        run("""test ! -s routing.jsonl;grep -q 'GATEWAY MOCK OK' check.log
nohup /root/llm-router/.venv/bin/python -Bu control.py </dev/null >gateway.log 2>&1 & echo $! >gateway.pid; cat gateway.pid""")
    elif stage=="link":
        run(f"""curl -fsS --max-time 9 http://127.0.0.1:28709/health || echo waiting; echo
curl -fsS --max-time 9 http://127.0.0.1:{port}/health || echo waiting; echo
tail -3 gateway.log 2>/dev/null||true""")
    elif stage=="start":
        run(f"""tar xzf -
nohup {py} -Bu run05.py {i} </dev/null >>run.log 2>&1 & echo $!""",pack([HERE/"run05.py"]))
    elif stage=="status":
        run("""df -h /|tail -1
free -m|head -2|tail -1
if test -f judge.log;then tail -c 220 judge.log;echo;ls scores |wc -l;exit;fi
if test -f smoke.log; then tail -3 smoke.log|cut -c1-180;fi
tail -1 pre.log||true
tail -7 run.log 2>/dev/null||true
echo -n 'gen + grades ';find runs -name generated.json 2>/dev/null|wc -l;find runs -name done.json 2>/dev/null|wc -l
ls -t *.pull |head -1 | xargs -r tail -2|cut -c1-100""")
    elif stage=="snapshot":
        from .submissions import remote_source
        data=remote(i,root+"python3 -B -",remote_source(HERE/"snapshot.py").encode())
        doc=json.loads(gzip.decompress(data))
        tmp=CACHE/f"{i}.partial"
        tmp.write_bytes(data)
        tmp.replace(CACHE/f"{i}.json.gz")
        print(i,len(data),sum("row" in v for a in doc.get("exported",{}).values() for v in a.values()),flush=True)
    else: raise ValueError(stage)

if __name__=="__main__":
    CACHE.mkdir(parents=True,exist_ok=True)
    stage=sys.argv[1]
    ids=list(map(int,sys.argv[2:])) or (list(range(5)) if stage in ("tunnel","status","snapshot") else WORKERS)
    with cf.ThreadPoolExecutor(5) as pool: list(pool.map(lambda i:job(i,stage),ids))
