"""Frozen pilot. Select tasks without consulting any run or grade."""
from hashlib import sha256
import json
from pathlib import Path
import random

from survey.plan import CASES_SHA, PINS_SHA

RUN = "policy08"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CACHE = ROOT / "local" / RUN
SEED = 808
ARMS = ("bidir", "argmin", "sample", "stable")
INITIAL = [[41, 24], [15, 23], [28, 48], [8, 22], [18, 31]]
# Before its first generation, move the whole #48 block to the freed node.
QUEUES = [[41, 24], [15, 23, 48], [28], [8, 22], [18, 31]]
INDICES = sorted(random.Random(SEED).sample(range(50), 10))
assert sorted(sum(QUEUES, [])) == INDICES
assert sha256((ROOT/"cases.json").read_bytes()).hexdigest() == CASES_SHA
assert sha256((ROOT/"pins.json").read_bytes()).hexdigest() == PINS_SHA
CASES = json.loads((ROOT/"cases.json").read_bytes())

if __name__ == "__main__":
    for node, queue in enumerate(QUEUES):
        for i in queue:
            print(node, i, CASES[i]["id"])
