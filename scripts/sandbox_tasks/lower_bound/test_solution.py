"""检验插入位置、空列表与重复值。"""

from solution import lower_bound


def test_insertion_positions():
    assert lower_bound([], 3) == 0
    assert lower_bound([2, 4, 6], 5) == 2
    assert lower_bound([2, 4, 6], 7) == 3


def test_first_equal_value():
    assert lower_bound([2, 4, 4, 4, 6], 4) == 1
    assert lower_bound([2, 2], 2) == 0
