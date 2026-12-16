"""Single-model projections for the frozen text-and-bash Pro workload.

These deliberately implement only the branches exercised by this workload.
Upstream version and assignment of lanes are documented in README.md.
"""
from math import isfinite

RUNGS = ("low", "medium", "high")
BRIEF = ("answer briefly", "brief answer", "quick answer", "keep it short", "in one sentence",
         "one-word answer", "just the answer", "only the answer", "tl;dr", "简短回答",
         "简单回答", "一句话", "只要答案", "直接给答案")


def active(t):
    return t["last"] == "tool" or t["after_tool"]


def ladder(held, t, move="keep"):
    if held is None:
        return "low"
    if active(t):
        return held
    i = RUNGS.index(held) + {"up": 1, "down": -1, "keep": 0}[move]
    return RUNGS[min(2, max(0, i))]


def session(held, t, trace):
    if held is None:
        if trace["actions"]:
            raise ValueError("No held candidate on the first request")
        return "low"
    if active(t) or t["retry"]:
        # This adapter treats framework repair messages as part of the same instruction.
        return held
    return trace["steps"][trace["chosen"]]["effort"]


def balance(a, brief=False, required=False):
    """MoM V1 Balance on the opening message. One declared tool, text only."""
    if not {"task", "difficulty", "needs.deliberation", "needs.verification", "needs.tools",
            "precise_facts", "tool_use", "correction"} <= a.keys():
        raise ValueError("Missing semantic answer")
    for key in ("needs.deliberation", "needs.verification", "needs.tools",
                "precise_facts", "tool_use", "correction"):
        if not 0 <= a[key] <= 1:
            raise ValueError(key)
    d = a["difficulty"]
    if not isfinite(d) or not 0 <= d <= 4:
        raise ValueError("difficulty")
    score = 0.3*d + 0.35*a["needs.deliberation"] + 0.1*a["needs.verification"] - 0.35*brief
    kind = a["task"]
    if required or kind == "agentic" or a["needs.tools"] >= .5 or a["tool_use"] >= .4:
        return "agentic", "high", score
    if a["precise_facts"] >= .8 and kind in ("facts", "analysis", "writing") and score < 1.15:
        return "facts", "low", score
    if score >= 1.15:
        return "frontier", "high", score
    if kind == "code" and score >= .4:
        return "code", "medium", score
    if score >= .675 or (kind == "stem" and d >= 2):
        return "hard", "high", score
    if score >= .4:
        return "standard", "medium", score
    return "fast", "none", score
