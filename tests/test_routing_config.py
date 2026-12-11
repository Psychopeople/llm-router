import pytest


CHAT = "/v1/chat/completions"


@pytest.mark.parametrize(("profile", "expected_host"), [
    ("low", "upstream.local"),
    ("high", "strong.local"),
])
async def test_bad_httpx_url_rejects_reload_and_old_chat_still_works(gateway, chat, profile, expected_host):
    payload = {**chat, "model": profile}
    async with gateway.run() as client:
        before = await client.post(CHAT, json=payload)
        assert before.status_code == 200
        # Exercise both an inherited root URL and a profile-specific override.
        target = gateway.config if profile == "low" else gateway.config["profiles"][-1]
        target["base_url"] = "http://127.0.0.999/v1"
        gateway.save()
        reload_response = await client.post("/admin/reload")
        assert reload_response.status_code == 400
        assert "base_url" in reload_response.json()["error"]["message"]
        after = await client.post(CHAT, json=payload)
        assert after.status_code == 200
        assert after.json() == before.json()
        assert after.headers["X-Routed-Profile"] == before.headers["X-Routed-Profile"] == profile
    assert len(gateway.upstream.requests) == 2
    for url, _, body in gateway.upstream.requests:
        assert url.hostname == expected_host
        assert body["model"] == "mock-engine"


@pytest.mark.parametrize(("tool_output", "expected_profile"), [
    pytest.param("100 tests passed, 0 tests failed.", "low", id="zero-failures"),
    pytest.param("100 tests passed. Tests failed: 0.", "low", id="zero-counter-after-label"),
    pytest.param("0 tests failed in suite A. 3 tests failed in suite B.", "high", id="positive-failures"),
    pytest.param([
        {"type": "text", "text": "ordinary build output " * 800},
        {"type": "text", "text": "Traceback (most recent call last):\nValueError: mismatch"},
        *[{"type": "image_url", "image_url": {"url": "https://example.invalid/image"}}] * 20,
    ], "high", id="multipart-traceback-tail"),
])
async def test_tool_summary_drives_dry_run_and_forwarded_chat(gateway, chat, tool_output, expected_profile):
    chat["messages"].append({"role": "tool", "tool_call_id": "run-tests", "content": tool_output})
    async with gateway.run() as client:
        dry_run = await client.post("/debug/dry_run", json=chat)
        assert dry_run.status_code == 200
        trace = dry_run.json()
        assert trace["chosen_profile"] == expected_profile
        assert trace["signals"]["failure"] is (expected_profile == "high")
        assert trace["signals"]["sampled_chars"] <= 4096
        assert not gateway.upstream.requests
        response = await client.post(CHAT, json=chat)
        assert response.status_code == 200
        assert response.headers["X-Routed-Profile"] == expected_profile
    (_, _, forwarded), = gateway.upstream.requests
    assert forwarded["messages"] == chat["messages"]
    assert forwarded["reasoning_effort"] == expected_profile
