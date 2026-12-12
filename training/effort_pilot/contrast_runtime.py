"""Offline inference for the exploratory change-in-quality estimator, using frozen cost trees."""
import argparse
import hashlib
import json
from pathlib import Path

from .runtime import LEVELS, FEATURES, Router, decide, _raw, _floats


def mean_delta(heads, vector):
    values = [q if isinstance(q, (int, float)) else _raw(q, vector) for q in heads]
    return max(-1., min(1., sum(values) / len(values)))


class ContrastRouter:
    def __init__(self, base, overlay):
        self.base = Router(base)
        params = json.loads(Path(overlay).read_text(encoding="utf-8"))
        if (params["format"] != "paired-pilot-v1" or tuple(params["features"]) != FEATURES
                or params["base_sha256"] != hashlib.sha256(Path(base).read_bytes()).hexdigest()
                or any(len(params["deltas"][e]) != 3 for e in ("low", "high"))):
            raise ValueError("Cost weights or schema do not match the exploratory model")
        self.heads = params["deltas"]

    def recommend(self, state):
        pred = self.base.recommend(state)
        x = _floats.unpack(_floats.pack(*(state[k] for k in FEATURES)))
        change = [0. if e == "medium" else mean_delta(self.heads[e], x) for e in LEVELS]
        cost = [pred["estimates"][e]["remaining_usd"] for e in LEVELS]
        return dict(suggestion=LEVELS[decide(change, cost)], estimates={
            e: {"delta_vs_medium": q, "remaining_usd": c} for e, q, c in zip(LEVELS, change, cost)
        })


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", type=Path, required=True)
    ap.add_argument("--overlay", type=Path, required=True)
    ap.add_argument("--state", type=Path, required=True)
    args = ap.parse_args()
    router = ContrastRouter(args.base, args.overlay)
    print(json.dumps(router.recommend(json.loads(args.state.read_text(encoding="utf-8"))), indent=2))
