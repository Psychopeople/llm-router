"""Reconcile one calibration run, including rejected generations and unpriced requests."""

from collections import Counter
import csv
from dataclasses import replace
from decimal import Decimal
import hashlib
import json
from math import ceil, isclose
from pathlib import Path

from app.progress import ProgressDelta
from app.policy.engine import RoutingEngine
from app.schemas import CanonicalRequest, ModelProfile, RoutingContext
from app.state import SessionState
from app.telemetry import AuditRecord
from scripts.effort_plan import ABLATIONS, AUTO, EFFORTS, PROGRESS, arm_for, replay_config, session_for
from scripts.replay_progress import replay
from scripts.run_swebench_suite import write_json


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def lines(path):
    return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines() if row.strip()]


def indexed(rows):
    result = {}
    for row in rows:
        key = row.get("calibration_id")
        if not key or key in result:
            raise ValueError(f"Missing or duplicated calibration ID {key}")
        result[key] = row
    return result


def percentile(rows, key):
    values = sorted(r[key] for r in rows if r.get(key) is not None)
    return round(values[ceil(0.95*len(values))-1], 4) if values else None


def amount_matches(a, b):
    return (a is b) if None in (a, b) else isclose(a, b, rel_tol=1e-10, abs_tol=1e-12)


def populated(value):
    # LiteLLM drops null optional fields when nesting Usage inside a saved completion.
    if isinstance(value, dict):
        return {key: populated(v) for key, v in value.items() if v is not None}
    return value


def components(row, profile):
    """Independently check the floating-point gateway estimate using exact decimal prices."""
    names = ("ordinary_usd", "cache_read_usd", "write_30m_usd", "write_12h_usd", "output_usd")
    if row["estimated_cost_usd"] is None:
        return dict.fromkeys(names)
    plain, cached, writes = row["uncached_tokens"], row["cached_tokens"], row["cache_write_tokens"]
    long = row["cache_write_12h_tokens"] or 0
    if plain + cached + writes != row["prompt_tokens"] or not 0 <= long <= writes:
        raise ValueError("Input partition does not balance")
    rates = [Decimal(str(v)) for v in (profile.cost_in_per_1m, profile.cache_discount,
             profile.cache_write_per_1m, profile.cache_write_12h_per_1m, profile.cost_out_per_1m)]
    charges = (plain * rates[0], cached * rates[0] * rates[1], (writes - long) * rates[2],
               long * rates[3], row["completion_tokens"] * rates[4])
    if not amount_matches(float(sum(charges) / 1_000_000), row["estimated_cost_usd"]):
        raise ValueError("Component charges differ from the gateway")
    return {key: format(amount / 1_000_000, "f") for key, amount in zip(names, charges)}


def checked_profile(plan, group, a, row):
    """Keep protocol calibration strict. Only automatic effort arms may switch."""
    arm = arm_for(plan, group)
    strategy = arm["strategy"]
    effort = plan.get("mode") == "effort"
    name = row["profile"]
    if effort:
        if (row.get("attempt_index") != a["attempt"] or row["experiment_tag"] != arm["model"]
                or (name is not None and name not in EFFORTS)):
            raise ValueError("Mismatched strategy or attempt")
        # Rejected requests before routing have no profile or bill.
        if name is None and row["estimated_cost_usd"] is not None:
            raise ValueError("Charge without a routed profile")
        profile = ModelProfile.model_validate(plan["profiles"][name or "medium"])
    else:
        profile = ModelProfile.model_validate(plan["profile"])
        if profile.id != "medium" or profile.extra_body.get("reasoning_effort") != "medium":
            raise ValueError("Protocol calibration requires fixed medium")
    if row["status_code"] == 200:
        valid = (name == profile.id and row["upstream_model"] == plan["model"]
                 and row["target_effort"] == profile.extra_body["reasoning_effort"]
                 and not row["masking_triggered"] and not row["handoff_triggered"])
        if effort:
            valid &= (row.get("ablations") == list(ABLATIONS) and row["session_id"] == a["session"]
                      and row.get("recommended_profile") in EFFORTS and name == row["target_effort"]
                      and row["switch_triggered"] == (row.get("prev_profile") not in (None, name)))
        if strategy in (AUTO, PROGRESS):
            path = "fast_rule" if strategy == AUTO else "progress_rule"
            valid &= row["decision_path"] == path
            if row.get("switch_blocked_by"):
                valid &= name == row.get("prev_profile") and name != row["recommended_profile"]
            else:
                valid &= name == row["recommended_profile"]
        else:
            valid &= (name == strategy and row["decision_path"] == "explicit" and not row["switch_triggered"]
                      and row.get("recommended_profile", name) == name and not row.get("switch_blocked_by"))
        if not valid:
            raise ValueError(f"Control condition changed at {a['calibration_id']}")
    return profile


