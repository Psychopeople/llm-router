"""检验闭区间相交、嵌套及输入保留行为。"""

from solution import merge_intervals


def test_disjoint_and_nested():
    assert merge_intervals([]) == []
    intervals = [[9, 10], [2, 3], [1, 4]]
    assert merge_intervals(intervals) == [[1, 4], [9, 10]]
    assert intervals == [[9, 10], [2, 3], [1, 4]]


def test_touching_endpoints():
    assert merge_intervals([[5, 5], [1, 3], [3, 5]]) == [[1, 5]]
