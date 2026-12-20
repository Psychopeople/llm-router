"""Pinned, offline pytest for LiteLLM routing on a completed Linux worker.

The wheel's routing files must match the tagged source. Test dependencies
live only in an isolated temporary directory. The actual experiment venv is
never pip-installed into. No network interface other than private loopback.
"""
import argparse
import base64
from collections import Counter
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
import zipfile

COMMIT="ef776b97d4c4ceca1b03216800cffe9f94bb18a3"  # v1.113.2
LOCK="022de2e6e2147445d04115be9c3c4550c05ccfc477227a7c13835ba5b0e89c0a"
TESTS={
    "router_strategy/test_complexity_router.py":"af77dde933e4d51df26441b423dc39f0cc992aecc36adf936692bc0a41fe747b",
    "router_strategy/complexity_router/test_jev_classifier.py":"9be16ea19f73f25500fca8d307e14c9bc7770c3f66ccbdb0d86ac0fcc33ac2ee",
    "router_strategy/complexity_router/test_context_compaction.py":"fdafc8e1f903cc8f6d28915171d0fd07ba56dd6c4dec2d8100a5de0723045e52",
    "router_utils/test_reasoning_effort_capability.py":"93b9a741b0a49f7f9c87022e8d93a3975a401d4e9b1906a7d1641e4d4a38dad0",
    "conftest.py":"a83a59459efdc42ca6a13dad24f62f16f41e4b4afa7fbcf49deb86b7f25669b4",
    "redis/stores/router_session_pins_memory.py":"498188c5eda2122b8cd9d1fba04da96609e50a9688af29aca9112edda6cfab72",
}
BASELIBS="""pytest pytest-asyncio pytest-mock pytest-socket pytest-timeout respx
boto3 botocore jmespath s3transfer python-dateutil six urllib3 semantic-router
opentelemetry-api aurelio-sdk aiofiles requests-toolbelt tornado colorama colorlog
langfuse opentelemetry-exporter-otlp-proto-http opentelemetry-sdk
opentelemetry-proto opentelemetry-semantic-conventions opentelemetry-exporter-http-transport
opentelemetry-exporter-otlp-common opentelemetry-exporter-otlp-proto-common backoff
googleapis-common-protos wrapt fastapi starlette orjson websockets apscheduler tzlocal uvicorn python-multipart
pyjwt pynacl cffi pycparser cryptography redis semver fastapi-sso email-validator dnspython
expression mcp mcp-types sse-starlette oauthlib tomlkit restrictedpython
rq croniter prometheus-client httpx-sse casbin simpleeval sqlalchemy alembic mako""".split()
PASS_COUNTS={"test_complexity_router.py":1472,"test_context_compaction.py":102,
             "test_jev_classifier.py":161,"test_reasoning_effort_capability.py":107}


def require(expr,message):
    if not expr:
        raise ValueError("LiteLLM upstream: "+message)


def get(path,expected,url,fetch):
    if not path.is_file() and fetch:
        require(url.startswith(("https://files.pythonhosted.org/","https://raw.githubusercontent.com/BerriAI/litellm/"+COMMIT+"/")),
                "unexpected upstream")
        for retry in range(4):
            try:
                with urllib.request.urlopen(url,timeout=60) as stream:
                    data=stream.read(64*1024*1024)
                break
            except OSError:
                if retry==3:
                    raise
        require(sha256(data).hexdigest()==expected,"source digest "+path.name)
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open("xb") as f:
            f.write(data)
    require(path.is_file() and not path.is_symlink(),"missing input "+path.name+", run with --fetch")
    raw=path.read_bytes()
    require(sha256(raw).hexdigest()==expected,"wrong local digest "+path.name)
    return raw


