"""Run the frozen scheduler on a RAM-limited host with a single job slot.

Only the parent executor's capacity changes. Solver and verifier subprocesses
use the deployed worker, image and resource flags exactly as before.
"""
import concurrent.futures as cf
from hashlib import sha256
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

FROZEN="a4bba3a66200b11936207a93199da686dffee0ac7a4fafb930de4d1a821b14b0"


class SingleSlot(cf.ThreadPoolExecutor):
    def __init__(self, max_workers=None, *args, **kwargs):
        super().__init__(1,*args,**kwargs)


def run():
    if (Path.cwd().name!="survey05n" or sys.argv[1:]!=["4"] or
            Path("node-id").read_text().strip()!="4" or
            sha256(Path("run05.py").read_bytes()).hexdigest()!=FROZEN):
        raise RuntimeError("unexpected scheduler or node")
    if Path("pause").exists() or Path("stop").exists():
        raise RuntimeError("manual pause or stop")
    print("SINGLE_SLOT node=4 no concurrent generation or verification",flush=True)
    # run05.py takes its normal flock and owns its original loopback proxy.
    with patch.object(cf,"ThreadPoolExecutor",SingleSlot):
        runpy.run_path("run05.py",run_name="__main__")


if __name__=="__main__":run()
