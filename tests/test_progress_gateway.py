import json

import pytest
from pydantic import ValidationError

from app.plugins.harness_signals import HarnessSignals
from app.progress import MAX_HEADER, ProgressDelta, receive_progress
from app.state import SessionState
from scripts.progress_tracker import ProgressTracker
from test_progress_tracker import ENV, OTHER, SESSION, TARGET, pytest_run, ref, tree, update


def receive(raw, state, current):
    return receive_progress(raw, state, session=current["session"], key=current["calibration_id"],
                            step=current["step"], attempt=current["attempt"])


def prior(a, progress=None):
    return SessionState(last_attempt_id=a["calibration_id"], last_attempt_index=a["attempt"],
                        step_index=a["step"], progress=progress)


def headers(a, message=None):
    values = {"X-Router-Calibration-Id": a["calibration_id"], "X-Agent-Attempt": str(a["attempt"]),
              "X-Agent-Step": str(a["step"]), "X-Session-Id": a["session"]}
    if message is not None:
        values["X-Router-Progress"] = message
    return values


def delta_pair():
    tracker = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    first = ProgressDelta.for_request(update(tracker), ref(2)["calibration_id"])
    second = ProgressDelta.for_request(update(tracker, 2, 1), ref(3)["calibration_id"])
    return first, second


def test_multiple_test_invocations_count_only_confirmed_regressions():
    tracker = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    update(tracker)
    a = ref(2)
    edited = tree(1)
    runs = [pytest_run(a, edited["version"], results={TARGET: "failed", OTHER: "failed"}),
            pytest_run(a, edited["version"], results={"test_x.py::test_x": "passed"})]
    row = tracker.observe(a, action=dict(calibration_id=a["calibration_id"], exit_code=0), workspace=edited,
                          sessions=runs)
    assert row["kind"] == "new_regression" and row["checks"][1]["new_failures"] is None
    delta = ProgressDelta.for_request(row, ref(3)["calibration_id"])
    assert delta.new_failures == 1 and delta.fixed is None and delta.tests == "failed"


@pytest.mark.parametrize("changes", [{"version_end": "old"}, {"environment_version": "d" * 64,
                                                            "environment_end": "d" * 64}])
def test_inconsistent_batch_does_not_seed_the_next_baseline(changes):
    tracker = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    a = ref()
    initial = tree(0)
    runs = [pytest_run(a, initial["version"]), pytest_run(a, initial["version"], **changes)]
    row = tracker.observe(a, action=dict(calibration_id=a["calibration_id"], exit_code=0), workspace=initial,
                          sessions=runs)
    assert row["kind"] == "unverified_tests"
    assert row["tested_version"] is None and row["tests"] == "unknown"
    later = update(tracker, 2, 1, results={TARGET: "passed", OTHER: "failed"})
    assert later["checks"][0]["new_failures"] is None
    assert later["kind"] == "test_failure"


def test_digest_is_bounded_even_with_many_private_tests_and_retries():
    tracker = ProgressTracker(SESSION, ENV, tree(0))
    attempt = ref(outcome="format_error")
    error = ProgressDelta.for_request(tracker.observe(attempt), ref(1, 2)["calibration_id"])
    value = error.model_dump_json()
    assert receive(value, prior(attempt), ref(1, 2)) == ("accepted", error)
    assert receive(value, prior(attempt), dict(ref(1, 2), step=2)) == ("out_of_order", None)
    row = update(tracker, retry=2, results={f"private.py::test_{i}": "passed" for i in range(1500)})
    delta = ProgressDelta.for_request(row, ref(2)["calibration_id"])
    raw = delta.model_dump_json()
    assert "private" not in raw and "paths" not in raw and "checks" not in raw and len(raw) < MAX_HEADER
    assert delta.covered == 1500
    assert receive(raw, prior(ref(1, 2), error), ref(2)) == ("accepted", delta)