def wheels(lock,locked_http):
    """Dependency pins come only from the verified upstream uv.lock."""
    expected=set(BASELIBS)
    if locked_http:
        expected.add("httpx")
    found={}
    require(sha256(lock).hexdigest()==LOCK,"uv.lock")
    for pkg in tomllib.loads(lock.decode())["package"]:
        if pkg["name"] not in expected:
            continue
        if pkg["name"]=="dnspython" and pkg["version"]!="2.9.2":
            continue
        for artifact in pkg["wheels"]:
            url=artifact["url"]
            name=url.rsplit("/",1)[-1]
            if not (name.endswith("none-any.whl") or
                    name.startswith(("tornado-6.6.1-cp311-abi3-manylinux","orjson-3.13.0-cp312-cp312-manylinux",
                                     "pynacl-1.6.2-cp38-abi3-manylinux2014","cryptography-50.0.0-cp311-abi3-manylinux2014",
                                     "cffi-2.0.0-cp312-cp312-manylinux2014"))
                    and name.endswith("x86_64.whl")):
                continue
            require(pkg["name"] not in found and artifact["hash"].startswith("sha256:"),"ambiguous wheel")
            found[pkg["name"]]=(name,artifact["hash"][7:],url)
    require(set(found)==expected,"wheel coverage")
    return found


def bundle(home,pins,fetch,locked_http):
    archive=io.BytesIO()
    def tagged(name,key):
        return get(home/name,key,"https://raw.githubusercontent.com/BerriAI/litellm/"+COMMIT+"/"+name,fetch)
    for name,key in pins.items():
        tagged("litellm/"+name,key)
    with zipfile.ZipFile(archive,"w") as out:
        lock=tagged("uv.lock",LOCK)
        out.writestr("uv.lock",lock)
        out.writestr("pins.json",json.dumps(pins))
        for file,key in TESTS.items():
            name="tests/unit/"+file
            out.writestr(name,tagged(name,key))
        for file,key,url in wheels(lock,locked_http).values():
            out.writestr("wheels/"+file,get(home/"wheels"/file,key,url,fetch))
    return archive.getvalue()


def inject(wheel,site):
    with zipfile.ZipFile(io.BytesIO(wheel)) as z:
        for entry in z.infolist():
            if entry.is_dir():continue
            dest=(site / entry.filename).resolve()
            require(dest.is_relative_to(site.resolve()) and not dest.exists() and
                    dest.suffix!=".pth" and entry.file_size<32_000_000,"unexpected wheel member")
            dest.parent.mkdir(exist_ok=True,parents=True)
            dest.write_bytes(z.read(entry))


def confirm_coverage(counts):
    require(dict(counts)=={(k,"passed"):v for k,v in PASS_COUNTS.items()},"wrong counts or skipped tests")


