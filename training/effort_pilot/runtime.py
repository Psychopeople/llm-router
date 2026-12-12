"""Portable CPU scorer for the three-effort experiment. Uses the Python standard library."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from struct import Struct

LEVELS = ("low", "medium", "high")
QUALITY_SLACK = .02
RELATIVE_SAVING = .05
FEATURES = ("steps_left", "budget_used_fraction", "recent_observations", "repeated_in_last_four",
            "recent_errors", "file_count", "edits", "steps_since_edit", "test_passed", "test_failed",
            "last_step_test", "log_covered", "log_previous_tokens", "previous_cache_fraction")


def decide(q, cost):
    """Predeclared two-point probability slack and 5% minimum saving vs acceptable medium."""
    if len(q) != 3 or len(cost) != 3 or not all(map(math.isfinite, (*q, *cost))):
        raise ValueError("Need estimates for three actions")
    eligible = [i for i in (1, 0, 2) if q[i] >= max(q) - QUALITY_SLACK]
    best = min(eligible, key=lambda i: cost[i])
    if 1 in eligible and cost[best] >= (1 - RELATIVE_SAVING) * cost[1]:
        return 1
    return best


_floats = Struct(f"<{len(FEATURES)}f")


def _raw(head, x):
    scale, bias, trees = head
    result = 0.0
    for splits, leaves in trees:
        index = 0
        for feature, border, bit in splits:
            if x[feature] > border:
                index |= bit
        result += leaves[index]
    return result * scale + bias


def _prob(head, x):
    if isinstance(head, (int, float)):
        return head
    raw = _raw(head, x)
    if raw < 0:
        a = math.exp(raw)
        return a/(1+a)
    return 1/(1+math.exp(-raw))


class Router:
    def __init__(self, path):
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if (payload["format"] != "effort-pilot-v1" or tuple(payload["features"]) != FEATURES
                or tuple(payload["levels"]) != LEVELS or payload["quality_slack"] != QUALITY_SLACK
                or payload["relative_saving"] != RELATIVE_SAVING or payload["cost_scale"] != 1000
                or len(payload["heads"]) != 3 or payload["continuation"] != "medium"):
            raise ValueError("Incompatible model")
        self.heads = payload["heads"]

    def recommend(self, state):
        if set(state) != set(FEATURES):
            raise ValueError("Supply only the decision-time features shown in example_features.json")
        # CatBoost float-feature thresholds compare IEEE float32 values, even with float64 inputs.
        x = _floats.unpack(_floats.pack(*(state[k] for k in FEATURES)))
        if not all(map(math.isfinite, x)):
            raise ValueError("Nonfinite input")
        q, c = [], []
        for treatment in ((1., 0.), (0., 0.), (0., 1.)):
            v = x + treatment
            q.append(sum(_prob(h, v) for h, _ in self.heads)/len(self.heads))
            c.append(sum(max(_raw(h, v), 0.) for _, h in self.heads)/(1000 * len(self.heads)))
        return dict(suggestion=LEVELS[decide(q, c)], estimates={
            e: {"p_solved": a, "remaining_usd": b} for e, a, b in zip(LEVELS, q, c)
        })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    features = json.loads(args.state.read_text(encoding="utf-8"))
    print(json.dumps(Router(args.weights).recommend(features), indent=2))
