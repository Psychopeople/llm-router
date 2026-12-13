from dataclasses import asdict
import json

import pytest

from .api import Group, RouterDecision
from .session import Session, episode_feedback, feedback

LIMITS = dict(cost_limit=0.10, step_limit=30, wall_time_limit_seconds=1800)


class Learning:
    def __init__(self):
        self.completed, self.graded = [], []

    def decide(self, state):
        assert "resolved" not in asdict(state)
        return RouterDecision("high" if self.graded else "low")

    def on_request_complete(self, state, decision, response, usage, cost):
        self.completed.append(state.request_id)

    def on_episode_complete(self, instance_id, trajectory, resolved, total_cost, total_tokens):
        self.graded.append(resolved)


def setup(tmp_path, mode="both"):
    group = Group(dict(group="g", mode="external_step", router={"factory":__name__ + ":Learning"}, feedback=mode))
    session = Session(group, tmp_path, "exp", "sess", "iid", "task", LIMITS)
    return group, session


def perform(session, index, status="completed"):
    key = f"{index:032x}"
    step, attempt = (1, index) if index < 3 else (2, 1)
    row = dict(calibration_id=key, step=step, attempt=attempt, session="sess", estimate=0.01,
               outcome="format_error" if status=="incomplete" else "error" if status=="failed" else "action")
    choice = session.begin(row, [{"role":"user", "content":"problem"}], None)
    receipt = dict(session_id="sess", calibration_id=key, profile="low", wire_effort="low", step_index=step,
                   attempt_index=attempt, wire_model="gpt-6-luna", prompt_cache_key="sess", status=status,
                   prompt_tokens=10, completion_tokens=3, cached_tokens=5, cache_write_tokens=4,
                   progress_status="initial" if index == 1 else "accepted",
                   progress_from=None if index == 1 else f"{index-1:032x}",
                   estimated_cost_usd=None if status=="failed" else .01)
    session.complete(row, receipt, {"status":status})
    with pytest.raises(ValueError):
        session.complete(row, receipt, {})
    return choice


def test_separate_attempt_and_commit_state(tmp_path):
    group, session = setup(tmp_path)
    perform(session, 1, "incomplete")
    assert session.previous is None and session.cost_nano == 10_000_000
    perform(session, 2)
    assert session.previous == "low" and session.cost_nano == 20_000_000
    perform(session, 3, "failed")
    assert session.tokens == 26 and session.previous == "low"
    assert session.cache["read_tokens"] == 10 and len(group.router.completed) == 2
    second = json.loads((tmp_path / "inputs" / (f"{2:032x}.json")).read_text())
    assert second["remaining_steps"] == 29 and second["remaining_budget"] == pytest.approx(.09)
    assert second["effort_history"][0]["committed"] is False and second["previous_effort"] is None


def test_feedback_and_isolation(tmp_path):
    group, session = setup(tmp_path)
    perform(session, 1)
    verdict = dict(issue="iid", arm="g", resolved=True, outcome="passed", grade_id="judge-1")
    with pytest.raises(ValueError):
        episode_feedback(group, tmp_path, "iid", session.ids, dict(verdict, grade_id=None), 0.01, 13)
    with pytest.raises(ValueError):
        episode_feedback(group, tmp_path, "iid", session.ids, {}, 0.01, 13)
    for _ in range(2):
        episode_feedback(group, tmp_path, "iid", session.ids, verdict, 0.01, 13)
    assert group.router.graded == [True]
    other = tmp_path / "other"
    other.mkdir()
    fresh, frozen = setup(other, "frozen")
    perform(frozen, 1)
    assert not fresh.router.completed and not fresh.router.graded


def test_callback_crash_is_not_automatically_resent(tmp_path):
    group, _ = setup(tmp_path)
    calls = []
    def fault(**kwargs):
        calls.append(1)
        raise OSError("outcome unknown")
    group.router.on_episode_complete = fault
    with pytest.raises(OSError):
        feedback(group, tmp_path, "episode", ["key"], {})
    with pytest.raises(RuntimeError):
        feedback(group, tmp_path, "episode", ["key"], {})
    assert calls == [1]
