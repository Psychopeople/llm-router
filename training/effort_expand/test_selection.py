import pytest

from training.effort_pilot.runtime import LEVELS
from .selection import explain, explain_group
from .test_metrics import mini


def proposal(cost, q=(.50,.50,.50), selected="medium", field="p_solved"):
    return {"suggestion":selected,"estimates":{e:{"remaining_usd":c,field:v}
            for e,c,v in zip(LEVELS,cost,q)}}


def test_original_policy_tie_breaking_and_margins():
    assert explain(proposal([1,1,1]))["reason"] == "medium_minimum_cost"
    assert explain(proposal([0,0,0]))["saving_vs_medium"] is None
    assert explain(proposal([.95,1,1]))["reason"] == "saving_below_threshold"
    assert explain(proposal([.94,1,1],selected="low"))["reason"] == "switch_for_saving"
    assert explain(proposal([.8,1,.8],(.47,.5,.47)))["reason"] == "only_medium_eligible"
    a = explain(proposal([.8,1,1.2],(-.1,0,.03),"high","delta_vs_medium"))
    assert a["choice"] == "high" and a["reason"] == "medium_outside_quality_range"
    assert a["saving_vs_medium"] == pytest.approx(-.2)
    with pytest.raises(ValueError):
        explain(proposal([1,1,1],selected="high"))


def test_explanations_count_states_not_repeats():
    data = mini()
    predictions = {"direct":{r["point"]:proposal([1,1,1]) for r in data}}
    summary,rows = explain_group(data,predictions,"task")
    assert len(rows) == summary["direct"]["states"] == summary["direct"]["all_eligible"] == 3
    assert summary["direct"]["reasons"] == {"medium_minimum_cost":3}
    predictions["direct"]["A2"] = proposal([.97,1,1])
    with pytest.raises(ValueError,match="identical state"):
        explain_group(data,predictions,"task")