def verify_policy(engine, state, delta, row, *, shadow):
    """Recompute a recommendation from the preceding action and replay the frozen switch gate."""
    observed = row.get("progress_policy")
    error = (observed or {}).get("active_error")
    size = (observed or {}).get("estimated_prompt_tokens")
    if type(error) is not bool or type(size) is not int or size < 0:
        raise ValueError("Missing progress policy gate inputs")
    state = replace(state, progress=delta)
    ctx = RoutingContext(CanonicalRequest(messages=[{"role": "user", "content": ""}]), engine.config.profiles,
                         state=state, signals=dict(failure=error, tool_loop=False, consecutive_errors=0,
                                                   estimated_prompt_tokens=size))
    result = engine.progress_decision(ctx, frozenset(ABLATIONS), shadow=shadow)
    details = result.switch_penalty_details
    active_matches = shadow or (row["recommended_profile"] == details["recommended_profile"]
                      and row["profile"] == result.chosen_profile and row.get("prev_profile") == state.prev_profile_id
                      and row["recommendation_reason"] == details["recommendation_reason"]
                      and row["switch_blocked_by"] == details["blocked_by"]
                      and row["cooldown_remaining"] == details["cooldown_remaining"])
    if observed != result.signals["progress_policy"] or not active_matches:
        raise ValueError("Unexpected progress policy output")
    return state.advance(step_index=row["step_index"], profile_id=result.chosen_profile,
                         consecutive_errors=0, tool_signature=None, estimated_prompt_tokens=size,
                         cooldown_remaining=details["next_cooldown_remaining"],
                         progress_memory=result.progress_memory, shadow_memory=result.shadow_memory)


