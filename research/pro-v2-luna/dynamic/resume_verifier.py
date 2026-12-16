"""Serially resume a timed-out official verifier from immutable model patches on Linux."""
import fcntl
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import images


def main(node,i):
    lock=open("run.lock","a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    case=json.loads(Path("../cases.json").read_bytes())[i]["id"]
    for arm in ("ladder","session"):
        folder=Path("runs")/arm/case
        if (folder/"done.json").exists():
            continue
        record=json.loads((folder/"generated.json").read_bytes())
        image=record["image"]
        assert image in images.refs(i,node) and images.exists(image)
        original={p:sha256((folder/p).read_bytes()).hexdigest() for p in
                  ("model.patch","generated.json","attempts.jsonl","choices.jsonl","traj.json")}
        assert original["model.patch"]==record["sha256"] and record["id"]==case
        log=Path(f"{i}-{arm}.log")
        outcome=log.read_text(errors="replace").splitlines()[-1]
        assert "subprocess.TimeoutExpired" in outcome and "/tests/test.sh" in outcome
        assert not (folder/"verifier").exists()
        previous=folder/"verification.log"
        assert b"RESULT:" not in previous.read_bytes()
        archive=folder/"verifier-timeout"
        archive.mkdir()
        log.rename(archive/log.name)
        previous.rename(archive/previous.name)
        print("VERIFY ONLY",i,arm,flush=True)
        with log.open("xb") as output:
            subprocess.run([sys.executable,"-Bu","worker04.py","verify-only",arm,str(i),image],
                           check=True,stdout=output,stderr=subprocess.STDOUT)
        assert all(sha256((folder/p).read_bytes()).hexdigest()==h for p,h in original.items())
        assert (folder/"done.json").exists()
        print("VERIFIED",i,arm,flush=True)


if __name__=="__main__":
    main(int(sys.argv[1]),int(sys.argv[2]))
