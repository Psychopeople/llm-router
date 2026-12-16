"""Optional prefetch for slow GHCR layers. Only content addressed by an existing frozen manifest."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile
import time
import threading
import urllib.request as url

from images import refs

REPO="scaleapi/swe-bench_pro-v2"
STORE=Path("/var/lib/containerd/io.containerd.content.v1.content/blobs/sha256")
CHUNK=2*1024*1024


def read(digest):
    b=(STORE/digest[7:]).read_bytes()
    assert digest=="sha256:"+sha256(b).hexdigest()
    return json.loads(b)


def fetch(item):
    digest,size=item["digest"],item["size"]
    path=STORE/digest[7:]
    if path.exists():
        return
    if shutil.disk_usage(".").free < 2*size+4_000_000_000:
        raise RuntimeError("disk space")
    token=None
    issued=0
    guard=threading.Lock()
    def header():
        nonlocal issued,token
        with guard:
            if not token or time.monotonic()-issued>150:
                token=json.load(url.urlopen(f"https://ghcr.io/token?scope=repository:{REPO}:pull&service=ghcr.io",timeout=45))["token"]
                issued=time.monotonic()
            return "Bearer "+token
    chunks=range(0,size,CHUNK)
    print("START",digest[7:19],len(chunks),time.time(),flush=True)
    def part(start):
        end=min(start+CHUNK,size)-1
        expected=f"bytes {start}-{end}/{size}"
        for attempt in range(8):
            if path.exists():
                return
            try:
                request=url.Request("https://ghcr.io/v2/"+REPO+"/blobs/"+digest,
                    headers={"Authorization":header(),"Range":f"bytes={start}-{end}"})
                deadline=time.monotonic()+240
                with url.urlopen(request,timeout=75) as r:
                    if r.status!=206 or r.headers.get("Content-Range")!=expected:
                        raise ValueError("range")
                    n=start
                    while n<=end:
                        if time.monotonic()>deadline:
                            raise TimeoutError()
                        b=r.read(min(end+1-n,65536))
                        if not b or os.pwrite(f.fileno(),b,n)!=len(b):
                            raise IOError()
                        n+=len(b)
                return
            except Exception as e:
                if start==0:
                    print(type(e).__name__,getattr(e,"code",""),attempt,flush=True)
                time.sleep(attempt+1)
        raise RuntimeError(f"range {start}")
    with tempfile.TemporaryFile(dir=".") as f:
        with ThreadPoolExecutor(10) as pool:
            it=iter(chunks)
            pending=[pool.submit(part,n) for n in [next(it,None) for _ in range(12)] if n is not None]
            completed=0
            while pending:
                pending.pop(0).result()
                if path.exists():
                    return
                completed+=1
                if completed%32==1:
                    print("CHUNKS",completed,time.time(),flush=True)
                n=next(it,None)
                if n is not None:
                    pending.append(pool.submit(part,n))
        f.seek(0)
        h=sha256()
        for block in iter(lambda:f.read(1024*1024),b""):
            h.update(block)
        assert h.hexdigest()==digest[7:] and f.tell()==size
        f.seek(0)
        if not path.exists():
            sp.run(["ctr","-n","moby","content","ingest","--expected-size",str(size),"--expected-digest",digest,
                    "dynamic04-"+digest[7:]],stdin=f,check=True)
        print("VERIFIED",digest[7:19],time.time(),flush=True)


if __name__=="__main__":
    i=int(sys.argv[1])
    manifest=read(refs(i,0)[0].split("@")[1])
    if "manifests" in manifest:
        manifest=read(next(x["digest"] for x in manifest["manifests"] if x["platform"]["architecture"]=="amd64"))
    for prefix in sys.argv[2:]:
        items=[x for x in manifest["layers"] if x["digest"][7:].startswith(prefix)]
        assert len(items)==1
        fetch(items[0])
