"""Decision and data validation independent of any credentials or deployment."""
from training.effort_pilot.runtime import decide, _raw, _prob
import math
import pytest


def test_policy_saving_and_quality():
    assert decide([.87, .90, .90], [.0001, .002, .003]) == 1
    assert decide([.89, .90, .90], [.001, .002, .003]) == 0
    assert decide([.89, .90, .90], [.00196, .002, .003]) == 1
    assert decide([.81, .86, .90], [.001, .002, .003]) == 2
    with pytest.raises(ValueError):
        decide([math.nan, .90, .90], [.001, .002, .003])


def test_symmetric_tree_little_endian_leaf_selection():
    head = [2., .5, [[[[0, .1, 1], [1, .2, 2]], [1., 2., 3., 4.]]]]
    assert _raw(head, [.1, .2]) == 2.5
    assert _raw(head, [.2, .1]) == 4.5
    assert _raw(head, [.1, .3]) == 6.5
    assert _raw(head, [.2, .3]) == 8.5
    assert _prob(head, [.1, .2]) == pytest.approx(1/(1+math.exp(-2.5)))
    assert _prob(.33, []) == .33
