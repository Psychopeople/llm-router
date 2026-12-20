"""Opt-in launcher. Reuse the frozen worker, verifier, router binary and gateway."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import sys

from dynamic import fleet as base
from policy06 import fleet as prev
from policy07 import bundle
from .plan import ARMS, CACHE, CASES, HERE, QUEUES, RUN


def package(node):
    files = bundle.package(node)
    files["queue.json"] = json.dumps(QUEUES[node]).encode()
    files["decision.py"] = (HERE/"decision.py").read_bytes()
    for name in ("run04.py", "worker04.py"):
        source = prev.replace_once(files[name].decode(), repr(bundle.ARMS), repr(ARMS))
        if name == "worker04.py":
            if source.count("Decisions(arm,here)") != 2:
                raise ValueError("Unexpected worker")
            source = source.replace("Decisions(arm,here)", 'Decisions(arm,here,"check" if mode=="smoke" else task)')
            source = prev.replace_once(source, 'levels==["low","medium","high","medium"]',
                                       'levels==(["low","medium","high","medium"] if arm=="bidir" '
                                       'else ["low","high","high","high"])')
        elif node == 0:
            source = prev.replace_once(source, "ThreadPoolExecutor(3)", "ThreadPoolExecutor(2)")
        files[name] = source.encode()
        compile(source, name, "exec")
    files["sources.sha256"] = "".join(f"{sha256(data).hexdigest()}  {name}\n"
                                     for name, data in sorted(files.items())).encode()
    return files


def setup():
    CACHE.mkdir(exist_ok=True, parents=True)
    base.RUN, base.CACHE, base.QUEUES = RUN, CACHE, QUEUES
    prev.ROOT_CMD, prev.ARMS, prev.CACHE = f"cd {RUN};", ARMS, CACHE


def job(i, stage, packages):
    py = "/root/swe-venv/bin/python" if not i else "../runtime/swe/bin/python"
    root = f"cd {RUN};"
    if stage == "deploy":
        cmd = root + "test ! -f run.pid; test ! -d runs;"
        for name, digest in (("cases.json", prev.CASES_SHA), ("pins.json", prev.PINS_SHA),
                             ("mini.yaml", prev.TEMPLATE_SHA), ("worker_compare.py", prev.WORKER_SHA)):
            cmd += f"echo '{digest}  ../{name}' | sha256sum -c - >/dev/null;"
        cmd += ("tar xzf -;sha256sum -c sources.sha256 >/dev/null;"
                f"for a in {' '.join(ARMS)};do {py} -Bu worker04.py smoke $a >smoke-$a.log 2>&1 || "
                "{ tail -10 smoke-$a.log >&2;exit 1; };tail -1 smoke-$a.log;done")
        out = base.remote(i, cmd, packages[i])
    elif stage == "start":
        port = 28697 if i else 28696
        cmd = (root + "test ! -e run.pid;test ! -e stop;test ! -e pause;sha256sum -c sources.sha256 >/dev/null;"
               f"curl -fsS --max-time 12 http://127.0.0.1:{port}/health | "
               """python3 -c 'import json,sys;assert json.load(sys.stdin)==dict(ready=True,smoke=False)';"""
               "mkdir started;"
               f"nohup {py} -Bu run04.py {i} </dev/null >>run.log 2>&1 & echo $!")
        out = base.remote(i, cmd)
    elif stage == "verify-sources":
        expected = sha256(packages[i]).hexdigest()
        out = base.remote(i, root + f"echo '{expected}  sources.sha256' | sha256sum -c -;"
                          "sha256sum -c sources.sha256 >/dev/null;tail -1 run.log")
    elif stage == "finish":
        if i != 0:
            raise ValueError("Only node 0 hosts the gateway")
        for node in range(5):
            checks = "".join(f"test -s runs/{arm}/{CASES[index]['id']}/done.json;"
                             for index in QUEUES[node] for arm in ARMS)
            base.remote(node, root + "test ! -d /proc/$(cat run.pid);" + checks)
        out = base.remote(0, root + 'pid=$(cat gateway.pid);test "$(readlink /proc/$pid/cwd)" = '
                          f"'{base.BASE}';tr '\\0' ' ' </proc/$pid/cmdline | grep -q 'gateway04.py live';"
                          "kill -TERM $pid;echo stopped")
        (CACHE/"stop").touch()
    elif stage in ("snapshot", "gateway", "check-gateway", "tunnel", "link", "prefetch", "status"):
        return prev.job(i, stage)
    else:
        raise ValueError(stage)
    print(i, out.decode().strip(), flush=True)


def main():
    setup()
    stage = sys.argv[1]
    nodes = list(map(int, sys.argv[2:])) or list(range(5))
    if stage in {"gateway", "check-gateway", "finish"} and nodes != [0]:
        raise ValueError("Specify node 0")
    # Build sequentially because the previous bundler temporarily patches its arm names.
    packages = {}
    if stage in ("deploy", "verify-sources"):
        for i in nodes:
            files = package(i)
            packages[i] = bundle.compress(files) if stage == "deploy" else files["sources.sha256"]
        (CACHE/"router").write_bytes(files["router"])
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(lambda i: job(i, stage, packages), nodes))


if __name__ == "__main__":
    main()
