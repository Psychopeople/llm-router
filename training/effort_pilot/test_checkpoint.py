from pathlib import Path
import pytest

from training.effort_pilot.prepare import read
from training.effort_pilot.contrast_runtime import ContrastRouter


def test_development_p08_smoke():
    # Only a serialization fixture from the development set. Never use it as a held-out result.
    directory = Path(__file__).with_name("checkpoint")
    policy = ContrastRouter(directory / "router.json", directory / "deltas.json")
    state = read(directory / "P08.json")
    primary, paired = policy.base.recommend(state), policy.recommend(state)
    assert primary["suggestion"] == "medium"
    assert paired["suggestion"] == "high"
    assert paired["estimates"]["high"]["delta_vs_medium"] == pytest.approx(.39742510856826047)
    assert primary["estimates"]["medium"]["p_solved"] == pytest.approx(.5860082373805328)
    for e in ("low", "medium", "high"):
        assert primary["estimates"][e]["remaining_usd"] == paired["estimates"][e]["remaining_usd"]
