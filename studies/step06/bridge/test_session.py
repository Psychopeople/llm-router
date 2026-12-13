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


@pytest.mark.parametrize("kind", ["request", "episode"])
@pytest.mark.parametrize("confirmed", [True, False])
def test_feedback_content_id_and_uncertain_delivery(tmp_path, kind, confirmed):
    from .api import digest
    from .test_api import state
    group, _ = setup(tmp_path)
    received = []

    def callback(**kw):
        received.append(kw)
        if not confirmed:
            raise OSError("lost acknowledgement")

    setattr(group.router, f"on_{kind}_complete", callback)
    if kind == "request":
        snapshot = state()
        identity = [snapshot.experiment_id, snapshot.group, snapshot.session_id, snapshot.request_id]
        payload = dict(state=asdict(snapshot), decision=asdict(RouterDecision("medium")),
                       response={"content":"private callback content"}, usage={"prompt_tokens":5}, cost=.01)
        changed = dict(payload, cost=.02)
    else:
        identity = ["exp","g","sess","iid"]
        payload = dict(instance_id="iid", trajectory={"messages":["private callback content"]},
                       resolved=True, total_cost=.01, total_tokens=5)
        changed = dict(payload, resolved=False)
    folder = tmp_path/"feedback"
    key = digest([kind,identity])
    if confirmed:
        feedback(group, tmp_path, kind, identity, payload)
        feedback(group, tmp_path, kind, identity, dict(reversed(list(payload.items()))))
    else:
        with pytest.raises(OSError):
            feedback(group, tmp_path, kind, identity, payload)
        with pytest.raises(RuntimeError, match="Unconfirmed"):
            feedback(group, tmp_path, kind, identity, payload)
    claim = (folder/key).read_bytes()
    with pytest.raises(ValueError, match="conflict.*"+key):
        feedback(group, tmp_path, kind, identity, changed)
    assert (folder/key).read_bytes() == claim
    record = json.loads((folder/"conflicts.jsonl").read_text())
    assert record["kind"] == kind and record["event_id"] == key
    assert record["stored_digest"] == digest(payload) and record["incoming_digest"] == digest(changed)
    assert record["done_present"] == confirmed and "private callback content" not in str(record)
    assert len(received) == 1


@pytest.mark.parametrize("bad", ["identity", "event_id", "done_id", "done_digest", "orphan", "partial"])
def test_corrupt_feedback_markers_fail_closed(tmp_path, bad):
    from .api import digest
    group, _ = setup(tmp_path)
    seen = []
    group.router.on_episode_complete = lambda **kw: seen.append(kw)
    args = (group, tmp_path, "episode", ["k"], {"resolved":True})
    feedback(*args)
    key = digest(["episode", ["k"]])
    path = tmp_path/"feedback"/(key+(".done" if bad.startswith("done") else ""))
    if bad == "partial":
        path.write_bytes(b"{")
    elif bad == "orphan":
        path.unlink()
    else:
        data = json.loads(path.read_text())
        field = {"identity":"identity", "event_id":"event_id", "done_id":"event_id",
                 "done_digest":"payload_digest"}[bad]
        data[field] = "mismatch"
        path.write_text(json.dumps(data))
    with pytest.raises((ValueError, RuntimeError), match=key):
        feedback(*args)
    assert len(seen) == 1


def test_legacy_feedback_receipt_compares_original_payload(tmp_path):
    from .api import digest
    from .session import write
    group, _ = setup(tmp_path)
    folder = tmp_path/"feedback"
    folder.mkdir()
    key = digest(["episode", ["legacy"]])
    write(folder/key, dict(kind="episode", identity=["legacy"], payload_digest=digest({"resolved":True})))
    write(folder/(key+".done"), dict(event_id=key))
    feedback(group, tmp_path, "episode", ["legacy"], {"resolved":True})
    with pytest.raises(ValueError, match="conflict"):
        feedback(group, tmp_path, "episode", ["legacy"], {"resolved":False})
    assert group.router.graded == []
