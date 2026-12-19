"""Run the frozen scheduler on a RAM-limited host with a single job slot.

Only the parent executor's capacity changes. Solver and verifier subprocesses
use the deployed worker, image and resource flags exactly as before.
"""
import concurrent.futures as cf
from hashlib import sha256
import json
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

FROZEN="a4bba3a66200b11936207a93199da686dffee0ac7a4fafb930de4d1a821b14b0"
EXTRA="7ca567379935c43c3a98cb682b8c351b4165359f67c86553bea0f108e82788a2"


class SingleSlot(cf.ThreadPoolExecutor):
    def __init__(self, max_workers=None, *args, **kwargs):
        super().__init__(1,*args,**kwargs)


def entry(root, args):
    if (root.name!="survey05n" or args not in (["0"], ["4"]) or
            (root/"node-id").read_text().strip()!=args[0] or
            sha256((root/"run05.py").read_bytes()).hexdigest()!=FROZEN):
        raise RuntimeError("unexpected scheduler or node")
    if (root/"pause").exists() or (root/"stop").exists():
        raise RuntimeError("manual pause or stop")
    if args==["4"]:
        return "run05.py"
    # On node 0 the migrated last case needs an additional frozen Vela key.
    # The adapter checks the contents of the pre-dispatch archive on startup.
    if (json.loads((root/"queue.json").read_bytes())[-1:]!=[39] or
            sha256((root/"vela_extra.py").read_bytes()).hexdigest()!=EXTRA or
            not (root/"review-39/not-sent/attempts.jsonl").is_file() or
            not (root/"review-39/not-sent.log").is_file()):
        raise RuntimeError("missing or changed Vela supplement for 39")
    return "vela_extra.py"


def run():
    target=entry(Path.cwd(),sys.argv[1:])
    print(f"SINGLE_SLOT node={sys.argv[1]} no concurrent generation or verification",flush=True)
    # run05.py takes its normal flock and owns its original loopback proxy.
    with patch.object(cf,"ThreadPoolExecutor",SingleSlot):
        runpy.run_path(target,run_name="__main__")


if __name__=="__main__":run()
