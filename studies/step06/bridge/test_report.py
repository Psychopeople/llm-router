from hashlib import sha256

import pytest

from .api import Group, digest
from .report import summarize, records
from .run import read
from .session import Session, append, write


def archive(tmp_path, trial=None, raw=True):
    groups = [{"group":"base", "mode":"fixed_medium"}, trial or {"group":"low", "mode":"fixed_low"}]
    if raw:
        (tmp_path/"fleet").mkdir()
    case = dict(host="a", issue="iid", image="docker", base_commit="sha")
    spec = dict(experiment_id="x", groups=groups, cases=[case])
    env = dict(image="docker", base_commit="sha")
    write(tmp_path/"experiment.json", spec)
    write(tmp_path/"manifest.json", dict(bridge=dict(spec=digest(spec)), run_id="x", cases={"iid":"unused"},
                                        model="gpt-6-luna"))
    (tmp_path/"pins").mkdir()
    write(tmp_path/"pins/iid.json", dict(case, environment=env, order=["base","low"]))
    for cfg, passed, cost in zip(groups, [False, True], [.02, .01]):
        arm = cfg["group"]
        d = tmp_path/"runs"/arm/"iid"
        d.mkdir(parents=True)
        key = "r"+arm
        limits = dict(step_limit=30, cost_limit=.1, wall_time_limit_seconds=1800)
        session = Session(Group(cfg), d, "x", arm, "iid", "same", limits)
        usage = dict(prompt_tokens=100, completion_tokens=20, total_tokens=120,
                     completion_tokens_details=dict(reasoning_tokens=5))
        attempt = dict(session=arm, calibration_id=key, step=1, attempt=1, outcome="action",
                       estimate=cost, usage=usage)
        selected = session.begin(attempt, [{"role":"user", "content":"same"}], None)
        effort = selected["forced"] or "medium"
        rec = dict(session_id=arm, calibration_id=key, step_index=1, attempt_index=1, status="completed",
                   prompt_cache_key=arm, wire_model="gpt-6-luna", profile=effort, wire_effort=effort,
                   progress_status="initial", estimated_cost_usd=cost, prompt_tokens=100, completion_tokens=20,
                   reasoning_tokens=5, decision_path="forced" if selected["forced"] else "progress_rule",
                   recommended_profile="high", committed_effort=effort)
        session.complete(attempt, rec, dict(usage=usage))
        if raw:
            append(tmp_path/"fleet/receipts.jsonl", rec)
        write(d/"environment.json", env)
        write(d/"options.json", dict(source="P2", problem="problem", config={}, session=arm,
                                     group_config_hash=digest(cfg)))
        write(d/"attempts.jsonl", attempt)
        write(d/"progress.jsonl", dict(calibration_id=key, session=arm, step=1, attempt=1, outcome="action"))
        data = sha256(b"patch").hexdigest()
        write(d/"prediction.json", dict(model_patch="patch", model_name_or_path=arm, instance_id="iid"))
        write(d/"result.json", dict(session=arm, status="Submitted", cost=cost, model_calls=1,
                                    total_tokens=120, patch_sha256=data, patch_bytes=5))
        log = tmp_path/"evaluation/logs/run_evaluation/job"/arm/"iid"
        log.mkdir(parents=True)
        for filename in ("test_output.txt", "eval.sh", "patch.diff"):
            (log/filename).write_bytes(b"patch")
        write(log/"report.json", {"iid":dict(patch_successfully_applied=True, resolved=passed)})
        (tmp_path/"scores"/arm).mkdir(parents=True)
        write(tmp_path/"scores"/arm/"iid.json", dict(arm=arm, issue="iid", grade_id="job", script=data,
            output=data, status="Submitted", patch_sha256=data, resolved=passed, outcome="passed" if passed else "failed"))
    return d


def test_compare_equal_tasks_and_reject_gaps(tmp_path):
    d = archive(tmp_path)
    r = summarize(tmp_path)["summary"]["low"]
    assert r["wins"] == 1 and r["losses"] == 0 and r["savings_pct"] == 50
    assert r["cached_tokens"] is None
    (d/"environment.json").write_text("{}")
    with pytest.raises(ValueError, match="environment"):
        summarize(tmp_path)
    (d/"environment.json").unlink()
    with pytest.raises(FileNotFoundError):
        summarize(tmp_path)


class HighGate:
    def apply(self, state, decision):
        return dict(effort="high")


def replace(path, obj):
    import json
    path.write_text(json.dumps(obj)+"\n", encoding="utf8")


@pytest.mark.parametrize("mode,gate,effort", [
    ("auto_progress", False, "medium"), ("external_task", False, "low"),
    ("external_step", False, "low"), ("external_stage", True, "high"),
    ("external_step", True, "high"), ("fixed_high", False, "high"),
])
def test_valid_selection_and_forced_override(tmp_path, mode, gate, effort):
    cfg = dict(group="low", mode=mode)
    if mode.startswith("external"):
        cfg["router"] = {"factory":__package__+".mock:Cycle"}
    if gate:
        cfg["constraint"] = {"factory":__name__+":HighGate"}
    d = archive(tmp_path, cfg, raw=False)
    assert summarize(tmp_path)["summary"]["low"]["upstream"] == {effort:1}
    # Cross-edit all copies of the final effort. The mode still determines whether that is legal.
    wrong = "medium" if effort != "medium" else "low"
    row = read(d/"requests.jsonl")
    row.update(forced=wrong, gateway_effort=wrong, upstream_effort=wrong)
    row["receipt"].update(profile=wrong, wire_effort=wrong, committed_effort=wrong)
    replace(d/"requests.jsonl", row)
    replace(d/"decisions.jsonl", dict(read(d/"decisions.jsonl"), forced=wrong))
    with pytest.raises(ValueError, match="low/iid/rlow"):
        summarize(tmp_path)


