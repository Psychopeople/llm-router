"""Summarize distinct training inputs and fitted effort splits without reading validation data."""
from __future__ import annotations

from collections import Counter
import json

from training.effort_pilot.prepare import check, read
from training.effort_pilot.runtime import FEATURES
from .dataset import groups, state_key
from .matrix import HERE, load_matrix


def coverage(rows):
    """Count a repeated input once, even when one of its outcomes flips."""
    matches = groups(rows)
    states = {}
    differing = []
    for arms in matches.values():
        reference = arms["medium"]
        key = state_key(reference)
        check(states.setdefault(key, reference["features"]) == reference["features"],
              "Different features for the same decision input")
        if len({r["resolved"] for r in arms.values()}) > 1:
            differing.append(key)
    inputs = list(states.values())
    return {
        "tasks": len({k[0] for k in states}),
        "states": len(inputs),
        "triples": len(matches),
        "branches": len(rows),
        "discordant_triples": len(differing),
        "discordant_states": len(set(differing)),
        "discordant_tasks": len({k[0] for k in differing}),
        "test_failed_states": sum(bool(x["test_failed"]) for x in inputs),
        "repeat_command_states": sum(bool(x["repeated_in_last_four"]) for x in inputs),
        "edit_counts": dict(sorted(Counter(x["edits"] for x in inputs).items())),
        "constant_features": [k for k in FEATURES if len({x[k] for x in inputs}) == 1],
    }


def effort_splits(router):
    """Count split thresholds on the two effort indicators appended by Router.recommend.

    A zero count means this head cannot distinguish that effort from medium.
    A positive count alone does not imply a large or consistent difference.
    """
    check(router["format"] == "effort-pilot-v1" and tuple(router["features"]) == FEATURES
          and router["levels"] == ["low", "medium", "high"], "Unexpected router encoding")
    result = {}
    for index, name in enumerate(("quality", "cost")):
        counts = Counter()
        for pair in router["heads"]:
            head = pair[index]
            if isinstance(head, (float, int)):
                continue
            for splits, _ in head[2]:
                counts.update(feature for feature, _, _ in splits)
        result[name] = {"low": counts[len(FEATURES)], "high": counts[len(FEATURES)+1]}
    return result


def summary():
    rows = load_matrix()
    return {
        "pilot": coverage([r for r in rows if r["stage"] == "pilot"]),
        "added": coverage([r for r in rows if r["stage"] != "pilot"]),
        "training": coverage(rows),
        "direct_effort_splits": effort_splits(read(HERE/"checkpoint/router.json")),
    }


if __name__ == "__main__":
    print(json.dumps(summary(), indent=2))
