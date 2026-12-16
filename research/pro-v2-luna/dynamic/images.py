"""One verified digest per instance. Only release an image pulled by this experiment."""
import fcntl
import json
from pathlib import Path
import shutil
import subprocess as sp
import sys


def exists(ref):
    return sp.call(["docker", "image", "inspect", ref], stdout=sp.DEVNULL, stderr=sp.DEVNULL) == 0


def refs(i, node):
    case = json.loads(Path("../cases.json").read_bytes())[i]
    digest = json.loads(Path("../pins.json").read_bytes())[case["id"]]
    names = [host + "/scaleapi/swe-bench_pro-v2@" + digest for host in ("ghcr.io", "ghcr.1ms.run")]
    return names[::-1] if node in (1, 2) else names


def load(i, node):
    with open(f"{i}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        names = refs(i, node)
        for name in names:
            if exists(name):
                return name
        print("PULL", i, flush=True)
        for name in names * 2:
            with open(f"{i}.pull", "ab") as log:
                rc = sp.call(["timeout", "2000", "docker", "pull", name], stdout=log, stderr=sp.STDOUT)
            if not rc and exists(name):
                Path(f"{i}.owned").write_text(name)
                print("READY", i, shutil.disk_usage(".").free, flush=True)
                return name
        raise RuntimeError(f"image {i}")


def release(i, image, node):
    owner = Path(f"{i}.owned")
    if not owner.exists() or owner.read_text() != image or image not in refs(i, node):
        return
    if not sp.check_output(["docker", "ps", "-aq", "--filter", "ancestor=" + image]).strip():
        sp.call(["docker", "image", "rm", "--no-prune", image], stdout=sp.DEVNULL)


if __name__ == "__main__":
    node = int(sys.argv[1])
    for index in json.loads(Path("queue.json").read_bytes())[:(2 if node in (0, 1, 2) else 1)]:
        if shutil.disk_usage(".").free < 8_000_000_000:
            break
        load(index, node)