def reconcile(root, plan, group, iid, pending):
    directory = root / group / iid
    result = read(directory / "result.json")
    effort = plan.get("mode") == "effort"
    arm = arm_for(plan, group)
    if effort and result["session"] != session_for(plan, group, iid):
        raise ValueError(f"Incorrect session for {group}/{iid}")
    traj = read(directory / f"{iid}.traj.json")
    prediction = read(root / group / "preds.json")[iid]
    patch = prediction["model_patch"]
    if (prediction["instance_id"] != iid or prediction["model_name_or_path"] != group
            or patch != traj["info"]["submission"] or hashlib.sha256(patch.encode()).hexdigest() != result["patch_sha256"]
            or traj["info"]["exit_status"] != result["status"]
            or read(directory / "environment.json") != read(root / "baseline" / iid / "visible.json")["environment"]):
        raise ValueError(f"Patch, environment or status mismatch for {group}/{iid}")
    attempts = lines(directory / "attempts.jsonl")
    actions = indexed(lines(directory / "actions.jsonl")) if (directory / "actions.jsonl").exists() else {}
    progress = replay(directory, plan, attempts=attempts, actions=actions, trajectory=traj) if effort else []
    options = plan.get("progress_policy", {})
    shadow = arm["strategy"] != PROGRESS
    engine = RoutingEngine(replay_config(plan), None) if options.get("shadow" if shadow else "active") else None
    policy_state = SessionState()
    extras = indexed([m["extra"] for m in traj["messages"] if m.get("extra", {}).get("calibration_id")])
    if len(attempts) != result["model_calls"] or result["model_calls"] != traj["info"]["model_stats"]["api_calls"]:
        raise ValueError("Missing model attempts")
    rows = []
    step = attempt = 1
    keys = ("prompt_tokens", "uncached_tokens", "cached_tokens", "cache_write_tokens",
            "cache_write_12h_tokens", "completion_tokens", "reasoning_tokens")
    for index, a in enumerate(attempts):
        key = a["calibration_id"]
        r = pending.pop(key, None)
        if not r or r["step_index"] != step or a["step"] != step or a["attempt"] != attempt:
            raise ValueError(f"Missing or shifted step {key}")
        if (a["session"] != result["session"] or (r["session_id"] and r["session_id"] != a["session"])
                or a["outcome"] not in {"action", "format_error", "error"}):
            raise ValueError(f"Control condition changed at {key}")
        profile = checked_profile(plan, group, a, r)
        e = extras.pop(key, None)
        action = actions.pop(key, None)
        if a["outcome"] != "error":
            if r["status_code"] != 200 or not e or a["model"] != plan["model"]:
                raise ValueError(f"Unmatched model response {key}")
            audit = AuditRecord()
            audit.capture_usage(e["response"]["usage"], profile)
            if (populated(a["usage"]) != populated(e["response"]["usage"])
                    or any(getattr(audit, field) != r[field] for field in keys)
                    or not all(amount_matches(t, r["estimated_cost_usd"]) for t in (
                        e["cost"], a["estimate"], audit.estimated_cost_usd))):
                raise ValueError(f"Gateway and mini usage or charge differ at {key}")
        if a["outcome"] == "action":
            if (not action or len(e["actions"]) != 1
                    or action["command_sha256"] != hashlib.sha256(e["actions"][0]["command"].encode()).hexdigest()
                    or (action.get("submitted") and action["patch_sha256"] != result["patch_sha256"])):
                raise ValueError(f"Unmatched action {key}")
            step += 1
            attempt = 1
        else:
            if action or (a["outcome"] == "format_error" and e.get("interrupt_type") != "FormatError"):
                raise ValueError(f"Unexpected execution at {key}")
            attempt += 1
        rows.append(dict(run=plan["run_id"], protocol=arm["protocol"], instance_id=iid, step=a["step"],
                         attempt=a["attempt"], calibration_id=key, outcome=a["outcome"],
                         actions_found=a.get("actions_found"), command_exit=(action or {}).get("exit_code"),
                         submitted=(action or {}).get("submitted"), finish=a.get("finish"),
                         **components(r, profile),
                         **{k: r[k] for k in (*keys, "status_code", "profile", "target_effort", "estimated_cost_usd",
                                              "decision_ms", "session_wait_ms", "pre_send_ms", "total_ms")}))
        if effort:
            observed = progress[index]
            if r["status_code"] == 200:
                expected_delta = ProgressDelta.for_request(progress[index - 1], key) if index else None
                if expected_delta and not options:
                    expected_delta = expected_delta.model_copy(update={"evidence": None})
                if (r.get("progress_status") != ("accepted" if index else "initial")
                        or r.get("progress_from") != (expected_delta.calibration_id if index else None)
                        or r.get("progress_digest") != (expected_delta.digest() if index else None)):
                    raise ValueError(f"Unmatched gateway progress at {key}")
                if engine:
                    policy_state = verify_policy(engine, policy_state, expected_delta, r, shadow=shadow)
                elif r.get("progress_policy"):
                    raise ValueError("Unexpected progress policy in a control group")
            attributes = r.get("progress_policy") or {}
            rows[-1].update({"effort_" + k: attributes.get(k) for k in
                             ("mode", "rule", "recommended", "profile", "blocked_by", "cooldown", "used",
                              "pending", "stall_observed")})
            rows[-1].update(group=group, strategy=arm["strategy"], repeat=arm["repeat"], session=a["session"],
                            action_ms=(action or {}).get("action_ms"), request_s=a["elapsed_s"],
                            **{k: observed[k] for k in ("kind", "phase", "version", "revision", "changed",
                               "progress", "steps_without_progress", "tested_version", "covered",
                               "tests", "targets", "capture_ms")},
                            **{k: r.get(k) for k in ("prev_profile", "recommended_profile", "recommendation_reason",
                               "decision_path", "reason", "switch_triggered", "switch_blocked_by",
                               "cooldown_remaining", "context_ms", "request_build_ms", "progress_ms",
                               "progress_from", "progress_status")})
    expected = sum(r["estimated_cost_usd"] or 0 for r in rows if r["outcome"] != "error")
    if (extras or actions or not amount_matches(expected, result["cost"])
            or not amount_matches(expected, traj["info"]["model_stats"]["instance_cost"])):
        raise ValueError(f"Orphaned events or charge mismatch for {group}/{iid}")
    submissions = [row for row in rows if row["submitted"]]
    if len(submissions) != int(result["status"] == "Submitted") or (submissions and not rows[-1]["submitted"]):
        raise ValueError(f"Unexpected submission sequence for {group}/{iid}")
    return rows


