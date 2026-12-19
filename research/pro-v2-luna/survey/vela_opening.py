"""Score the newly observed, full first instruction of migrated case 39."""
import csv
from hashlib import sha256
import json
from pathlib import Path
import sys
import time

BEFORE = "a32b69252ef0d73a5f1d84528a5a1366a70e24bc7a9f699f18f83798f59c250a"
AFTER = "1d8a2faea8d57d5819db5c9fb6f53887e8117399347a9aafbe0008ef1785271b"
OLD = "Linux 5.15.0-204-generic #214-Ubuntu SMP Fri Nov 6 00:52:52 UTC 2026 x86_64"
NEW = "Linux 6.8.0-151-generic #151-Ubuntu SMP PREEMPT_DYNAMIC Wed Nov 11 01:28:36 UTC 2026 x86_64"
HERE = Path(__file__).resolve().parent
PRO = HERE.parent
FOLDER = PRO / "local/survey05n"


def confirm(previous, actual):
    if not (sha256(previous.encode()).hexdigest() == BEFORE and
            sha256(actual.encode()).hexdigest() == AFTER and previous.count(OLD) == 1 and
            previous.replace(OLD, NEW) == actual):
        raise ValueError("the visible opening is not the reviewed platform difference")


def score():
    sys.path.insert(0, str(PRO / "vsr"))
    import vela
    from rules import BRIEF, balance
    cases = json.loads((PRO / "cases.json").read_bytes())
    historical = json.loads((vela.LOCAL / "boundaries.json").read_bytes())
    [previous] = {r["opening"] for r in historical if r["task"] == cases[39]["id"]}
    actual = (FOLDER / "vela-39.opening").read_bytes().decode()
    confirm(previous, actual)
    questions = vela.questions(vela.LOCAL / "recipe.dsl")
    model = vela.engine()
    start = time.monotonic()
    response = model.system_one(actual, questions)
    elapsed = round(time.monotonic() - start, 4)
    a = {k.removeprefix("systemone:"): v for k, v in response["answers"].items()}
    record = dict(index=39, arms="survey05n", sha256=vela.digest(actual), model=vela.REV, dsl=vela.DSL,
                  seconds=elapsed, task=a["task"]["choice"], difficulty=a["difficulty"]["score"],
                  **{k: a[k]["noul"] for k in ("needs.tools", "needs.deliberation", "needs.verification",
                                              "precise_facts", "correction", "tool_use")})
    brief = any(b in actual.lower() for b in BRIEF)
    lane, first, value = balance(record, brief)
    record.update(brief=int(brief), lane=lane, first=first, score=round(value, 6))
    with (PRO / "vsr/signals.csv").open(encoding="utf8") as f:
        if list(record) != next(csv.reader(f)):
            raise ValueError("changed columns")
    with (FOLDER / "vela-39-scored.json").open("w", encoding="utf8") as f:
        json.dump(record, f, allow_nan=False, indent=2)
    print(AFTER, elapsed, lane, first, record["score"])


if __name__ == "__main__":
    score()
