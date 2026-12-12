import pytest

from .metrics import boot, evaluate, outcomes, repeatability
from training.effort_pilot.prepare import EFFORTS


def mini():
    points = [("a","A",1,(1,0,0)), ("a","A",2,(1,1,0)), ("a","B",1,(1,1,1)), ("b","C",1,(1,0,0))]
    return [dict(task=t, first_input=s, snapshot=s, stage="early", first_step=3, features={}, stratum="explore",
                 point=s+str(i), repository="repo", repeat=i, order=idx+1, effort=e, resolved=y[idx],
                 patch_sha256=str(y[idx]), calls=1, cost=idx+1, tokens=dict(cached_tokens=1,prompt_tokens=3))
            for t,s,i,y in points for idx,e in enumerate(EFFORTS)]


def test_repeats_are_not_extra_tasks():
    rows = mini()
    report = evaluate(rows, {})
    assert report["medium"]["macro"]["solved"] == pytest.approx(.375)
    assert report["medium"]["solved_count"] == 2
    assert report["low"]["macro"]["delta"] == pytest.approx(.625)
    assert report["low"]["macro"]["relative_cost"] == -.5
    assert report["low"]["decisions"] == {"low":3}
    assert report["low"]["wins"] == 2
    assert report["high"]["losses"] == 1
    with pytest.raises(ValueError):
        outcomes(rows, {"A1":"low","A2":"medium","B1":"low","C1":"low"})


def test_stability():
    result = repeatability(mini())
    assert result["states"] == result["flipped"] == 1
    assert result["same_effort_disagreement"] == pytest.approx(1/3)
    assert result["other_effort_disagreement"] == pytest.approx(2/3)
    assert result["paired"]["round_one_gains"] == 1
    assert result["paired"]["tie"] == 1
    assert boot([.5,.5,.5], 200) == [.5,.5]
