"""Optional operator-side range cache for one exceptionally slow public, pinned OCI layer."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import sys
import time
from urllib import request

from .fleet import CACHE, RUN, HERE, pack, remote

REPO="scaleapi/swe-bench_pro-v2"
BLOCK=4*1024*1024


def relay(node,i,prefix):
    assert len(prefix)>=9 and all(c in "0123456789abcdef" for c in prefix)
    script=f"""
import layer, json
m=layer.read(layer.refs({i},0)[0].split("@")[1])
if "manifests" in m:
    m=layer.read(next(x["digest"] for x in m["manifests"] if x["platform"]["architecture"]=="amd64"))
item,=[x for x in m["layers"] if x["digest"][7:].startswith("{prefix}")]
print(json.dumps(item))
"""
    wd="cd "+RUN+";"
    remote(node,wd+"tar xzf -",pack([HERE/"layer.py"]))
    item=json.loads(remote(node,wd+"python3 -B -",script.encode()))
    size,digest=item["size"],item["digest"]
    print("BEGIN",node,i,digest,size,flush=True)
    assert digest=="sha256:"+digest[7:] and len(digest)==71 and all(c in "0123456789abcdef" for c in digest[7:])
    remote_dir="transfer-"+digest[7:19]
    folder=CACHE/remote_dir
    folder.mkdir(exist_ok=True)
    if remote(node,wd+f"mkdir -p {remote_dir}; test -f /var/lib/containerd/io.containerd.content.v1.content/blobs/sha256/{digest[7:]} && echo have || true").strip():
        return

    def fetch(start):
        path=folder/f"{start:012d}"
        end=min(start+BLOCK,size)-1
        if path.exists() and path.stat().st_size==end-start+1:
            return path
        for n in range(8):
            try:
                req=request.Request("https://ghcr.io/v2/"+REPO+"/blobs/"+digest,
                        headers={"Range":f"bytes={start}-{end}","Authorization":"Bearer "+token})
                with request.urlopen(req,timeout=20) as f:
                    if f.status!=206 or f.headers.get("Content-Range")!=f"bytes {start}-{end}/{size}":
                        raise ValueError("range")
                    data=f.read(end-start+1)
                    assert len(data)==end-start+1
                path.write_bytes(data)
                return path
            except Exception as e:
                print("RETRY",start,n,type(e).__name__,getattr(e,"code",""),flush=True)
                time.sleep(min(n+1,6))
        raise RuntimeError(start)

    def send(offset,block):
        p=remote_dir+f"/{offset:012d}"
        h=sha256(block).hexdigest()
        remote(node,wd+f"cat >{p}.tmp;echo '{h}  {p}.tmp'|sha256sum -c -;mv {p}.tmp {p}",block)
        print("SENT",offset,len(block),time.time(),flush=True)

    chunks=list(range(0,size,BLOCK))
    h=sha256()
    with ThreadPoolExecutor(2) as uploads, ThreadPoolExecutor(8) as pool:
        pending=[]
        for base in range(0,len(chunks),64):
            with request.urlopen(f"https://ghcr.io/token?scope=repository:{REPO}:pull&service=ghcr.io",timeout=20) as r:
                token=json.load(r)["token"]
            batch=chunks[base:base+64]
            jobs=[pool.submit(fetch,k) for k in batch]
            for off in range(0,len(jobs),8):
                data=b"".join(j.result().read_bytes() for j in jobs[off:off+8])
                h.update(data)
                if len(pending)>=3:
                    pending.pop(0).result()
                pending.append(uploads.submit(send,batch[off],data))
        for x in pending:
            x.result()
    assert h.hexdigest()==digest[7:]
    print("INGEST",time.time(),flush=True)
    remote(node,wd+f"cd {remote_dir};cat [0-9]* | ctr -n moby content ingest --expected-size {size} --expected-digest {digest} dynamic04-relay-{digest[7:]}")
    print("VERIFIED",digest,time.time(),flush=True)


if __name__=="__main__":
    relay(int(sys.argv[1]),int(sys.argv[2]),sys.argv[3])
