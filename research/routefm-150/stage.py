"""Local verified layer cache for isolated worker pulls over unstable links."""
from images import repos, types, Public, root, server, http
import json, hashlib, threading, time, re, sys, concurrent.futures
from pathlib import Path

folder=root/"local"/"layers"
folder.mkdir(parents=True, exist_ok=True)
lock=threading.Lock()
guards={}
tokens={}
def auth(repo):
    tok,ts=tokens.get(repo,("",0))
    if time.monotonic()-ts>120 or not tok:
        tok=json.load(http.urlopen("https://auth.docker.io/token?service=registry.docker.io&scope=repository:"
                                  +repo+":pull", timeout=25))["token"]
        tokens[repo]=tok,time.monotonic()
    return tok

def fetch(repo,kind,digest):
    assert repo in repos and kind in ("manifests","blobs")
    assert re.fullmatch("sha256:[a-f0-9]{64}|latest",digest)
    name=folder/(digest.split(":")[-1] if digest!="latest" else repo.split("/")[1])
    with lock:
        guard=guards.setdefault(name,threading.Lock())
    with guard:
        if name.exists():return name
        part=Path(str(name)+".part")
        for attempt in range(10):
            try:
                headers={"Authorization":"Bearer "+auth(repo),"Accept":types}
                if kind=="blobs" and part.exists():
                    headers["Range"]=f"bytes={part.stat().st_size}-"
                req=http.Request(f"https://registry-1.docker.io/v2/{repo}/{kind}/{digest}",headers=headers)
                with http.build_opener(Public).open(req,timeout=60) as r:
                    total=int(r.headers.get("Content-Length",-1))
                    mode="ab" if r.status==206 else "wb"
                    got=0
                    with part.open(mode) as f:
                        while block:=r.read(128*1024):
                            f.write(block)
                            got+=len(block)
                    if total!=-1 and got!=total:raise OSError("truncated")
                    expected=r.headers["Docker-Content-Digest"] if digest=="latest" else digest
                with part.open("rb") as f:
                    if "sha256:"+hashlib.file_digest(f,"sha256").hexdigest()!=expected:
                        part.unlink()
                        raise ValueError("checksum")
                part.replace(name)
                print("STAGED",name.name,name.stat().st_size,flush=True)
                return name
            except Exception as e:
                print(type(e).__name__,repo,digest,attempt,flush=True)
                time.sleep(min(25,3+attempt*3))
        raise RuntimeError(digest)

class Handler(server.BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.do_GET()
    def do_GET(self):
        if self.path=="/v2/":
            self.send_response(200)
            self.end_headers()
            return
        m=re.fullmatch(r"/v2/(swebench/[^/]+)/(manifests|blobs)/(latest|sha256:[a-f0-9]{64})",self.path)
        if not m or m[1] not in repos:return self.send_error(404)
        try:
            p=fetch(*m.groups())
            size=p.stat().st_size
            offset=int(self.headers.get("Range","bytes=0-").split("=")[1].split("-")[0])
            self.send_response(206 if offset else 200)
            if offset:self.send_header("Content-Range",f"bytes {offset}-{size-1}/{size}")
            self.send_header("Content-Length",str(size-offset))
            if m[2]=="manifests":
                raw=p.read_bytes()
                self.send_header("Content-Type",json.loads(raw)["mediaType"])
                self.send_header("Docker-Content-Digest","sha256:"+hashlib.sha256(raw).hexdigest())
            else:self.send_header("Content-Type","application/octet-stream")
            self.end_headers()
            if self.command=="GET":
                with p.open("rb") as f:
                    f.seek(offset)
                    while block:=f.read(128*1024):self.wfile.write(block)
        except OSError:return

def prime(task):
    repo="swebench/sweb.eval.x86_64."+task.replace("__","_1776_")
    def content(ref):
        return json.loads(fetch(repo,"manifests",ref).read_bytes())
    item=content("latest")
    if "manifests" in item:
        item=content(next(v["digest"] for v in item["manifests"] if v["platform"]["architecture"]=="amd64"))
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda l:fetch(repo,"blobs",l["digest"]),[item["config"],*item["layers"]]))

if __name__=="__main__":
    if len(sys.argv)>1:
        for t in sys.argv[1:]:prime(t)
    else:
        srv=server.ThreadingHTTPServer(("127.0.0.1",28472),Handler)
        srv.timeout=2
        while not (root/"local"/"end-images").exists():srv.handle_request()