def run_worker(data,locked_http,probe):
    # Run by a wrapper already inside a new network namespace.
    import importlib.metadata as im
    require(sys.version_info[:2]==(3,12) and sys.platform=="linux" and
            os.uname().machine=="x86_64","requires 3.12 Linux x86-64")
    devices=[line.split(":",1)[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
    require(devices==["lo"] and os.stat("/proc/self/ns/net").st_ino!=os.stat("/proc/1/ns/net").st_ino,
            "unisolated network")
    subprocess.run(["/usr/sbin/ip","link","set","dev","lo","up"],check=True)
    library=im.distribution("litellm")
    require(library.version=="1.113.2","installed release")
    lib=Path(library.locate_file("litellm")).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="survey-litellm-") as tmp, zipfile.ZipFile(io.BytesIO(data)) as src:
        root=Path(tmp).resolve()
        env=root/"dependencies"
        for name,key in json.loads(src.read("pins.json")).items():
            require(sha256((lib/name).read_bytes()).hexdigest()==key,"installed source "+name)
        for rel,key in TESTS.items():
            name="tests/unit/"+rel
            raw=src.read(name)
            require(sha256(raw).hexdigest()==key,"test changed")
            dest=root/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(raw)
        for name,key,_ in wheels(src.read("uv.lock"),locked_http).values():
            raw=src.read("wheels/"+name)
            require(sha256(raw).hexdigest()==key,"wheel changed")
            inject(raw,env)
        # Only temporary import markers for the test fixture packages. No
        # changes to the tests, shared conftest, assertions or LiteLLM.
        for stem in ("tests","tests/unit","tests/unit/redis","tests/unit/redis/stores",
                     "tests/unit/router_strategy","tests/unit/router_strategy/complexity_router","tests/unit/router_utils"):
            (root/stem/"__init__.py").touch()
        os.environ.update(HOME=tmp,TMPDIR=tmp,XDG_CACHE_HOME=tmp,LITELLM_LOCAL_MODEL_COST_MAP="True",
                          PYTHON_DOTENV_DISABLED="1",PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                          AWS_EC2_METADATA_DISABLED="true",TOKENIZERS_PARALLELISM="false")
        os.chdir(tmp)
        sys.path[:0]=[tmp,str(env)]
        import pytest
        import httpx
        print("LiteLLM",library.version,"pytest",pytest.__version__,"httpx",httpx.__version__,flush=True)
        if probe:
            import litellm.proxy.proxy_server
            print("import checks only",flush=True)
            os.chdir("/")
            return 0
        class Stats:
            def __init__(self):
                self.cases={}
                self.report={}
                self.warnings=Counter()
            def pytest_warning_recorded(self,warning_message,when,nodeid,location):
                self.warnings[warning_message.category.__name__]+=1
            def pytest_runtest_logreport(self,report):
                path=report.nodeid.split("::",1)[0].rsplit("/",1)[-1]
                self.cases[report.nodeid]=path
                if report.when=="call" or report.failed or report.skipped:
                    self.report[report.nodeid]=report.outcome
        stats=Stats()
        args=["-q","--disable-warnings","--tb=short","-ra","-p","no:cacheprovider",
              "-o","asyncio_mode=auto","--timeout=50"]
        for name in ("pytest_asyncio.plugin","pytest_mock","pytest_socket","pytest_timeout","respx.plugin"):
            args.extend(("-p",name))
        code=pytest.main(args+["tests/unit"],plugins=[stats])
        require(Path(sys.modules["litellm"].__file__).parent.resolve()==lib,"replaced module")
        counts=Counter((stats.cases[k],v) for k,v in stats.report.items())
        print("WARNING TYPES",json.dumps(dict(stats.warnings),sort_keys=True),flush=True)
        print("SOURCE TESTS",json.dumps({f"{k} {v}":n for (k,v),n in counts.items()},sort_keys=True),flush=True)
        os.chdir("/")
        if code==0:
            confirm_coverage(counts)
        return int(code)


def local(node,fetch=False,locked_http=False,probe=False):
    from . import fleet,lite_boundary
    from dynamic.fleet import BASE
    require(node in (0,1,2,4),"worker")
    archive=bundle(fleet.CACHE/"lite-unit",lite_boundary.PINS,fetch,locked_http)
    binary=fleet.PY[node]
    code=base64.b64encode(Path(__file__).read_bytes()).decode()
    program='import base64;exec(compile(base64.b64decode("'+code+'"),"<lite-upstream>","exec"))'
    # No parent environment, inherited proxy, keys, container or active server.
    cmd=(f"cd {fleet.RUN}; test -f run.log; test ! -d /proc/$(cat run.pid); "
         f"python=$(cd {Path(binary).parent.as_posix()} && pwd -P)/python; "
         "cd /; env -i PATH=/usr/bin:/bin /usr/bin/unshare --net "
         f"nice -n 14 timeout -k 30s 1200s \"$python\" -BIu -c '{program}' {int(locked_http)} {int(probe)}")
    result=subprocess.run(fleet.ssh(node)+[f"set -e; umask 077; cd {BASE}; "+cmd],
                          input=archive,capture_output=True,timeout=1245)
    path=fleet.CACHE/("lite-upstream-"+str(node)+("-locked" if locked_http else "")+("-probe" if probe else "")+".log")
    path.write_bytes(result.stdout+b"\n"+result.stderr)
    print("exit",result.returncode,"diagnostic",path,flush=True)
    for line in result.stdout.decode(errors="replace").splitlines():
        if line.startswith(("SOURCE TESTS","WARNING TYPES")) or " passed" in line and len(line)<170:
            print(line)
    return result.returncode


if __name__=="__main__":
    if __package__:
        parser=argparse.ArgumentParser()
        parser.add_argument("node",type=int)
        parser.add_argument("--fetch",action="store_true")
        parser.add_argument("--locked-http",action="store_true")
        parser.add_argument("--probe",action="store_true")
        opts=parser.parse_args()
        raise SystemExit(local(opts.node,opts.fetch,opts.locked_http,opts.probe))
    raise SystemExit(run_worker(sys.stdin.buffer.read(),bool(int(sys.argv[1])),bool(int(sys.argv[2]))))
