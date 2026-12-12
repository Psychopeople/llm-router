from decimal import Decimal
import json
import subprocess

import pytest

from app.schemas import ModelProfile
from app.telemetry import AuditRecord
from scripts import run_calibration as runner
from scripts import calibration_report as report


def profile():
    return ModelProfile.model_validate(runner.plan_for("check")[0]["profile"])


def sample():
    return {"prompt_tokens": 100, "completion_tokens": 20, "completion_tokens_details": {"reasoning_tokens": 7},
            "prompt_tokens_details": {"cached_tokens": 40, "cache_write_tokens": 50, "cache_creation_tokens": 50,
                                      "cache_write_tokens_details": {"ttl_12h_tokens": 10, "ttl_30m_tokens": 40}}}


def test_billing_mutually_exclusive_prices_and_aliases():
    record = AuditRecord()
    u = sample()
    record.capture_usage(u, profile())
    assert (record.uncached_tokens, record.cached_tokens, record.cache_write_tokens,
            record.cache_write_12h_tokens, record.reasoning_tokens) == (10, 40, 50, 10, 7)
    assert record.estimated_cost_usd == pytest.approx((1 + .4 + 5 + 2.5 + 10) / 1e6)
    del u["prompt_tokens_details"]["cache_write_tokens"]
    record.capture_usage(u, profile())
    assert record.estimated_cost_usd == pytest.approx(.0000189)
    u["prompt_tokens_details"].pop("cache_creation_tokens")
    record.capture_usage(u, profile())
    assert record.estimated_cost_usd is None


def test_recompute_per_component_from_serialized_counts():
    event = dict(estimated_cost_usd=.0000189, prompt_tokens=100, uncached_tokens=10, cached_tokens=40,
                 cache_write_tokens=50, cache_write_12h_tokens=10, completion_tokens=20)
    amounts = report.components(event, profile())
    assert sum(map(Decimal, amounts.values())) == Decimal(".0000189")
    assert Decimal(amounts["write_30m_usd"]) == Decimal(".000005")
    assert report.populated({"usage": {"read": 0, "extra": None}}) == {"usage": {"read": 0}}
    with pytest.raises(ValueError, match="Component"):
        report.components(dict(event, estimated_cost_usd=.001), profile())
    with pytest.raises(ValueError, match="partition"):
        report.components(dict(event, prompt_tokens=101), profile())
    assert set(report.components({"estimated_cost_usd": None}, profile()).values()) == {None}


@pytest.mark.parametrize("bad", [{"cache_creation_tokens": 1}, {"cache_write_tokens_details": {}},
                                 {"cached_tokens": 80}, {"cached_tokens": -2},
                                 {"cache_write_tokens_details": {"ttl_12h_tokens": 51}},
                                 {"cache_write_tokens_details": {"ttl_12h_tokens": 5, "ttl_30m_tokens": 40}}])
def test_unknown_or_inconsistent_split_has_no_estimate(bad):
    u = sample()
    u["prompt_tokens_details"].update(bad)
    record = AuditRecord()
    record.capture_usage(u, profile())
    assert record.estimated_cost_usd is None


async def test_opaque_attempt_key_logged_for_success_and_invalid_input_only(gateway, chat):
    key = "a124" * 8
    headers = {"X-Router-Calibration-Id": key, "X-Agent-Step": "9"}
    async with gateway.run() as client:
        for body in (chat, {"messages": []}):
            await client.post("/v1/chat/completions", json=body, headers=headers)
        await client.post("/v1/chat/completions", json=chat, headers={"X-Router-Calibration-Id": "sensitive"})
    ok, invalid, ignored = gateway.records()
    assert ok["calibration_id"] == invalid["calibration_id"] == key
    assert ok["step_index"] == invalid["step_index"] == 9
    assert invalid["status_code"] == 400 and not invalid["estimated_cost_usd"]
    assert ok["pre_send_ms"] >= ok["session_wait_ms"] + ok["decision_ms"]
    assert ignored["calibration_id"] is None
    assert "x-router-calibration-id" not in gateway.upstream.requests[0][1]