def test_counts(sessions):
    counts = Counter()
    failures = set()
    for s in sessions:
        counts.update(selected=s["selected"], deselected=s["deselected"], executed=s["executed"],
                      collection_errors=len(s["collection_errors"]))
        for node, phases in s["outcomes"].items():
            if "failed" in phases.values():
                counts["failed"] += 1
                failures.add(node)
            elif "skipped" in phases.values():
                counts["skipped"] += 1
            elif phases.get("call") == "passed":
                counts["passed"] += 1
    return dict(counts, failures=sorted(failures), sessions=len(sessions))


def visible(directory, patch=None):
    if not (directory / "visible.json").exists():
        return None
    check = read(directory / "visible.json")
    if patch and patch != check.get("patch_sha256"):
        raise ValueError("Visible test belongs to a different patch")
    sessions = check.get("sessions", [])
    measured = (len(sessions) == 1 and sessions[0]["executed"] > 0
                and sessions[0]["python"] == check["environment"]["python"]
                and sessions[0]["cwd"] == check["environment"]["cwd"]
                and sessions[0]["exit_code"] == check.get("exit_code") in (0, 1)
                and not sessions[0]["collection_errors"]
                and any(k.startswith(check["target"] + "::") for k in sessions[0]["outcomes"]))
    return dict(test_counts(sessions), exit_code=check.get("exit_code"), measured=measured,
                applied=check.get("applied"))


def compare_public_runs(before, after, meta):
    """Optional extra checks use an identical public pytest selection in two clean containers."""
    if not (before / "broad.json").exists() or not (after / "broad.json").exists():
        return None
    baseline, proposed = (read(path / "broad.json") for path in (before, after))
    if (baseline["command"] != proposed["command"] or baseline["environment"] != proposed["environment"]
            or baseline["patch_sha256"] != hashlib.sha256(b"").hexdigest()
            or proposed["patch_sha256"] != meta["patch_sha256"]):
        raise ValueError("Public retests do not use the same selection, environment or submitted patch")
    old, new = (entry["sessions"][0] for entry in (baseline, proposed))
    if not old["executed"] or not new["executed"] or old["collection_errors"] or new["collection_errors"]:
        raise ValueError("Public tests did not run to completion")
    previous, current = old["outcomes"], new["outcomes"]
    return {"before": test_counts([old]), "after": test_counts([new]),
            "changed": sorted(k for k in previous.keys() | current.keys() if previous.get(k) != current.get(k))}


def official(root, plan, group, iid, meta):
    arm = root / group
    summary = read(arm / "evaluation.json")
    if set(summary["submitted_ids"]) != set(plan["instance_ids"]):
        raise ValueError(f"Official test set differs for {group}")
    if iid in summary.get("empty_patch_ids", []):
        if meta["patch_bytes"]:
            raise ValueError("Unexpected empty submission in official evaluation")
        return {"status": "空补丁"}
    if iid in summary.get("error_ids", []) or iid in summary.get("infra_failure_ids", []):
        return {"status": "评测异常"}
    directory = arm / "logs" / "run_evaluation" / plan["run_id"] / group / iid
    if not (directory / "report.json").is_file():
        raise ValueError(f"Missing evaluation details for {group}/{iid}")
    report = read(directory / "report.json")[iid]
    if hashlib.sha256((directory / "patch.diff").read_bytes()).hexdigest() != meta["patch_sha256"]:
        raise ValueError("Official evaluation used a different patch")
    if report["resolved"] != (iid in summary["resolved_ids"]):
        raise ValueError("Conflicting official scores")
    return {"status": "通过" if report["resolved"] else "未通过", "tests": report.get("tests_status", {})}


