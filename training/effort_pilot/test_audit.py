import pytest
from training.effort_pilot.audit import macro, one_case_out, summarize


def example():
    result = []
    for i, e in enumerate(("low", "medium", "high"), 1):
        req = dict(request=str(i), reported_model="test", prompt_tokens=100, completion_tokens=10,
                   cached_tokens=75, reasoning_tokens=0 if i < 3 else None, estimate=.002)
        result.append(dict(effort=e, order=i, receipts=[req], point="x", retries=0, resolved=int(i == 2),
                           grade={"kind": "official"}, patch_sha256=e, task="t", status="Submitted",
                           calls=1, cost=.002))
    return result


def test_equal_issue_weights_and_sensitivity():
    q = {"a": [1]*7, "b": [0], "c": [0, 1]}
    assert macro(q) == .5
    assert one_case_out(q) == {"a": .25, "b": .75, "c": .5}


def test_receipts_distinguish_missing_from_zero():
    labels = example()
    d = summarize(labels)
    assert d["outcomes_low_medium_high"] == {"010": ["x"]}
    assert d["first_by_order"][1]["first_cache_hit"] == .75
    assert d["first_by_effort"]["high"]["first_reasoning_median"] is None
    assert d["first_by_effort"]["low"]["first_reasoning_zero"] == 1
    with pytest.raises(ValueError, match="Missing branch"):
        summarize(labels[1:])
    with pytest.raises(ValueError, match="Repeated branch"):
        summarize(labels + [labels[0]])
    labels[0]["receipts"] = labels[1]["receipts"]
    with pytest.raises(ValueError, match="Duplicate"):
        summarize(labels)
