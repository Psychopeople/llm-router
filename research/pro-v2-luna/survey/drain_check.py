"""Execute both relay lifecycles on synthetic workers in a loopback-only Linux namespace."""
from contextlib import contextmanager
from hashlib import sha256
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROUTING = """
import http.client,json
def post(port,path,data):
    assert port==28707 and path in ("/workflow/start","/workflow/finish")
    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=4)
    conn.request("POST",path,json.dumps(data))
    result=conn.getresponse()
    assert result.status==200
    return json.load(result)
"""

WORKER = """
from hashlib import sha256
from pathlib import Path
import sys,json,http.client,time
_, mode, arm, i, image = sys.argv
assert i=="0" and image=="fixture"
d=Path("runs",arm,"fixture")
d.mkdir(parents=True,exist_ok=True)
if mode=="generate":
    (d/"ready").touch()
    deadline=time.monotonic()+20
    while not Path("allow").exists():
        assert time.monotonic()<deadline
        time.sleep(.02)
    conn=http.client.HTTPConnection("127.0.0.1",28708,timeout=4)
    try:
        conn.request("POST","/v1/chat/completions",arm.encode(),
                     {"X-Router-Calibration-Id":sha256(arm.encode()).hexdigest()[:32]})
        result=conn.getresponse()
        assert result.status==200 and json.load(result)=={"arm":arm}
    except ConnectionRefusedError:
        (d/"refused").touch()
        raise
    (d/"attempts.jsonl").write_text(json.dumps({"effort":"low"}))
    (d/"model.patch").write_bytes(b"fake")
    (d/"generated.json").write_text("{}")
elif mode=="verify":
    assert (d/"generated.json").exists()
    (d/"verifier").mkdir()
    (d/"verifier/reward.txt").write_text("1")
    (d/"done.json").write_text(json.dumps(dict(sha256=sha256(b"fake").hexdigest(),resolved=1,estimated_nano=0)))
else:
    raise AssertionError(mode)
"""


def require(ok, what):
    if not ok:
        raise ValueError("drain test: "+what)


def until(predicate, name, timeout=12):
    end = time.monotonic()+timeout
    while not predicate():
        if time.monotonic()>end:
            raise RuntimeError("timeout: "+name)
        time.sleep(.03)


def listening():
    with socket.socket() as conn:
        conn.settimeout(.5)
        return conn.connect_ex(("127.0.0.1",28708))==0