def summarize(rows):
    errors = [r for r in rows if r["outcome"] == "format_error"]
    known = [r["estimated_cost_usd"] for r in rows if r["estimated_cost_usd"] is not None]
    tokens = {k: sum(r[k] or 0 for r in rows) for k in ("prompt_tokens", "uncached_tokens", "cached_tokens",
             "cache_write_tokens", "cache_write_12h_tokens", "completion_tokens", "reasoning_tokens")}
    return dict(requests=len(rows), priced=len(known), known_cost=sum(known) if known else None,
                cost=sum(known) if len(known) == len(rows) and known else None,
                actions=sum(r["outcome"] == "action" for r in rows),
                http_ok=sum(r["status_code"] == 200 for r in rows),
                retries=sum(r["attempt"] > 1 for r in rows), formats=len(errors),
                format_output=sum(r["completion_tokens"] or 0 for r in errors),
                format_cost=sum(r["estimated_cost_usd"] or 0 for r in errors),
                policy_p95=percentile(rows,"decision_ms"), pre_send_p95=percentile(rows,"pre_send_ms"),
                **tokens)

LABELS = {"text": "文本命令", "native": "原生工具"}


def money(value):
    return "未知" if value is None else f"${value:.9f}"


def visible_label(item):
    if not item or not item.get("sessions") or not item.get("measured", True):
        return "未验证"
    return "/".join(str(item.get(k, 0)) for k in ("passed", "failed", "skipped"))


