"""Single host queue. Never remove pre-existing Docker images or edit daemon settings."""
import concurrent.futures, fcntl, json, os, shutil, subprocess, sys, time
from pathlib import Path
os.umask(0o077)
host, phase = sys.argv[1:3]
lock = open("logs/queue.lock","a")
fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
assert phase in ("profile","test")
arms = ("low","medium","high")
def complete(t,part="scores"):
    return all((Path(part)/a/(t+".json" if part=="scores" else t+"/result.json")).exists() for a in arms)
def docker_id(name):
    p = subprocess.run(["docker","image","inspect","--format","{{.Id}}",name],capture_output=True,text=True)
    return p.stdout.strip() if p.returncode==0 else None
def get(c):
    t = c["issue"]
    name = "swebench/sweb.eval.x86_64."+t.replace("__","_1776_")+":latest"
    if docker_id(name):
        return True
    if c["image"] or shutil.disk_usage(".").free<2400*1024**2:
        return False
    refs = ["127.0.0.1:"+port+"/"+name for port in ("28472","28476")]
    if Path("pins.json").is_file():
        digest=json.loads(Path("pins.json").read_bytes())[t]
        assert len(digest)==64 and all(ch in "0123456789abcdef" for ch in digest)
        ref="docker.1ms.run/"+name.split(":")[0]+"@sha256:"+digest
        if not docker_id(ref):
            with open("logs/"+t+".mirror","ab") as log:
                subprocess.run(["timeout","900","docker","pull","--platform","linux/amd64",ref],
                               stdout=log,stderr=subprocess.STDOUT)
        refs=[ref]
    elif not docker_id(refs[0]):
        with open("logs/"+t+".pull","ab") as log:
            for n in range(3):
                if Path("pause").exists():return False
                p = subprocess.run(["ctr","-n","moby","images","pull","--local","--plain-http",
                        "--platform","linux/amd64",refs[1]],stdout=subprocess.DEVNULL,stderr=log)
                if not p.returncode:
                    break
                time.sleep(12)
    for ref in refs:
        ident = docker_id(ref)
        if ident and not docker_id(name):
            subprocess.run(["docker","tag",ref,name],check=True)
            with open("logs/staged.jsonl","a") as f:
                print(json.dumps([t,ident,ref,name]),file=f)
            return True
    return bool(docker_id(name))
def work(stage,ids):
    if not ids:return
    print(stage,ids,time.time(),flush=True)
    with open("logs/"+stage+".log","a") as out:
        p=subprocess.run(["runtime/swe/bin/python","-Bu","worker.py",host,stage,*ids],
                     stdin=subprocess.DEVNULL,stdout=out,stderr=subprocess.STDOUT)
    print("EXIT",stage,p.returncode,flush=True)
def stage_images(cases):
    for c in cases:
        if Path("pause").exists():return
        if not c["image"] and not complete(c["issue"]):
            while shutil.disk_usage(".").free<2500*1024**2:
                if Path("pause").exists():return
                time.sleep(30)
            for trial in range(5):
                if Path("pause").exists():return
                if get(c):break
                print("IMAGE RETRY",c["issue"],trial,flush=True)
                time.sleep(20)
            else:
                print("IMAGE ERROR",c["issue"],flush=True)
                continue
            print("IMAGE",c["issue"],flush=True)

cases = [c for c in json.loads(Path("cases.json").read_bytes()) if c["host"]==host and c["split"]==phase
         and not complete(c["issue"]) and (len(sys.argv)==3 or c["issue"] in sys.argv[3:])]
if Path.cwd().name=="routefm150-original":
    prior=json.loads(Path("prior.json").read_bytes())
    cases=[c for c in cases if c["issue"] not in prior]
cases.sort(key=lambda c:(not bool(c["image"]),c["version"]))
with concurrent.futures.ThreadPoolExecutor(2) as pool:
    loader=pool.submit(stage_images,cases.copy())
    grading=[]
    attempts={}
    stalls=0
    while cases and not Path("pause").exists():
        available=[c for c in cases if docker_id("swebench/sweb.eval.x86_64."+c["issue"].replace("__","_1776_")+":latest")]
        if not available:
            if loader.done():break
            time.sleep(10)
            continue
        selected = available[:2]
        ids=[c["issue"] for c in selected]
        missing=[t for t in ids if not complete(t,"runs")]
        if missing:
            if Path.cwd().name=="routefm150-original" and subprocess.call(
                ["curl","-fsS","--max-time","15","http://127.0.0.1:28553/health"],stdout=subprocess.DEVNULL):
                time.sleep(20)
                continue
            work(phase,missing)
        good=[t for t in ids if complete(t,"runs")]
        if good: grading.append(pool.submit(work,"score",good))
        for c in selected:
            cases.remove(c)
            t=c['issue']
            attempts[t]=attempts.get(t,0)+1
            if t not in good and attempts[t]<4:cases.append(c)
        stalls=0 if good else stalls+1
        if stalls>=3:
            print("CHECK ERRORS",ids,flush=True)
            break
    for f in grading:f.result()
    print("PENDING",[c["issue"] for c in cases],flush=True)
    loader.result()
