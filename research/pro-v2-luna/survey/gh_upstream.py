"""Pinned AWF Jest and gh-aw Vitest suites, without package scripts or API access."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest, new, sha256
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import urllib.request
import zipfile

from . import gh_native as gh, gh_pipeline_build as build

LOCK="e91fefd321e83ab3af8d05be4970ce37d7441394882b2a32dcd5d52aab4e559f"
PREFIX="gh-aw-firewall-"+gh.AWF+"/"
PROXY="containers/api-proxy/"
MIRROR="https://packagefeedproxy.microsoft.io/npm/"


def require(ok,reason):
    if not ok:
        raise ValueError("AWF original tests: "+reason)


def sources():
    data=(gh.root()/"awf.tar.gz").read_bytes()
    require(sha256(data).hexdigest()==build.ARCHIVE,"wrong release")
    files={}
    with tarfile.open(fileobj=io.BytesIO(data)) as source:
        for item in source:
            if not item.isfile():continue
            rel=item.name.removeprefix(PREFIX)
            if rel.startswith((PROXY,"shared/model-information/")):
                require(rel not in files and ".." not in rel.split("/") and item.size<24_000_000, "member")
                files[rel]=source.extractfile(item).read()
    require(sha256(files[PROXY+"package-lock.json"]).hexdigest()==LOCK,"npm lock")
    require(sha256(files[PROXY+"adaptive-select.js"]).hexdigest()==gh.JS["adaptive-select.js"],"selector")
    return files


def linux(lock):
    deps=json.loads(lock)["packages"]
    require(sha256(lock).hexdigest()==LOCK and len(deps)==340,"dependency set")
    return {name:rec for name,rec in deps.items() if name and
            "linux" in rec.get("os",["linux"]) and "x64" in rec.get("cpu",["x64"])
            and "glibc" in rec.get("libc",["glibc"])}


HISTORY="actions/setup/js/"
HISTORY_LOCK="bc4dd221eb458f5e87d09814cbdaed5e30cb05653e752d37fdafcad66925147e"
HISTORY_SOURCE="081e3052cd06ebf618a9b00d80b35efa011624d52c87c46252d7bd12a8a7528a"
HISTORY_TESTS=["routing_history.test.cjs","prepare_routing_history.test.cjs","routing_save_guard.test.cjs"]


def history_deps(lock):
    require(sha256(lock).hexdigest()==HISTORY_LOCK,"history lock")
    deps=json.loads(lock)["packages"]
    todo=["node_modules/"+n for n in ("vitest","vite","@types/node","ajv")]
    result={}
    while todo:
        key=todo.pop()
        if key in result:continue
        rec=deps[key]
        if "linux" not in rec.get("os",["linux"]) or "x64" not in rec.get("cpu",["x64"]):
            continue
        if "musl" in key:continue
        url=rec["resolved"]
        require(url.startswith("https://registry.npmjs.org/"),"unexpected history source")
        result[key]=rec
        for dep in set(rec.get("dependencies",{}))|set(rec.get("optionalDependencies",{})):
            scope=key
            while True:
                local=(scope+"/" if scope else "")+"node_modules/"+dep
                if local in deps:
                    todo.append(local)
                    break
                if not scope:
                    require(dep in rec.get("optionalDependencies",{}),"missing "+dep)
                    break
                scope=scope.rpartition("/node_modules/")[0]
    return dict(sorted(result.items()))


def npm(record,fetch=False):
    algo,encoded=record["integrity"].split("-",1)
    require(algo in ("sha1","sha512"),"integrity format")
    expected=base64.b64decode(encoded,validate=True)
    base=MIRROR if record["resolved"].startswith(MIRROR) else "https://registry.npmjs.org/"
    tail=record["resolved"].removeprefix(base)
    require(record["resolved"]==base+tail and ".." not in tail and
            re.fullmatch(r"[@\w./+-]+/-/[\w.+-]+\.tgz",tail),"unexpected tarball")
    path=build.PACKAGES/(expected.hex()+".tgz")
    require(not path.is_symlink(),"redirected cache")
    if not path.is_file() and fetch:
        for retry in range(3):
            try:
                with urllib.request.urlopen("https://registry.npmjs.org/"+tail,timeout=40) as resp:
                    data=resp.read(24_000_001)
                break
            except OSError:
                if retry==2:raise
        require(len(data)<=24_000_000 and new(algo,data).digest()==expected,"registry digest "+tail)
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open("xb") as f:f.write(data)
    require(path.is_file(),"missing "+tail+", use --fetch")
    data=path.read_bytes()
    require(new(algo,data).digest()==expected,"local package digest "+tail)
    return path.name,data


def collect(deps,fetch):
    records={rec["integrity"]:rec for rec in deps.values()}
    with ThreadPoolExecutor(max_workers=7) as pool:
        files=dict(pool.map(lambda rec:npm(rec,fetch),records.values()))
    digest=sha256("".join(k+" "+sha256(v).hexdigest()+"\n" for k,v in sorted(files.items())).encode()).hexdigest()
    print(len(deps),"Linux dependencies,",len(files),"archives,",sum(map(len,files.values())),"bytes",digest,flush=True)
    return files,digest


JEST_PINS="aa8db576c9c24101eaa3a21cad6be91c65a7034e5b28c653de2d684357f9101c"
SUITES={
    "firewall":(1001,"669b050c25a6fa0e3ea3ffafa2c614e25ebd07a5ffd5e0af2c689f61e33a91a0"),
    "history":(295,"d80ef10dd0ab48b5e1dab4daeae75db722d77ffca08c8a99886d3c5eb12f6e75"),
}


def prepare(files,folder,cases,deps,expected,fetch):
    artifacts,digest=collect(deps,fetch)
    require(digest==expected,"Node dependency set")
    paths={name:base64.b64decode(rec["integrity"].split("-",1)[1],validate=True).hex()+".tgz"
           for name,rec in deps.items()}
    config=dict(folder=folder.rstrip("/"),cases=sorted(cases),deps=paths)
    dest=io.BytesIO()
    with zipfile.ZipFile(dest,"w",compresslevel=3) as archive:
        archive.writestr("config",json.dumps(config))
        for rel,raw in files.items():
            archive.writestr("repo/"+rel,raw,compress_type=zipfile.ZIP_DEFLATED)
        for name,raw in artifacts.items():
            archive.writestr("packages/"+name,raw)
    return dest.getvalue()


def totals(result,name,cases):
    n,digest=SUITES[name]
    data=json.dumps(result["counts"],sort_keys=True,separators=(",",":")).encode()
    require(set(result["counts"])==set(cases) and result["suites"]==len(cases) and
            sum(result["counts"].values())==result["passed"]==n and sha256(data).hexdigest()==digest,
            "changed case or suite count")


def run(data,name,cases):
    from . import fleet
    from dynamic.fleet import BASE
    node=0
    program=base64.b64encode(Path(__file__).with_name("gh_test_host.py").read_bytes()).decode()
    cmd=(f"set -eu; umask 077; cd {BASE}/{fleet.RUN}; test -f run.log; test ! -d /proc/$(cat run.pid); "
         'bin=$(realpath node); cd /; env -i PATH=/usr/bin:/bin /usr/bin/unshare --net '
         f'nice -n 15 timeout -k 20s 600s python3 -BIu -c \'import base64;exec(base64.b64decode("{program}"))\' "$bin"')
    proc=subprocess.run(fleet.ssh(node)+[cmd],input=data,capture_output=True,timeout=680)
    local=fleet.CACHE/("source-"+name+".log")
    local.write_bytes(proc.stdout+b"\n"+proc.stderr)
    print("exit",proc.returncode,"diagnostic",local)
    require(proc.returncode==0,"isolated suite failed")
    result=json.loads(proc.stdout)
    totals(result,name,cases)
    print(name,result["suites"],"suites,",result["passed"],"assertion cases",flush=True)
    return result


def firewall(fetch=False):
    files=sources()
    cases=[name[len(PROXY):] for name in files if name.startswith(PROXY) and
           re.fullmatch(r"(adaptive-select|routing-[\w.-]+|server\.routing)\.test\.js",name[len(PROXY):])]
    require(len(cases)==33,"AWF suite list")
    bundle=prepare(files,PROXY,cases,linux(files[PROXY+"package-lock.json"]),JEST_PINS,fetch)
    return run(bundle,"firewall",cases)


HISTORY_PINS="0a7ed75d7597f6dda02d035c90fa255d9901bc98e05614d6c1cd81a55e7d9f50"


def history_sources():
    prefix="gh-aw-"+gh.GH_AW+"/"
    archive=gh.root().parent/"gh-aw.tar.gz"
    with archive.open("rb") as f:
        require(file_digest(f,"sha256").hexdigest()==HISTORY_SOURCE,"history archive")
        f.seek(0)
        files={}
        with tarfile.open(fileobj=f,mode="r|gz") as tar:
            for m in tar:
                if not m.isfile() or not m.name.startswith(prefix):continue
                rel=m.name[len(prefix):]
                if rel!="scripts/work-queue-cli-vitest-setup.mjs":
                    if not rel.startswith(HISTORY):continue
                    file=rel[len(HISTORY):]
                    if file.endswith(".test.cjs") and file not in HISTORY_TESTS:continue
                    if not file.endswith((".cjs",".json",".js",".mjs")):continue
                require(rel not in files and ".." not in rel.split("/") and m.size<24_000_000,"history file")
                files[rel]=tar.extractfile(m).read()
    for name,key in gh.JS.items():
        if name.endswith(".cjs"):
            require(sha256(files[HISTORY+name]).hexdigest()==key,"history module "+name)
    return files


def history(fetch=False):
    files=history_sources()
    deps=history_deps(files[HISTORY+"package-lock.json"])
    bundle=prepare(files,HISTORY,HISTORY_TESTS,deps,HISTORY_PINS,fetch)
    return run(bundle,"history",HISTORY_TESTS)


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--fetch",action="store_true")
    ap.add_argument("--only",choices=["firewall","history"])
    opts=ap.parse_args()
    if opts.only!="history":firewall(opts.fetch)
    if opts.only!="firewall":history(opts.fetch)