@pytest.mark.parametrize("change", ["two_prices", "two_efforts", "forced", "attempt_price", "tokens",
    "attempt_session", "receipt_session", "cache_key", "model", "input", "progress", "progress_from",
    "usage", "response", "missing_raw", "duplicate_raw", "raw_price", "raw_session", "raw_tokens"])
def test_negative_controls(tmp_path, change):
    d = archive(tmp_path)
    r, a, dec = (read(d/(k+".jsonl")) for k in ("requests","attempts","decisions"))
    receipt = r["receipt"]
    raw = tmp_path/"fleet/receipts.jsonl"
    baseline, trial = records(raw)
    if change == "two_prices":
        r["cost"] /= 2
        replace(d/"result.json", dict(read(d/"result.json"), cost=r["cost"]))
    elif change == "two_efforts":
        r.update(gateway_effort="high", upstream_effort="high")
    elif change == "forced":
        dec["forced"] = "high"
    elif change == "attempt_price":
        a["estimate"] *= 2
    elif change == "tokens":
        r["usage"]["prompt_tokens"] += 1
        replace(d/"result.json", dict(read(d/"result.json"), total_tokens=121))
    elif change == "attempt_session":
        a["session"] = "base"
    elif change == "receipt_session":
        receipt["session_id"] = "base"
    elif change == "cache_key":
        receipt["prompt_cache_key"] = "base"
    elif change == "model":
        receipt["wire_model"] = "bad"
    elif change == "input":
        replace(d/"inputs/rlow.json", {})
    elif change == "progress":
        replace(d/"progress.jsonl", dict(calibration_id="rlow", step=3))
    elif change == "progress_from":
        receipt["progress_from"] = "bad"
    elif change == "usage":
        a["usage"]["completion_tokens_details"]["reasoning_tokens"] += 1
    elif change == "response":
        r["response"]["usage"]["total_tokens"] += 1
    elif change == "missing_raw":
        replace(raw, baseline)
    elif change == "duplicate_raw":
        append(raw, trial)
    else:
        if change == "raw_price":
            trial["estimated_cost_usd"] /= 2
        elif change == "raw_session":
            trial["session_id"] = "base"
        else:
            trial["cached_tokens"] = 50
        replace(raw, baseline)
        append(raw, trial)
    for name, obj in (("requests", r), ("attempts", a), ("decisions", dec)):
        replace(d/(name+".jsonl"), obj)
    with pytest.raises(ValueError, match="low/iid/rlow"):
        summarize(tmp_path)


def test_tariff_and_retry_chain(tmp_path):
    from .report import audit_episode, fleet_logs
    config = {"group":"auto", "mode":"auto_progress"}
    plan = dict(model="gpt-6-luna", run_id="demo", profiles={k: dict(
        cost_in_per_1m=.1, cache_discount=.1, cache_write_per_1m=.125,
        cache_write_12h_per_1m=.25, cost_out_per_1m=.5) for k in ("low", "medium")})
    d = tmp_path/"iid"
    d.mkdir()
    (tmp_path/"fleet").mkdir()
    session = Session(Group(config), d, "demo", "s", "iid", "task",
                      dict(cost_limit=.10, step_limit=30, wall_time_limit_seconds=1800))
    progress = None
    for i, (status, effort) in enumerate([("incomplete","medium"), ("completed","low")], 1):
        key = "req"+str(i)
        a = dict(session="s", calibration_id=key, step=1, attempt=i, outcome="action" if i==2 else "format_error",
                 estimate=.00001765, usage=dict(prompt_tokens=100, completion_tokens=20, total_tokens=120,
                 prompt_tokens_details=dict(cached_tokens=40, cache_write_tokens=50,
                 cache_write_tokens_details=dict(ttl_30m_tokens=50, ttl_12h_tokens=0))))
        session.begin(a, [], progress)
        rec = dict(session_id="s", calibration_id=key, step_index=1, attempt_index=i, status=status,
                   prompt_cache_key="s", wire_model="gpt-6-luna", profile=effort, wire_effort=effort,
                   progress_status="initial" if i==1 else "accepted", progress_from="req1" if i==2 else None,
                   estimated_cost_usd=a["estimate"], prompt_tokens=100, completion_tokens=20, cached_tokens=40,
                   cache_write_tokens=50, cache_write_12h_tokens=0, uncached_tokens=10, decision_path="progress_rule",
                   recommended_profile="high", committed_effort=None if i==1 else effort)
        session.complete(a, rec, {})
        progress = dict(session="s", calibration_id=key, step=1, attempt=i, outcome=a["outcome"])
        append(d/"attempts.jsonl", a)
        append(d/"progress.jsonl", progress)
        append(tmp_path/"fleet/routing.jsonl", dict(rec, total_ms=42, ts="now"))
        append(tmp_path/"fleet/receipts.jsonl", rec)
    result = dict(session="s", model_calls=2, cost=.0000353, total_tokens=240)
    assert audit_episode(d, config, plan, result, fleet_logs(tmp_path), set())[1:] == (35300,240)
    plan["profiles"]["low"]["cost_out_per_1m"] *= 2
    with pytest.raises(ValueError, match="auto/iid/req2.*tariff"):
        audit_episode(d, config, plan, result, fleet_logs(tmp_path), set())
