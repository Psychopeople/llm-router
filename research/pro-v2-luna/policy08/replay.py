"""Local driver for read-only, post-generation decision replay and P2 verification."""
from concurrent.futures import ThreadPoolExecutor
import json
from unittest.mock import patch

from dynamic import fleet
from policy06 import openings
from .plan import CACHE, ROOT, RUN


def fetch(node):
    # The 006 prefix reader handles retry, multiple calls, and interrupted responses.
    source = (ROOT/"policy06"/"replay.py").read_text(encoding="utf8")
    prefix = source[source.index("def inputs("):source.index("def unfiltered_current(")]
    program = """from pathlib import Path
import json
from decision import Decisions
""" + prefix + """
result = {}
for path in sorted(Path("runs").glob("*/*/generated.json")):
    arm, task = path.parts[1:3]
    router = Decisions(arm, Path.cwd(), task)
    try:
        for event, messages, prior in inputs(path.parent):
            got = router.decide(messages, prior)
            rid = event["calibration_id"]
            for name in ("effort", "move", "tests", "failures", "reason", "input_sha256",
                         "evidence", "guard", "utility", "direct"):
                if got.get(name) != event.get(name):
                    raise ValueError((arm, task, rid, name))
            if rid in result:
                raise ValueError(rid)
            result[rid] = [arm, task, got["effort"], got["input_sha256"]]
    finally:
        router.close()
print(json.dumps(result))
"""
    # Use the worker interpreter for bit-for-bit floating point traces.
    py = "../runtime/swe/bin/python" if node else "/root/swe-venv/bin/python"
    raw = fleet.remote(node, f"cd {RUN};{py} -B -", program.encode())
    data = json.loads(raw)
    (CACHE/f"{node}.replay.json").write_bytes(raw)
    rows = openings.fetch(node)
    print(node, "reproduced decisions", len(data), "verified openings", len(rows), flush=True)


if __name__ == "__main__":
    with patch.multiple(openings, RUN=RUN, CACHE=CACHE), ThreadPoolExecutor(5) as pool:
        list(pool.map(fetch, range(5)))
