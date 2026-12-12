from training.effort_pilot.contrast_runtime import ContrastRouter, mean_delta
from training.effort_pilot.runtime import FEATURES


def test_relative_gain_can_favor_high_and_keep_prices():
    class FixedCost:
        def recommend(self, state):
            return {"estimates": {k: {"remaining_usd": p} for k, p in zip(("low","medium","high"), (.01,.02,.03))}}
    router = ContrastRouter.__new__(ContrastRouter)
    router.base = FixedCost()
    router.heads = {"low": [-.2]*3, "high": [.15]*3}
    result = router.recommend(dict.fromkeys(FEATURES, 0))
    assert result["suggestion"] == "high"
    assert result["estimates"]["medium"] == {"delta_vs_medium": 0., "remaining_usd": .02}
    router.heads["high"] = [.01]*3
    assert router.recommend(dict.fromkeys(FEATURES, 0))["suggestion"] == "medium"
    assert mean_delta([3., 1., 5.], []) == 1.