@contextmanager
def loopback(root, scenario, calls):
    class Gateway(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def reply(self,x):
            b = json.dumps(x).encode()
            self.send_response(200)
            self.send_header("Content-Length",str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            require(self.path=="/health", "unexpected probe")
            self.reply({"ready":True})

        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            require(self.server.server_port==28707, "unknown destination")
            if self.path=="/v1/chat/completions":
                require(self.headers.get("X-Router-Calibration-Id")==sha256(data).hexdigest()[:32], "relay id")
                calls.append(data.decode())
                return self.reply({"arm":data.decode()})
            if self.path=="/workflow/start":
                require(json.loads(data)=={"index":0}, "lease")
                if scenario=="race":
                    (root/"stop").touch()
                return self.reply(dict(index=0,wait=scenario=="pair",decision=dict(effort="low")))
            require(self.path=="/workflow/finish", "unexpected target")
            body = json.loads(data)
            require(body==dict(index=0,feedback=dict(effort="low",solved=1,usd=0),
                               patch=sha256(b"fake").hexdigest()),"feedback")
            calls.append("feedback")
            self.reply(dict(sequence=1,feedback=body["feedback"]))

    servers = []
    try:
        for port in (28707,28709):
            srv = ThreadingHTTPServer(("127.0.0.1",port),Gateway)
            servers.append(srv)
            threading.Thread(target=srv.serve_forever,args=(.05,),daemon=True).start()
        yield
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()


def scenario(src, arms, name, guarded):
    import fcntl
    with tempfile.TemporaryDirectory(prefix="survey-drain-") as home:
        root = Path(home)/"job"
        root.mkdir()
        (root.parent/"cases.json").write_text('[{"id":"fixture"}]')
        fixtures = {"queue.json":"[0]", "full":"", "worker05.py":WORKER, "routing.py":ROUTING,
                    "smoke.log":"".join("SMOKE OK "+a+" fixture\n" for a in arms),
                    "images.py":"def load(*args):return 'fixture'\ndef release(*args):pass\n",
                    "plan.py":"ARMS="+repr(arms)+"\nJEV=('classifier','dual','saving','complexity')\n"}
        for file, text in (src|fixtures).items():
            (root/file).write_text(text)
        def marker(a,m):
            return root/"runs"/a/"fixture"/m
        for a in set(arms)-{"adaptive","task","complexity"}:
            p = marker(a,"done.json")
            p.parent.mkdir(parents=True)
            p.write_text("{}")
        calls = []
        expected = {"adaptive"} if name=="race" else {"complexity","task" if name=="pair" else "adaptive"}
        with loopback(root,name,calls), (root/"defer.lock").open("a") as gate:
            if name=="feedback":
                fcntl.flock(gate,fcntl.LOCK_EX)
            proc = subprocess.Popen([sys.executable,"-B","-u","run05.py","1"],cwd=root,
                    stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                    env=dict(PATH=os.environ["PATH"],HOME=home,PYTHONDONTWRITEBYTECODE="1"))
            try:
                until(lambda:all(marker(a,"ready").exists() for a in expected),"in-flight work")
                flag = root/("pause" if name=="pause" else "stop")
                if name=="race":
                    require(flag.exists(),"stop inside lease")
                else:
                    flag.touch()
                if not guarded:
                    until(lambda:not listening(),"old relay shutdown")
                else:
                    # An idle relay must not shut down at its next one-second check.
                    until(listening,"ready relay")
                    time.sleep(1.15)
                    require(listening(),"relay stopped before responses")
                (root/"allow").touch()
                if guarded:
                    until(lambda:all(marker(a,"done.json").is_file() for a in expected),"admitted grades")
                    if name!="pair":
                        until(lambda:(root/"0.sent").is_file(),"acknowledged feedback")
                    if name=="feedback":
                        require(proc.poll() is None and listening(),"deferred worker still owns lock")
                        fcntl.flock(gate,fcntl.LOCK_UN)
                    if name=="pause":
                        require(proc.poll() is None and not marker("task","ready").exists(),"pause")
                        flag.unlink()
                        expected.add("task")
                code = proc.wait(timeout=14)
                if guarded:
                    require(code==0 and sorted(calls)==sorted(list(expected)+(["feedback"] if "adaptive" in expected else [])),
                            "exactly once "+name)
                    require(all(marker(a,"done.json").is_file()==(a in expected)
                            for a in ("complexity","task","adaptive")),"new work after stop")
                else:
                    require(not calls and all(marker(a,"refused").exists() for a in expected),"original symptom")
                require(not listening(),"orphan relay")
                return dict(name=name, guarded=guarded, accepted=len(calls)-calls.count("feedback"),
                            feedback=calls.count("feedback"), refused=0 if guarded else len(expected))
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.communicate(timeout=5)


def test(payload):
    require(socket.if_nameindex()==[(1,"lo")],"network namespace must have loopback only")
    return [scenario(payload["original"],payload["arms"],"pair",False)]+[
        scenario(payload["guarded"],payload["arms"],name,True) for name in ("pair","feedback","race","pause")]


def main(nodes):
    from concurrent.futures import ThreadPoolExecutor
    from .plan import ARMS, WORKERS
    from .fleet import remote, PY, RUN
    from .safe_drain import adapt, original
    import base64
    import gzip
    require(nodes and len(set(nodes))==len(nodes) and set(nodes)<=set(WORKERS),"node ids")
    src = original()
    inputs = json.dumps(dict(original=src,guarded=adapt(src),arms=ARMS)).encode()
    code = base64.b64encode(gzip.compress(Path(__file__).read_bytes())).decode()
    def send(n):
        cmd = f"""cd {RUN} && timeout 150s unshare --net -- sh -ec 'ip link set lo up; exec {PY[n]} -IB -c "$1"' check 'import base64,gzip;exec(gzip.decompress(base64.b64decode("{code}")))'"""
        result = json.loads(remote(n,cmd,inputs))
        print(n,[(r["name"],r["guarded"],r["accepted"],r["feedback"],r["refused"]) for r in result],flush=True)
        return result
    with ThreadPoolExecutor(max_workers=len(nodes)) as pool:
        outcomes = list(pool.map(send,nodes))
        require(all(x==outcomes[0] for x in outcomes),"different worker results")


if __name__=="__main__":
    if __package__:
        main([int(x) for x in sys.argv[1:]] or [4])
    else:
        print(json.dumps(test(json.load(sys.stdin))))
