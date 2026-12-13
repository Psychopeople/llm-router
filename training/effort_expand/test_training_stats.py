from copy import deepcopy

import pytest

from .dataset import state_key
from .matrix import load_matrix
from .training_stats import coverage, summary


def test_training_coverage_and_effort_encoding():
    stats = summary()
    assert stats["training"] == {
        "tasks": 38, "states": 80, "triples": 110, "branches": 330,
        "discordant_triples": 18, "discordant_states": 18, "discordant_tasks": 13,
        "test_failed_states": 8, "repeat_command_states": 0,
        "edit_counts": {0: 49, 1: 26, 2: 5},
        "constant_features": ["repeated_in_last_four"],
    }
    assert stats["added"]["states"] == 60 and stats["pilot"]["states"] == 20
    assert stats["direct_effort_splits"] == {
        "quality": {"low": 2, "high": 0}, "cost": {"low": 0, "high": 20},
    }


def test_duplicate_contrasts_and_mismatched_features():
    rows = load_matrix()
    key = state_key(next(r for r in rows if r["repeat"] == 2))
    pair = deepcopy([r for r in rows if state_key(r) == key])
    for r in pair:
        r["resolved"] = int(r["effort"] == "medium")
    result = coverage(pair)
    assert result["discordant_triples"] == 2 and result["discordant_states"] == 1
    for r in pair:
        if r["repeat"] == 2:
            r["features"]["recent_errors"] += 1
    with pytest.raises(ValueError, match="Different features"):
        coverage(pair)
