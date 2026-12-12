"""The committed, pre-validation fit is a development fixture, never a benchmark case."""
from pathlib import Path

import pytest

from training.effort_pilot.prepare import read, sha
from training.effort_pilot.runtime import FEATURES
from .assessment import pair


def test_expanded_model_identity_and_feature_only_inference():
    folder = Path(__file__).with_name("checkpoint")
    state = read(folder/"example_features.json")
    assert set(state) == set(FEATURES) and len(state) == 14
    digest = "ec926f2bcae1797dc0c98d08926a0497cb9969a1585dd8e71a1e92ccd2a8f13b"
    files = {"router.json":"a62708e0837f680d69fc69c9c93df3a20a043dc53dbe96d30a87f69aee67b3e7",
             "deltas.json":"9e5fef7736954944747790b2a81ef55c3e44f09e0bd78ded0789224eb6b477ec"}
    for name,expected in files.items():
        assert sha((folder/name).read_bytes()) == expected
        assert read(folder/name)["samples_digest"] == digest
    models = pair(folder)
    direct,paired = (models[k].recommend(state) for k in ("direct","paired"))
    assert direct["suggestion"] == paired["suggestion"] == "medium"
    assert direct["estimates"]["medium"]["p_solved"] == pytest.approx(.816808405530273)
    assert paired["estimates"]["low"]["delta_vs_medium"] == pytest.approx(-.12207376696069698)
    for e in ("low","medium","high"):
        assert direct["estimates"][e]["remaining_usd"] == paired["estimates"][e]["remaining_usd"]
    for model in models.values():
        with pytest.raises(ValueError):
            model.recommend(dict(state,resolved=1))
