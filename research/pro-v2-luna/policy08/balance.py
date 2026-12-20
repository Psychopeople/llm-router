"""One-time scheduler migration for the unstarted #48 block. Preserve the original manifests."""
from hashlib import sha256
import json
import sys

from .fleet import package, base, setup
from .plan import ARMS, CASES, INITIAL, QUEUES, RUN


def move():
    setup()
    root = f"cd {RUN};"
    task = CASES[48]["id"]
    no_start = "".join(f"test ! -e runs/{a}/{task};" for a in ARMS)
    pre = {1: "grep -qx 'COMPLETE 1' run.log;test ! -d /proc/$(cat run.pid);",
           2: "grep -q '^RUN 28 ' run.log;! grep -q '^RUN 48 ' run.log || exit 1;"
              "grep -q 'while True:' channel.py;"}
    staged = {}
    for node in (1, 2):
        files = package(node)
        manifest = files["sources.sha256"]
        old = json.dumps(INITIAL[node]).encode()
        target = files["queue.json"]
        previous = manifest.replace(sha256(target).hexdigest().encode(), sha256(old).hexdigest().encode())
        expected = f"echo '{sha256(previous).hexdigest()}  sources.sha256' | sha256sum -c - >/dev/null;"
        staged[node] = (root + no_start + pre[node] + expected +
                        "sha256sum -c sources.sha256 >/dev/null;test ! -d before48;")
        base.remote(node, staged[node])
    # The running scheduler holds its queue in memory. The stop flag is only
    # consulted between blocks; channel.py stays live until workers drain.
    for node in (2, 1):
        files = package(node)
        update = (staged[node] + "mkdir before48;cp sources.sha256 queue.json before48/;" +
                  ("touch stop;" if node == 2 else "") +
                  f"printf '%s' '{files['queue.json'].decode()}' >queue.json;cat >sources.sha256;"
                  "sha256sum -c sources.sha256 >/dev/null;" + no_start)
        base.remote(node, update, files["sources.sha256"])
    base.remote(2, root + "test -f stop;" + no_start + pre[2])
    out = base.remote(1, root + pre[1] + no_start + "test ! -e stop;mkdir started48;"
                      "nohup ../runtime/swe/bin/python -Bu run04.py 1 </dev/null >>run.log 2>&1 & echo $!")
    print("node 1 resumed", out.decode().strip(), "final queues", QUEUES)
    # Release only an image pulled here by this pilot. No other study's image is removed.
    base.remote(2, root + no_start + """python3 -B -c 'from pathlib import Path
import images
owner=Path("48.owned")
if owner.exists(): images.release(48,owner.read_text(),2)'""")


if __name__ == "__main__":
    if sys.argv[1:] != ["--move-unstarted-48"]:
        raise SystemExit("Only for the original launch with INITIAL queues. New launches use QUEUES directly.")
    move()
