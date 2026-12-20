"""Reuse the experiment 004 worker, official verifier, gateway and transport."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import gzip
import io
import json
import sys
import tarfile

from dynamic import fleet as base
from survey.plan import TEMPLATE_SHA, CASES_SHA, WORKER_SHA, PINS_SHA, ROUTER_SHA, PRIOR_SHA

RUN = "policy06"
ARMS = ("C", "E")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CACHE = ROOT / "local" / RUN
FROZEN = ROOT / "local" / "dynamic04"
# Final assignment after balancing disk use and matching the prior host for Ansible and Tuta.
QUEUES = [[4,13,29,41,45,1,16,24,37,46,5,42,39],
          [3,6,14,23,26,31,35,44,15,49,8,9,22,36,27,47],
          [0,7,17,28,43,48,25,10,20,38],
          [11,12,19,30,32,34],
          [2,18,21,33,40]]
assert sorted(sum(QUEUES, [])) == list(range(50))
ROOT_CMD = "cd " + RUN + ";"


def replace_once(s, old, new):
    if s.count(old) != 1:
        raise ValueError(old)
    return s.replace(old, new)


def package(node):
    files = {name: (HERE/name).read_bytes() for name in ("decision.py", "simple.py", "refine.py")}
    for name, digest in (("router", ROUTER_SHA), ("prior.json", PRIOR_SHA)):
        files[name] = (FROZEN/name).read_bytes()
        assert sha256(files[name]).hexdigest() == digest
    for name in ("dynamic/evidence.py", "dynamic/decision.py"):
        files[name] = (ROOT/name).read_bytes()
    files["dynamic/__init__.py"] = b""
    files["queue.json"] = json.dumps(QUEUES[node]).encode()
    files["images.py"] = (base.HERE/"images.py").read_bytes()
    for name in ("worker04.py", "run04.py", "channel.py"):
        source = (base.HERE/name).read_text(encoding="utf8")
        if name == "channel.py":
            # The scheduler closes this child only after its in-flight workers have drained.
            source = replace_once(source, 'while not Path("stop").exists():', 'while True:')
        else:
            source = replace_once(source, '("ladder", "session")', repr(ARMS))
        if name == "worker04.py":
            source = replace_once(source, '["low","medium","high","medium"]',
                                  '["low","medium","high","medium" if arm == "E" else "high"]')
        files[name] = source.encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def snapshot(i):
    blob = base.remote(i, ROOT_CMD + "python3 -B -", (base.HERE/"snapshot.py").read_bytes())
    doc = json.loads(gzip.decompress(blob))
    tmp = CACHE / f"{i}.partial"
    tmp.write_bytes(blob)
    tmp.replace(CACHE / f"{i}.json.gz")
    parts = []
    for arm in ARMS:
        runs = list(doc["exported"].get(arm, {}).values())
        scores = [r["row"]["resolved"] for r in runs if "row" in r]
        active = ["grade" if r["generated"] else len(r["attempts"]) for r in runs if "row" not in r]
        parts.append(f"{arm} {sum(scores)}/{len(scores)} {active}")
    print(i, *parts, round(doc["free"]/1e9,1), "GB", " ".join(doc["log"][-3:]), flush=True)


def job(i, stage):
    py = "/root/swe-venv/bin/python" if i == 0 else "../runtime/swe/bin/python"
    if stage == "deploy":
        cmd = ROOT_CMD + "test ! -f run.pid;test ! -d runs;"
        for name, digest in (("cases.json", CASES_SHA), ("pins.json", PINS_SHA),
                             ("mini.yaml", TEMPLATE_SHA), ("worker_compare.py", WORKER_SHA)):
            cmd += f"echo '{digest}  ../{name}' | sha256sum -c - >/dev/null;"
        cmd += ("tar xzf -;chmod 700 router;for a in C E;do "
                f"{py} -Bu worker04.py smoke $a >smoke-$a.log 2>&1 || "
                "{ tail -10 smoke-$a.log >&2;exit 1; };tail -1 smoke-$a.log;done")
        out = base.remote(i, cmd, package(i))
    elif stage == "start":
        cmd = ROOT_CMD + "test ! -s run.pid;test ! -e stop;test ! -e pause;"
        if i in (1, 2, 3):
            cmd += "touch parallel-verify;"
        out = base.remote(i, cmd + f"nohup {py} -Bu run04.py {i} </dev/null >>run.log 2>&1 & echo $!")
    elif stage == "snapshot":
        return snapshot(i)
    elif stage == "gateway":
        assert i == 0
        base.remote(i, ROOT_CMD + "test ! -e gateway.pid; test ! -e routing.jsonl")
        return base.job(i, stage)
    elif stage in ("check-gateway", "tunnel", "link", "prefetch", "status"):
        return base.job(i, stage)
    else:
        raise ValueError(stage)
    print(i, out.decode().strip(), flush=True)


if __name__ == "__main__":
    CACHE.mkdir(exist_ok=True, parents=True)
    base.RUN, base.CACHE, base.QUEUES = RUN, CACHE, QUEUES
    ids = list(map(int, sys.argv[2:])) or list(range(5))
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(lambda i: job(i, sys.argv[1]), ids))
