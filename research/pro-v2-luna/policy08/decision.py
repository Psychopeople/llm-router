"""Three direct selectors plus an unchanged Session Policy control.

All monetary quantities in the direct selector trace are in micro-USD.
"""
from hashlib import sha256
import json
from math import exp
from pathlib import Path
import time

from policy06.simple import LEVELS, request, receipt
from policy07.decision import Bidirectional
from policy07.evidence import evidence

PROBS = (.63, .68, .73)
VALUE, TAU = 1700., 45.5
# B, N, and output medians in Low / Medium / High order
STAGES = ((947.47, 2.973, (98, 138, 177)),
          (635.92, 2.655, (133, 291, 484)),
          (310.81, 2.440, (103, 339, 453)))


def stage(step):
    return STAGES[0 if step < 5 else 1 if step < 9 else 2]


def uniform(task, step):
    # Match both samplers' first draw. No dependence on execution order or results.
    raw = sha256(f"808|{task}|{step}".encode()).digest()[:8]
    return (int.from_bytes(raw, "big") >> 11) / 2**53


def select(arm, task, step, length):
    if arm not in ("argmin", "sample", "stable") or step < 2 or length < 0:
        raise ValueError((arm, step, length))
    b, n, outputs = stage(step)
    if arm != "argmin":
        outputs = [(x + 2*y + z) / 4 for x, y, z in
                   zip(stage(step-1)[2], outputs, stage(step+1)[2])]
    common = b + .01*n*length
    costs = [common + .5*o for o in outputs]
    # Subtract the common term analytically, even for very long histories.
    relative = [.5*o + VALUE*(1-p) for o, p in zip(outputs, PROBS)]
    best = min(relative)
    if arm == "argmin":
        index = relative.index(best)
        probs = [float(i == index) for i in range(3)]
        u = None
    else:
        weights = [exp((best-x)/TAU) for x in relative]
        probs = [w / sum(weights) for w in weights]
        u = uniform(task, 2 if arm == "stable" else step)
        index = int(u >= probs[0]) + int(u >= probs[0]+probs[1])
    return LEVELS[index], dict(step=step, length=length, outputs=list(outputs), cost_micro=costs,
                               objective_micro=[common+x for x in relative], selection=probs, draw=u)


class Direct:
    def __init__(self, arm, task):
        self.arm, self.task = arm, task
        self.level = None
        self.step = 0

    def decide(self, messages, previous):
        start = time.perf_counter_ns()
        info = evidence(messages)
        kind = info["kind"]
        if (kind == "opening") != (self.level is None):
            raise ValueError("Unexpected request boundary")
        if kind != "retry":
            self.step += 1
        info.update(selector=self.arm, task=self.task, step=self.step)
        encoded = request(info, previous)
        old = self.level or "low"
        if kind == "tools":
            level, trace = select(self.arm, self.task, self.step, info["prompt"] + info["output"])
            why = self.arm
        else:
            level, trace = old, None
            why = {"opening": "opening", "retry": "format_retry"}[kind]
        delta = LEVELS.index(level) - LEVELS.index(old)
        self.level = level
        answer = dict(effort=level, reason=why, direct=trace,
                      move="LadderMoveEffortUp" if delta > 0 else
                           "LadderMoveEffortDown" if delta < 0 else "LadderMoveKeep",
                      failures=sum(x["issue"] == "error" for x in info["calls"]),
                      tests=[""]*len(info["calls"]))
        return receipt(answer, info, encoded, start)

    def close(self):
        pass


def Decisions(arm, folder, task):
    prior = json.loads((Path(folder)/"prior.json").read_bytes())
    if tuple(prior[a]["solved"]/100 for a in LEVELS) != PROBS:
        raise ValueError("Frozen priors changed")
    if arm == "bidir":
        return Bidirectional(folder)
    if arm not in ("argmin", "sample", "stable") or not task:
        raise ValueError(arm)
    return Direct(arm, task)
