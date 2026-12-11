"""离线验证实验别名、按组隔离、文本观察处理和审计报表。"""

import json
from copy import deepcopy

import httpx
import pytest

from app.config import ContextEngineeringConfig
from app.main import create_app
from app.policy.handoff import process_context
from conftest import StreamingASGITransport
from scripts.analyze_logs import main as report


CHAT = "/v1/chat/completions"
RESPONSES = "/v1/responses"
DRY = "/debug/dry_run"


@pytest.mark.parametrize(("endpoint", "key"), [(CHAT, "messages"), (RESPONSES, "input")])
async def test_alias_and_header_union_preserves_raw_model(gateway, endpoint, key):
    gateway.config["slow_judge"] = {"enabled": True, "base_url": "http://judge.local/classify"}
    gateway.config["context_engineering"] = {"masking": {"keep_recent_tool_outputs": 0, "mask_batch_stride": 1}}
    gateway.save()
    tag = "auto-router+no_slow_path+no_masking"
    body = {"model": tag, key: [{"role": "user", "content": "Review the report."},
                               {"role": "user", "content": "Design a report. " * 100}]}
    headers = {"X-Router-Ablation": "NO_CACHE_PENALTY, no_masking, no_handoff"}
    async with gateway.run() as client:
        baseline = (await client.post(DRY, json={**body, "model": "auto-router"})).json()
        assert baseline["masking_triggered"] and baseline["signals"]["would_consult_judge"]
        trace = (await client.post(DRY, json=body, headers=headers)).json()
        assert trace["experiment_tag"] == tag
        assert trace["ablations"] == ["no_cache_penalty", "no_handoff", "no_masking", "no_slow_path"]
        assert trace["switch_penalty_details"]["cache_policy_ablated"] and not trace["masking_triggered"]
        assert not trace["signals"].get("would_consult_judge")
        assert not gateway.upstream.requests
        result = await client.post(endpoint, json=body, headers=headers)
        assert result.status_code == 200 and result.headers["x-route-path"] == "fast_rule"
        assert result.headers["x-routed-profile"] == trace["chosen_profile"] == baseline["chosen_profile"]
        explicit = await client.post(DRY, json={**body, "model": "high+no_masking"})
        assert explicit.json()["chosen_profile"] == "high" and explicit.json()["decision_path"] == "explicit"
        rejected = await client.post(endpoint, json={**body, "model": "auto-router+typo"})
        assert rejected.status_code == 400
    (_, headers, sent), = gateway.upstream.requests
    assert sent["model"] == "mock-engine" and sent[key] == body[key]
    assert "x-router-ablation" not in headers and not gateway.upstream.judge_requests
    assert [(r["experiment_tag"], r["status_code"]) for r in gateway.records()] == [(tag, 200), ("auto-router+typo", 400)]


def test_old_user_text_and_tool_outputs_share_one_window():
    long_text = "HEAD\n" + "中" * 1900 + "\nTAIL"
    history = [
        {"role": "system", "content": long_text},
        {"role": "user", "content": long_text},
        {"role": "tool", "content": long_text},
        {"role": "user", "content": long_text},
        {"role": "user", "content": [{"type": "text", "text": long_text}]},
        {"role": "system", "content": long_text},
        {"role": "user", "content": "Keep the format."},
        {"role": "user", "content": long_text},
        {"role": "tool", "content": "ok"},
    ]
    config = ContextEngineeringConfig.model_validate({"masking": {"keep_recent_tool_outputs": 2, "mask_batch_stride": 1}})
    original = deepcopy(history)
    result = process_context(history, config, upgrade=False, failed=False)
    assert history == original and result.masking_triggered and not result.handoff_triggered
    assert result.messages[2]["content"].startswith("[Masked tool output")
    masked = result.messages[3]["content"]
    assert masked.startswith("HEAD\n") and masked.endswith("\nTAIL") and len(masked) < len(long_text)
    assert all(result.messages[i] is history[i] for i in (0, 1, 4, 5, 6, 7, 8))
    repeat = process_context(result.messages, config, upgrade=False, failed=False)
    assert repeat.messages is result.messages
    intact = process_context(history, config, upgrade=False, failed=False, ablations=frozenset({"no_masking"}))
    assert intact.messages is history


def test_short_plain_user_observation_consumes_the_recent_slot():
    history = [{"role": "user", "content": text} for text in ("Task", "long output" * 300, "ok")]
    config = ContextEngineeringConfig.model_validate({"masking": {"keep_recent_tool_outputs": 1, "mask_batch_stride": 1}})
    result = process_context(history, config, upgrade=False, failed=False)
    assert result.masking_triggered and result.messages[2] is history[2]
    assert len(result.messages[1]["content"]) < len(history[1]["content"])


