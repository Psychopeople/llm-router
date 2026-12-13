from .fleet import SHARDS


def test_no_task_shared_or_dropped():
    assert sorted(i for indices in SHARDS.values() for i in indices) == list(range(1, 19))
    assert SHARDS["deepswe"] == tuple(range(1, 7))
