"""Move a pending verification to the free verifier slot, using only its sealed patch."""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess as sp
import sys
import time
from hashlib import sha256

import images

cases = json.loads(Path("../cases.json").read_bytes())
d = Path("runs/C") / cases[38]["id"]
image = Path("38.owned").read_text()
assert image in images.refs(38,2) and images.exists(image)
assert (Path("runs/E")/d.name/"done.json").exists()
assert Path("parallel-verify").exists() and not Path("stop").exists()


def sealed():
    assert not any((d/name).exists() for name in ("done.json", "verification.log", "verifier"))
    return {name:sha256((d/name).read_bytes()).hexdigest()
            for name in ("model.patch","choices.jsonl","attempts.jsonl","generated.json","traj.json")}


files = sealed()
row = json.loads((d/"generated.json").read_bytes())
assert row["sha256"] == files["model.patch"] and row["image"] == image and row["status"] == "Submitted"
pid = int(sys.argv[1])
proc = Path("/proc") / str(pid)
assert (proc/"cwd").resolve() == Path.cwd().parent  # worker04 switches to the frozen benchmark home
assert (proc/"cmdline").read_bytes().split(bytes(1))[2:] == [
    b"worker04.py", b"run", b"C", b"38", image.encode(), b""]
assert (proc/"wchan").read_text().startswith("locks_")
assert (Path("runs/C")/cases[20]["id"]/"verification.log").exists()
assert not (Path("runs/C")/cases[20]["id"]/"done.json").exists()
assert not sp.check_output(["docker","ps","-aq","--filter","ancestor="+image]).strip()
print("AWAITING SLOT",files,flush=True)
# Stop only our blocked lock waiter. No model, tool or verifier is in flight for C38.
os.kill(pid, signal.SIGTERM)
for _ in range(120):
    if not proc.exists() and Path("stop").exists() and not Path("pause").exists():
        break
    time.sleep(.5)
else:
    raise RuntimeError("review slot ownership")
assert sealed() == files
with open(d/"worker.lock","a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
Path("parallel-verify").rename("parallel-verify.saved")
try:
    with open("38-C-grade.log","ab") as log:
        sp.run([sys.executable,"-Bu","worker04.py","verify-only","C","38",image],
               stdout=log,stderr=sp.STDOUT,check=True)
finally:
    Path("parallel-verify.saved").rename("parallel-verify")
assert all(sha256((d/name).read_bytes()).hexdigest() == digest for name,digest in files.items())
assert (d/"done.json").exists()
print("GRADED ONCE",files,flush=True)
images.release(38,image,2)
