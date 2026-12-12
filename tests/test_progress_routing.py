"""Compare actual gateway traffic with independent shadow decisions."""
import json

import pytest

from app.progress import ProgressDelta
from scripts.progress_tracker import ProgressTracker
from test_progress_gateway import headers
from test_progress_tracker import ENV, SESSION, TARGET, OTHER, ref, tree, update


def prepare(gateway, **options):
    for index, profile in enumerate(gateway.config["profiles"]):
        profile.update(base_url="http://upstream.local/v1", expected_output_tokens=(128, 384, 768)[index])
    gateway.config.update(collect_progress=True, **options)
    gateway.save()


def failure_series():
    tracker = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    reg = {TARGET: "passed", OTHER: "failed"}
    return [None, update(tracker), update(tracker, 2, 1, results=reg),
            update(tracker, 3, 1, results=reg), update(tracker, 4, 1, results=reg),
            update(tracker, 5, 1, results=reg)]


def request(step, evidence, model, *, key=None):
    a = ref(step)
    if key:
        a["calibration_id"] = key
    delta = ProgressDelta.for_request(evidence, a["calibration_id"]) if evidence else None
    return dict(headers=headers(a, delta.model_dump_json() if delta else None),
                json={"model": model, "messages": [{"role": "user", "content": "plain observation"}]})


async def drive(gateway, model):
    async with gateway.run() as client:
        for step, row in enumerate(failure_series(), 1):
            result = await client.post("/v1/chat/completions", **request(step, row, model))
            assert result.status_code == 200
    return gateway.records()


async def test_auto_progress_governs_and_de_duplicates_without_consuming_dry_runs(gateway):
    prepare(gateway, progress_routing=True)
    series = failure_series()
    async with gateway.run() as client:
        assert "auto-progress" in {r["id"] for r in (await client.get("/v1/models")).json()["data"]}
        for step, row in enumerate(series, 1):
            req = request(step, row, "auto-progress")
            if step == 3:
                for _ in range(2):
                    plan = (await client.post("/debug/dry_run", **req)).json()
                    assert plan["chosen_profile"] == "high"
                gateway.upstream.failure = "unavailable"
                failed = await client.post("/v1/chat/completions", **request(step, row, "auto-progress", key="f" * 32))
                assert failed.status_code == 503
                gateway.upstream.failure = None
            result = await client.post("/v1/chat/completions", **req)
            assert result.status_code == 200
    logs = gateway.records()
    assert len(logs) == len(series) + 1
    assert logs[2]["progress_policy"] == logs[3]["progress_policy"]
    served = [r for r in logs if r["status_code"] == 200]
    assert [r["recommended_profile"] for r in served] == ["medium", "medium", "high", "medium", "medium", "medium"]
    assert [r["profile"] for r in served] == ["medium", "medium", "high", "high", "high", "medium"]
    assert served[3]["recommendation_reason"] == "M_already_handled"
    assert served[3]["progress_policy"]["used"] == 1
    assert served[3]["switch_blocked_by"] == "cooldown"
    assert all(r["decision_path"] == "progress_rule" and r["progress_policy"]["mode"] == "active" for r in served)
    for rec, (_, sent, payload) in zip(logs, gateway.upstream.requests, strict=True):
        assert payload["reasoning_effort"] == rec["profile"]
        assert "x-router-progress" not in sent and "progress" not in json.dumps(payload)
        assert TARGET not in json.dumps(rec)


@pytest.mark.parametrize("model", ["low", "auto-router"])
async def test_shadow_never_changes_messages_or_cooldown_or_main_decisions(gateway, model):
    prepare(gateway)
    before = await drive(gateway, model)
    sent = [r[2] for r in gateway.upstream.requests]
    gateway.upstream.requests.clear()
    gateway.log = gateway.log.with_name("shadow.jsonl")
    prepare(gateway, progress_shadow=True)
    after = await drive(gateway, model)
    assert all(r.get("progress_policy") for r in after), "the shadow decision is missing"
    assert sent == [r[2] for r in gateway.upstream.requests]
    for k in ("profile", "reason", "recommended_profile", "target_effort", "cooldown_remaining",
              "switch_triggered", "switch_blocked_by", "decision_path"):
        assert [r[k] for r in before] == [r[k] for r in after]
    assert [r["progress_policy"]["profile"] for r in after] == ["medium", "medium", "high", "high", "high", "medium"]
    assert all(r["progress_policy"]["mode"] == "shadow" for r in after)
    assert after[3]["progress_policy"]["used"] == 1


async def test_progress_is_disabled_by_default_and_invalid_or_missing_facts_fall_back(gateway):
    async with gateway.run() as client:
        req = request(1, None, "auto-progress")
        assert (await client.post("/v1/chat/completions", **req)).status_code == 400
    prepare(gateway, progress_routing=True)
    async with gateway.run() as client:
        for i, raw in enumerate([None, "invalid", None], 1):
            req = request(i, None, "auto-progress")
            if raw:
                req["headers"]["X-Router-Progress"] = raw
            res = await client.post("/v1/chat/completions", **req)
            assert res.headers["X-Routed-Profile"] == "medium"
    assert [r["progress_status"] for r in gateway.records()[-3:]] == ["initial", "invalid", "missing"]


async def test_shadow_audit_compares_the_entire_responses_payload_and_active_wire_effort():
    from app.schemas import CanonicalRequest
    from check_effort_shadow import audit_shadow

    batches = {"fixture": []}
    for step, row in enumerate(failure_series(), 1):
        req = request(step, row, "auto-router")
        body = CanonicalRequest(**req["json"], tool_choice="required")
        record = dict(session_id=SESSION, calibration_id=ref(step)["calibration_id"], step_index=step,
                      profile="medium")
        facts = ProgressDelta.for_request(row, record["calibration_id"]) if row else None
        batches["fixture"].append((body, record, facts))
    checks = await audit_shadow(batches, plan={})
    assert checks["identical_pairs"] == 24
    assert checks["wire_efforts"] == {"medium": 3, "high": 3}
    assert checks["accepted_per_arm"] == 5
    assert checks["mock_calls"] == 54
    assert checks["decision_with_progress"]["n"] == checks["pre_send"]["n"] == 6
    assert checks["decision_with_progress"]["p95_ms"] <= checks["pre_send"]["p95_ms"]
