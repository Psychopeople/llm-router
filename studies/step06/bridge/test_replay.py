from pathlib import Path

import pytest

from .replay import demo, replay


def test_demo():
    assert [r["effort"] for r in demo()] == ["low", "medium", "high"]


def test_replay_p2_p3_if_available():
    root = Path("experiments/step06-wide-20261213T1143Z/snapshots")
    if not root.exists():
        pytest.skip("Local raw Step06 snapshots not distributed in Git")
    assert replay(root) == dict(episodes=48, requests=608, tool_returns=794,
                                multi_call_requests=156, low=217, medium=207, high=184)