def test_dry_run_balances_order_and_never_contacts_a_model(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("subprocess"))
    args = runner.options(["--run-id", "run", "--output-root", str(tmp_path), "--stage", "all", "--dry-run"])
    runner.run(args)
    data = json.loads(capsys.readouterr().out)
    assert [arm for arm, _ in data["order"]] == ["text", "native", "native", "text"]
    assert len(set(map(tuple, data["order"]))) == 4
    assert data["profile"] == "medium" and data["limits"]["max_consecutive_format_errors"] == 2
    assert not list(tmp_path.iterdir())


def test_no_duplicate_or_unprepared_generation(tmp_path):
    plan, _ = runner.plan_for("trial")
    args = runner.options(["--run-id", "trial", "--output-root", str(tmp_path), "--stage", "generate"])
    root = tmp_path / args.run_id
    root.mkdir()
    (root / "manifest.json").write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="preparation"):
        runner.run(args)
    for iid in plan["cases"]:
        d = root / "baseline" / iid
        d.mkdir(parents=True)
        (d / "visible.json").write_text("{}")
    with pytest.raises(ValueError, match="preparation"):
        runner.run(args)
    (root / "preparation.complete").touch()
    (root / "generation.started").touch()
    with pytest.raises(FileExistsError):
        runner.run(args)


def test_missing_counter_does_not_turn_into_zero_or_savings():
    row = dict(outcome="error", attempt=1, status_code=400, estimated_cost_usd=None,
               prompt_tokens=None, uncached_tokens=None, cached_tokens=None, cache_write_tokens=None,
               cache_write_12h_tokens=None, completion_tokens=None, reasoning_tokens=None)
    retry = dict(row, outcome="format_error", attempt=2, completion_tokens=20, estimated_cost_usd=.01, status_code=200)
    summary = report.summarize([row, retry])
    assert summary["priced"] == 1 and summary["cost"] is None and summary["known_cost"] == .01
    assert summary["retries"] == summary["formats"] == 1 and summary["format_output"] == 20
    assert summary["format_cost"] == .01 and summary["policy_p95"] is None
    with pytest.raises(ValueError, match="duplicated"):
        report.indexed([{"calibration_id": "a"}] * 2)


@pytest.mark.parametrize("changes", [{"executed": 0}, {"exit_code": 5}, {"collection_errors": ["a.py"]},
                                     {"python": "/bin/python"}, {"outcomes": {"other.py::test_a": {"call": "passed"}}}])
def test_unverifiable_pytest_results_are_not_passes(tmp_path, changes):
    env = dict(python="/testbed/bin/python", cwd="/testbed")
    session = dict(**env, selected=1, executed=1, deselected=0, exit_code=0, collection_errors=[],
                   outcomes={"a.py::test_a": {"setup": "passed", "call": "passed", "teardown": "passed"}})
    check = dict(environment=env, target="a.py", exit_code=0, sessions=[session])
    (tmp_path / "visible.json").write_text(json.dumps(check))
    assert report.visible_label(report.visible(tmp_path)) == "1/0/0"
    session.update(changes)
    (tmp_path / "visible.json").write_text(json.dumps(check))
    assert report.visible_label(report.visible(tmp_path)) == "未验证"
    assert report.visible_label(None) == "未验证"


def test_mismatched_frozen_patch_and_official_sets_are_rejected(tmp_path):
    (tmp_path / "visible.json").write_text('{"patch_sha256":"stale"}')
    with pytest.raises(ValueError, match="different patch"):
        report.visible(tmp_path, "new")
    arm = tmp_path / "text"
    arm.mkdir()
    (arm / "evaluation.json").write_text('{"submitted_ids":["other"]}')
    with pytest.raises(ValueError, match="test set"):
        report.official(tmp_path, {"instance_ids":["a"]}, "text", "a", {})
