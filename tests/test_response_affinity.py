import pytest

from app.state import SessionStore
from conftest import NATIVE_RESPONSE, response_event


RESPONSES = "/v1/responses"
DRY = "/debug/dry_run"


def test_response_mapping_evicts_oldest_completion():
    sessions = SessionStore(max_sessions=2)
    for key in ("first", "second", "third"):
        sessions.remember_response(key, key, "http://origin")
    assert sessions.response_origin("first") is None
    assert sessions.response_origin("second") == ("second", "http://origin")
    assert sessions.response_origin("third") == ("third", "http://origin")


async def test_unknown_parent_ids_get_distinct_stable_sessions(gateway):
    # A tool-only continuation has no system/user prefix to distinguish its task.
    items = [{"type": "function_call_output", "call_id": "cmd", "output": "ready"}]
    sessions = []
    async with gateway.run() as client:
        for parent in ("external-A", "external-B"):
            body = {"previous_response_id": parent, "input": items}
            reply = await client.post(RESPONSES, json=body)
            preview = (await client.post(DRY, json=body)).json()
            assert reply.status_code == 200 and reply.headers["x-session-id"] == preview["session_id"]
            assert preview["step_index"] == 2
            sessions.append(preview["session_id"])
        assert sessions[0] != sessions[1]


@pytest.mark.parametrize("stream", [False, True])
async def test_parent_retains_completed_session_and_provider(gateway, monkeypatch, stream):
    # The same provider serves low and medium. The high tier uses another base URL.
    parent_id = "resp-origin"
    monkeypatch.setitem(NATIVE_RESPONSE, "id", parent_id)
    if stream:
        response = {"output": [{"type": "message", "id": "nested-decoy", "text": "x" * 90000}],
                    "id": parent_id, "usage": NATIVE_RESPONSE["usage"]}
        terminal = response_event("response.completed", response=response)
        gateway.upstream.responses_chunks = [terminal[:30000], terminal[30000:80000], terminal[80000:]]
    async with gateway.run() as client:
        first = await client.post(RESPONSES, json={"input": "Start the task", "stream": stream},
                                  headers={"X-Session-Id": "original", "X-Force-Profile": "low"})
        assert first.status_code == 200
        monkeypatch.setitem(NATIVE_RESPONSE, "id", "resp-independent")
        second = await client.post(RESPONSES, json={"input": "Another task"},
                                   headers={"X-Session-Id": "independent", "X-Force-Profile": "high"})
        other = (await client.post(DRY, json={"input": [], "previous_response_id": second.json()["id"]})).json()
        assert (other["session_id"], other["step_index"], other["chosen_profile"]) == ("independent", 2, "high")
        monkeypatch.setitem(NATIVE_RESPONSE, "id", "resp-child")
        body = {"previous_response_id": parent_id, "input": "Traceback (most recent call last):"}
        preview = (await client.post(DRY, json=body)).json()
        assert (preview["session_id"], preview["step_index"], preview["chosen_profile"]) == ("original", 2, "medium")
        followup = await client.post(RESPONSES, json=body)
        assert followup.headers["x-session-id"] == "original" and followup.headers["x-routed-profile"] == "medium"
        assert gateway.upstream.requests[-1][0].hostname == "upstream.local"
        assert gateway.upstream.requests[-1][2]["previous_response_id"] == parent_id
        override = (await client.post(DRY, json=body, headers={"X-Session-Id": "another-session"})).json()
        assert (override["session_id"], override["step_index"], override["chosen_profile"]) == ("another-session", 1, "medium")
        gateway.config["profiles"] = [gateway.config["profiles"][-1]]
        gateway.save()
        assert (await client.post("/admin/reload")).status_code == 200
        assert (await client.post(RESPONSES, json=body)).status_code == 400
        assert len(gateway.upstream.requests) == 3


async def test_continuation_slow_judge_receives_only_origin_profiles(gateway):
    gateway.config["slow_judge"] = {"enabled": True, "protocol": "jev", "base_url": "http://judge.local/classify"}
    gateway.save()
    async with gateway.run() as client:
        first = await client.post(RESPONSES, json={"input": "Hello"}, headers={"X-Force-Profile": "low"})
        body = {"previous_response_id": first.json()["id"], "input": "Design a database migration."}
        result = await client.post(RESPONSES, json=body)
        offered = gateway.upstream.judge_requests[-1]["candidates"]
        assert [candidate["id"] for candidate in offered] == ["low", "medium"]
        # The mock judge always requests high. Its invalid target falls back within the origin pool.
        assert result.headers["x-route-path"] == "fallback_slow_error" and result.headers["x-routed-profile"] == "medium"
        assert gateway.upstream.requests[-1][0].hostname == "upstream.local"


async def test_failed_stream_does_not_bind_the_announced_response_id(gateway):
    gateway.upstream.responses_chunks = [response_event("response.created", response={"id": "resp-failed"}),
                                         response_event("response.failed")]
    async with gateway.run() as client:
        await client.post(RESPONSES, json={"input": "Start", "stream": True}, headers={"X-Session-Id": "failed"})
        preview = (await client.post(DRY, json={"input": [], "previous_response_id": "resp-failed"})).json()
        assert preview["session_id"] != "failed" and preview["step_index"] == 1
