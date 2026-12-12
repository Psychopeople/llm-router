"""Export only numeric symmetric trees. Verify all real pilot states, then benchmark full local scoring."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

if __package__:
    from .experiment import read, write, timed
    from .model import Models
    from .runtime import Router, LEVELS
    from .prepare import features, read_prefix
    from .restore import cohort_at
else:
    from experiment import read, write, timed
    from model import Models
    from runtime import Router, LEVELS
    from prepare import features, read_prefix


def pack(head):
    if isinstance(head, float):
        return head
    with TemporaryDirectory() as tmp:
        out = Path(tmp) / "trees.json"
        head.save_model(str(out), format="json")
        model = read(out)
    mapping = {f["feature_index"]: f["flat_feature_index"] for f in model["features_info"]["float_features"]}
    trees = []
    for tree in model["oblivious_trees"]:
        rules = []
        for i, split in enumerate(tree["splits"] or []):
            if split["split_type"] != "FloatFeature":
                raise ValueError("Non-numeric split")
            rules.append([mapping[split["float_feature_index"]], split["border"], 1 << i])
        leaves = tree["leaf_values"]
        if len(leaves) != 1 << len(rules):
            raise ValueError("Only single-output symmetric trees are supported")
        trees.append([rules, leaves])
    scale, (bias,) = model["scale_and_bias"]
    return scale, bias, trees


def compare(cat, local, states):
    diff = []
    for f in states:
        expected, actual = cat.recommend(f), local.recommend(f)
        if expected["suggestion"] != actual["suggestion"]:
            raise ValueError("Different suggestion")
        for e in LEVELS:
            for k in ("p_solved", "remaining_usd"):
                diff.append(abs(expected["estimates"][e][k] - actual["estimates"][e][k]))
    if not np.isfinite(diff).all() or max(diff) > 1e-10:
        raise ValueError("Serialization error")
    return max(diff)


def export(folder, root, source):
    base = folder / "weights"
    cat = Models.load(base)
    payload = read(base / "schema.json")
    payload.update(format="effort-pilot-v1", heads=[[pack(q), pack(c)] for q, c in cat.heads])
    out = folder / "router.json"
    with out.open("x", encoding="utf-8") as f:
        json.dump(payload, f, allow_nan=False, separators=(",", ":"))
    router = Router(out)
    if __package__:
        cohort = cohort_at(root)
    else:
        cohort = read(root / "dataset/frozen.json")
    contexts, states = [], []
    for p in cohort.values():
        x = p["features"]
        if source:
            _, _, history, actions, meter = read_prefix(source, p)
            contexts.append((history, actions, meter))
            if features(*contexts[-1]) != x:
                raise ValueError("Feature construction drift")
        states.append(x)
    # This file checks the final refit only. Held-out metrics use decisions.csv.
    write(folder / "refit_checks.json", {pid: cat.recommend(p["features"]) for pid, p in cohort.items()})
    result = dict(n_states=len(states), max_difference=compare(cat, router, states),
                  local_model_only=timed(router.recommend, states, 200),
                  bytes=out.stat().st_size)
    if contexts:
        result["features_and_model"] = timed(lambda args: router.recommend(features(*args)), contexts, 200)
    write(folder / "timing.json", result)
    print("Compared CatBoost and standard-library inference:", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--source", type=Path, help="Optional archive to rebuild and time the feature extractor")
    args = parser.parse_args()
    export(args.folder, args.root, args.source)