@pytest.mark.parametrize(("endpoint", "key"), [(CHAT, "messages"), (RESPONSES, "input")])
async def test_group_separates_automatic_sessions_and_explicit_id_wins(gateway, endpoint, key):
    body = {key: [{"role": "user", "content": "Same issue in every group."}]}
    a, b = ({"X-Router-Experiment-Group": label} for label in ("baseline", "ablation"))
    async with gateway.run() as client:
        first = await client.post(endpoint, json=body, headers=a)
        group_a = first.headers["x-session-id"]
        body[key].append({"role": "assistant", "content": "Working on it."})
        again = (await client.post(DRY, json=body, headers=a)).json()
        other = (await client.post(DRY, json=body, headers=b)).json()
        ungrouped = (await client.post(DRY, json=body)).json()
        explicit = (await client.post(DRY, json=body, headers={**b, "X-Session-Id": "my-session"})).json()
        assert (again["session_id"], again["step_index"]) == (group_a, 2)
        assert other["step_index"] == ungrouped["step_index"] == 1
        assert len({group_a, other["session_id"], ungrouped["session_id"]}) == 3
        assert explicit["session_id"] == "my-session"
    assert "x-router-experiment-group" not in gateway.upstream.requests[0][1]


@pytest.mark.parametrize(("tag", "handoff"), [("auto-router", True), ("auto-router+no_handoff", False)])
@pytest.mark.parametrize(("endpoint", "key"), [(CHAT, "messages"), (RESPONSES, "input")])
async def test_mini_observations_keep_command_fences_and_respect_new_tasks(gateway, tag, handoff, endpoint, key):
    fence = "```mswea_bash_command\nprintf '%s\\n' 'actual command'\n```"
    first_task = {"role": "user", "content": "<returncode>1</returncode>\n<output>Task text</output>"}
    previous = {"role": "assistant", "content": "I suspect this concerns the previous task.\n" + fence}
    fresh_task = {"role": "user", "content": "Now check the second file."}
    guess = {"role": "assistant", "content": "Perhaps the file moved.\n\n" + fence}
    failed = {"role": "user", "content": "<exception>signal</exception>\n<returncode>-9</returncode>\n"
                                         "<warning>truncated</warning><output_head>log</output_head>"}
    prefix = [{"role": "system", "content": "Keep the commands."}, first_task]
    async with gateway.run() as client:
        preview = (await client.post(DRY, json={key: prefix})).json()
        assert not preview["signals"]["failure"]
        first = await client.post(endpoint, json={key: prefix})
        assert first.headers["x-routed-profile"] == "low"
        body = {"model": tag, key: [*prefix, previous, failed, fresh_task, guess, failed]}
        trace = (await client.post(DRY, json=body)).json()
        assert trace["signals"]["failure"] and trace["chosen_profile"] == "high"
        assert trace["handoff_triggered"] is handoff
        result = await client.post(endpoint, json=body)
        assert result.headers["x-handoff-triggered"] == str(handoff).lower()
        healthy = {key: [*prefix, guess, {"role": "user", "content": "<returncode>0</returncode>\n<output>ok</output>"}]}
        assert not (await client.post(DRY, json=healthy)).json()["signals"]["failure"]
    sent = gateway.upstream.requests[-1][2][key]
    assert sent[:5] == body[key][:5] and sent[-1] == failed
    assert sent[5]["content"].endswith("\n\n" + fence)
    assert ("Perhaps" in sent[5]["content"]) is not handoff


async def test_environment_paths_and_explicit_precedence(gateway, tmp_path, monkeypatch):
    custom_log = tmp_path / "by-env" / "audit.jsonl"
    gateway.config["profiles"][0]["id"] = "custom"
    gateway.save()
    monkeypatch.setenv("ROUTER_CONFIG_PATH", str(gateway.path))
    monkeypatch.setenv("ROUTER_LOG_PATH", str(custom_log))
    app = create_app(upstream_transport=StreamingASGITransport(gateway.upstream))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://gateway.local") as client:
            response = await client.post(CHAT, json={"messages": [{"role": "user", "content": "Hi"}]})
            assert response.headers["x-routed-profile"] == "custom"
    assert json.loads(custom_log.read_text(encoding="utf-8"))["experiment_tag"] == "auto-router"
    monkeypatch.setenv("ROUTER_CONFIG_PATH", str(tmp_path / "missing.yaml"))
    monkeypatch.setenv("ROUTER_LOG_PATH", str(tmp_path / "unused.jsonl"))
    async with gateway.run() as client:
        assert (await client.post(CHAT, json={"messages": [{"role": "user", "content": "Hi"}]})).status_code == 200
    assert len(gateway.records()) == 1 and not (tmp_path / "unused.jsonl").exists()


def test_report_groups_legacy_rows_and_aliases_by_original_model(tmp_path, monkeypatch, capsys):
    log = tmp_path / "log.jsonl"
    rows = [{"session_id": "a", "experiment_tag": "auto-router+no_masking"},
            {"session_id": "b", "experiment_tag": "auto-router+no_masking"},
            {"session_id": "a", "experiment_tag": "auto-router"}, {"session_id": "legacy"}]
    log.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    monkeypatch.setenv("ROUTER_LOG_PATH", str(log))
    assert report(["--group-by", "tag"]) == 0
    text = capsys.readouterr().out
    assert "| 标签 auto-router | 标签 auto-router+no_masking | 标签 未记录标签 |" in text
    assert "| 请求总数 | 4 | 1 | 2 | 1 |" in text
    monkeypatch.setenv("ROUTER_LOG_PATH", str(tmp_path / "missing.jsonl"))
    assert report(["--input", str(log), "--group-by", "tag"]) == 0