def render(plan, tasks, groups):
    p = plan["profile"]
    limits = plan["limits"]
    output = ["# 两种动作协议的 SWE-bench Verified 对照", "", f"运行编号 `{plan['run_id']}`",
              "", f"固定 `{plan['model']}` 的 `{p['id']}` 档。每轮一个动作，"
              f"连续 {limits['max_consecutive_format_errors']} 次格式错误后停止。"
              f"每题最多 {limits['step_limit']} 次请求，每次输出上限 {plan['output_limit']:,} token，"
              f"累计估价达到 ${limits['cost_limit']:.2f} 后不再发起新请求。"
              "关闭自动路由、观察遮蔽和交接。按相反顺序交叉运行，每个组合只跑一次。",
              "", "## 逐题结果", "",
              "| 题号 | 协议 | HTTP 成功 / 请求 | 格式错误 | 实际动作 | 补丁字节 | 结束原因 | 官方判分 | 估价 |",
              "|---|---|---:|---:|---:|---:|---|---|---:|"]
    for t in tasks:
        output.append(f"| {t['task']} | {t['label']} | {t['http_ok']}/{t['requests']} | {t['formats']} | "
                      f"{t['actions']} | {t['patch_bytes']} | {t['status']} | {t['official']['status']} | {money(t['cost'])} |")
    output.extend(["", "## 计费与性能", "",
                   "| 协议 | 有价 / 请求 | 普通输入 | 缓存读 | 缓存写 | 输出（含推理） | 其中推理 | 估价 | 决策 P95 | 发送前 P95 |",
                   "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
    for arm, g in groups.items():
        output.append(f"| {LABELS[arm]} | {g['priced']}/{g['requests']} | {g['uncached_tokens']:,} | "
                      f"{g['cached_tokens']:,} | {g['cache_write_tokens']:,} | {g['completion_tokens']:,} | "
                      f"{g['reasoning_tokens']:,} | {money(g['cost'])} | {g['policy_p95']} ms | {g['pre_send_p95']} ms |")
    output.extend(["", f"按每百万 token 美元估算，普通输入 {p['cost_in_per_1m']:.2f}，"
                   f"缓存读 {p['cost_in_per_1m']*p['cache_discount']:.2f}，"
                   f"30 分钟写 {p['cache_write_per_1m']}，12 小时写 {p['cache_write_12h_per_1m']}，"
                   f"输出 {p['cost_out_per_1m']:.2f}。参考价来自固定版本的本地 LiteLLM 价表。"
                   "读写都在总输入内，推理已计入输出。费用含格式失败和纠正，不含机器成本，未与账单核对。"
                   "用量不完整的组不计算总费用。发送前耗时包含会话等待，不含网络和上游生成。", "",
                   "## 可见测试与官方评测", "",
                   "| 题号 | 协议 | Agent 发起 pytest 次数 | 原始镜像 过/失/跳 | 提交版 过/失/跳 | 修复用例 通过/总计 | 保持用例 通过/总计 |",
                   "|---|---|---:|---:|---:|---:|---:|"])
    for t in tasks:
        def score(k):
            bucket = t["official"].get("tests", {}).get(k)
            if not bucket:
                return "—"
            return f"{len(bucket['success'])}/{len(bucket['success'])+len(bucket['failure'])}"
        output.append(f"| {t['task']} | {t['label']} | {t['agent_tests']['sessions']} | "
                      f"{visible_label(t['baseline'])} | {visible_label(t['visible'])} | "
                      f"{score('FAIL_TO_PASS')} | {score('PASS_TO_PASS')} |")
    output.extend(["", "原始镜像与提交版在两个独立的干净工作区执行同一份仓库可见测试。"
                   "未提交补丁的题仍计入分母。官方判分另用 SWE-bench 测试，模型看不到这里的额外检查结果。", "",
                   "## 异常与验证记录", ""])
    for t in tasks:
        title = f"{t['task']} {t['label']}"
        if t["rejected_counts"]:
            output.append(f"- {title} 每次被拒绝的动作数为 " + "、".join(map(str, t["rejected_counts"])) +
                          "。格式不合格的响应不执行。")
        if t["exit_codes"]:
            output.append(f"- {title} 非零退出码（动作号 / 退出码）为 " +
                          "、".join(f"{a}/{v}" for a, v in t["exit_codes"]) + "。")
        if t["visible"] and t["visible"]["measured"]:
            before, after = set(t["baseline"]["failures"]), set(t["visible"]["failures"])
            if before & after:
                output.append(f"- {title} 修改前后都失败的可见用例为 " + "、".join(sorted(before & after)) + "。")
            if after - before:
                output.append(f"- {title} 提交后新增的可见失败为 " + "、".join(sorted(after - before)) + "。")
        if t["broad"]:
            compare = t["broad"]
            output.append(f"- {title} 额外复测 {compare['before']['selected']} 项公开测试。"
                          f"原始版与提交版（过/失/跳）为 {visible_label(compare['before'])} 和 "
                          f"{visible_label(compare['after'])}，逐用例状态变化 {len(compare['changed'])} 项。")
    output.extend(["", "详见同目录的 `ledger.csv`（每次请求）、`summary.json`（按题和协议汇总）及"
                   "各题的 `agent_tests.json`（pytest 实际执行的用例、解释器和退出码）。"
                   "两道开发题仅用于定位问题，不能推断总体解题率、节省率或路由性能。", ""])
    return "\n".join(output)


def render_effort(plan, tasks, groups):
    output = ["# 单模型三档原生工具对照", "", f"运行编号 `{plan['run_id']}`，模型 `{plan['model']}`。",
              "每次尝试只计一次。估价包含格式错误和重试，缺少用量时该组总费用为未知。", "",
              "| 组别 | 请求 | 有价 | 重试 | 低 / 中 / 高 | 切换 | 估价 | 决策 P95 (ms) | 发送前 P95 (ms) |",
              "|---|---:|---:|---:|---|---:|---:|---:|---:|"]
    for name, g in groups.items():
        counts = " / ".join(str(g["profiles"].get(k, 0)) for k in EFFORTS)
        output.append(f"| {name} | {g['requests']} | {g['priced']} | {g['retries']} | {counts} | "
                      f"{g['switches']} | {money(g['cost'])} | {g['policy_p95']} | {g['pre_send_p95']} |")
    if any(g.get("effort_rules") for g in groups.values()):
        output += ["", "## 按进展选档", "", "各档按低、中、高排列。影子记录只模拟选档，不计入实际请求或费用。", "",
                   "| 组别 | 模式 | 推荐 | 经切换规则后 | 阻止切换 | 停滞观察 | 命中规则 |",
                   "|---|---|---|---|---|---:|---|"]
        def counts(data):
            return " / ".join(str(data.get(k, 0)) for k in EFFORTS)

        def details(data):
            return "、".join(f"`{k}` × {v}" for k, v in sorted(data.items())) or "无"

        for name, g in groups.items():
            if not g["effort_rules"]:
                continue
            mode = "实际选档" if arm_for(plan, name)["strategy"] == PROGRESS else "影子记录"
            output.append(f"| {name} | {mode} | {counts(g['effort_recommended'])} | {counts(g['effort_profiles'])} | "
                          f"{details(g['effort_blocks'])} | {g['effort_stalls']} | {details(g['effort_rules'])} |")
    output += ["", "| 题号 | 组别 | 结束状态 | 官方判分 | 估价 |", "|---|---|---|---|---:|"]
    for t in tasks:
        output.append(f"| {t['instance_id']} | {t['label']} | {t['status']} | {t['official']['status']} | "
                      f"{money(t['cost'])} |")
    return "\n".join(output) + "\n"


def build(root: Path, *, ledger_only=False):
    plan = read(root / "manifest.json")
    effort = plan.get("mode") == "effort"
    pending = indexed(lines(root / "routing.jsonl"))
    ledger, tasks = [], []
    for iid in plan["instance_ids"]:
        prompts = [read(root / name / iid / f"{iid}.traj.json")["messages"][1]["content"]
                   for name in plan["groups"]]
        if len(set(prompts)) != 1:
            raise ValueError(f"Different task prompts used for {iid}")
        if effort:
            systems = [read(root / g / iid / f"{iid}.traj.json")["messages"][0]["content"] for g in plan["groups"]]
            if len(set(systems)) != 1:
                raise ValueError(f"Different native system prompts used for {iid}")
        for group in plan["groups"]:
            arm = root / group / iid
            meta = read(arm / "result.json")
            rows = reconcile(root, plan, group, iid, pending)
            ledger.extend(rows)
            if ledger_only:
                continue
            tasks.append(dict(task=iid.split("-")[-1], label=group if effort else LABELS[group],
                              protocol=arm_for(plan, group)["protocol"],
                              **{k: meta[k] for k in ("status","patch_bytes","duration_s")},
                              **summarize(rows), baseline=visible(root/"baseline"/iid),
                              visible=visible(arm, meta["patch_sha256"]),
                              broad=compare_public_runs(root / "baseline" / iid, arm, meta),
                              agent_tests=test_counts(read(arm / "agent_tests.json")),
                              rejected_counts=[r["actions_found"] for r in rows if r["outcome"] == "format_error"],
                              exit_codes=[(r["step"],r["command_exit"]) for r in rows if r["command_exit"]],
                              official=official(root, plan, group, iid, meta)))
            if effort:
                tasks[-1].update(instance_id=iid, group=group, **arm_for(plan, group))
    if pending:
        raise ValueError(f"{len(pending)} orphaned gateway records")
    groups = {}
    for name in plan["groups"]:
        selected = [r for r in ledger if r["group" if effort else "protocol"] == name]
        groups[name] = summarize(selected)
        if effort:
            groups[name].update(profiles=dict(Counter(r["profile"] for r in selected if r["profile"])),
                                effort_rules=dict(Counter(r["effort_rule"] for r in selected if r["effort_rule"])),
                                effort_recommended=dict(Counter(r["effort_recommended"] for r in selected
                                                                if r["effort_recommended"])),
                                effort_blocks=dict(Counter(r["effort_blocked_by"] for r in selected
                                                           if r["effort_blocked_by"])),
                                effort_profiles=dict(Counter(r["effort_profile"] for r in selected if r["effort_profile"])),
                                effort_stalls=sum(bool(r["effort_stall_observed"]) for r in selected),
                                events=dict(Counter(r["kind"] for r in selected)),
                                switches=sum(r["switch_triggered"] for r in selected),
                                **{k + "_p95": percentile(selected, k) for k in
                                   ("session_wait_ms", "context_ms", "request_build_ms", "action_ms",
                                    "capture_ms", "progress_ms")})
    if not ledger:
        raise ValueError("Empty request ledger")
    with (root / "ledger.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(ledger[0]))
        writer.writeheader()
        writer.writerows(ledger)
    if ledger_only:
        write_json(root / "ledger_summary.json", {"run_id": plan["run_id"], "groups": groups})
        return f"Reconciled {len(ledger)} attempts in {len(groups)} groups"
    write_json(root / "summary.json", {"run_id": plan["run_id"], "tasks": tasks, "groups": groups})
    report = (render_effort if effort else render)(plan, tasks, groups)
    (root / "report.md").write_text(report, encoding="utf-8")
    return report