def test_out_of_order_old_and_mismatched_updates_never_propagate():
    first, second = delta_pair()
    assert first.kind == "first_reproduction" and second.kind == "repeated_failure"
    assert receive(first.model_dump_json(), prior(ref()), ref(2)) == ("accepted", first)
    state = prior(ref(2), first)
    assert receive(second.model_dump_json(), state, ref(3)) == ("accepted", second)
    for patch, reason in [
        ({"session": "0" * 32}, "unmatched"), ({"next_id": "1" * 32}, "unmatched"),
        ({"attempt": 2}, "unmatched"), ({"calibration_id": "b" * 32}, "unmatched"),
        ({"step": 1}, "unmatched"), ({"previous_version": "c" * 64}, "stale"),
        ({"revision": 0}, "stale"), ({"environment_id": "d" * 64}, "stale"),
        ({"tested_version": "e" * 64}, "invalid"), ({"step": True}, "invalid"),
        ({"model_claim": "solved"}, "invalid"), ({"kind": "submitted"}, "terminal"),
    ]:
        bad = json.dumps(dict(second.model_dump(), **patch))
        assert receive(bad, state, ref(3)) == (reason, None)
    assert receive(first.model_dump_json(), state, ref(3)) == ("unmatched", None)
    assert receive(second.model_dump_json(), state, dict(ref(3), step=5)) == ("out_of_order", None)
    assert receive(second.model_dump_json(), prior(ref(2)), ref(3)) == ("stale", None)
    for raw in ("{}", "bad-json", "x" * (MAX_HEADER + 1), "字"):
        assert receive(raw, state, ref(3)) == ("invalid", None)
    with pytest.raises(ValidationError):
        ProgressDelta.model_validate(dict(first.model_dump(), covered=0))


@pytest.mark.parametrize("enabled", [False, True])
async def test_gateway_accepts_only_the_previous_observation_and_never_sends_it_upstream(gateway, chat,
                                                                                          monkeypatch, enabled):
    gateway.config["collect_progress"] = enabled
    gateway.save()
    captured = []
    original = HarnessSignals.extract

    def inspect(self, ctx):
        original(self, ctx)
        captured.append(ctx.signals.get("progress"))

    monkeypatch.setattr(HarnessSignals, "extract", inspect)
    first, second = delta_pair()
    async with gateway.run() as client:
        for a, payload in ((ref(), None), (ref(2), first.model_dump_json()), (ref(3), first.model_dump_json()),
                           (ref(4), None), (ref(5), '{"secret":"not logged"}')):
            response = await client.post("/v1/chat/completions", json=chat, headers=headers(a, payload))
            assert response.status_code == 200
            # There is deliberately no new routing policy in Step 02.
            assert response.headers["x-routed-profile"] == "low"
    rows = gateway.records()
    assert captured == [None, first.model_dump() if enabled else None, None, None, None]
    assert [row["progress_status"] for row in rows] == (
        ["initial", "accepted", "unmatched", "missing", "invalid"] if enabled else [None] * 5)
    assert rows[1]["progress_digest"] == (first.digest() if enabled else None)
    assert rows[1]["progress_from"] == (ref()["calibration_id"] if enabled else None)
    assert "not logged" not in gateway.log.read_text()
    for _, sent, body in gateway.upstream.requests:
        assert "x-router-progress" not in sent and first.calibration_id not in json.dumps(body)
        assert body["messages"] == chat["messages"]


async def test_failed_upstream_does_not_consume_evidence_or_advance_the_session(gateway, chat):
    gateway.config["collect_progress"] = True
    gateway.save()
    first, _ = delta_pair()
    async with gateway.run() as client:
        endpoint = "/v1/chat/completions"
        await client.post(endpoint, json=chat, headers=headers(ref()))
        gateway.upstream.failure = "unavailable"
        response = await client.post(endpoint, json=chat, headers=headers(ref(2), first.model_dump_json()))
        assert response.status_code == 503
        gateway.upstream.failure = None
        next_try = dict(ref(2), calibration_id="f" * 32)
        rebound = first.model_copy(update={"next_id": next_try["calibration_id"]})
        response = await client.post(endpoint, json=chat, headers=headers(next_try, rebound.model_dump_json()))
        assert response.status_code == 200
    assert [row["progress_status"] for row in gateway.records()] == ["initial", "accepted", "accepted"]
