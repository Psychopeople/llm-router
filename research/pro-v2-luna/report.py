"""Offline report. Export workers first, then gateway. Use --final to require all cases."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
RUN = "pro-v2-luna50-r1"


def check(ok, message):
    if not ok:
        raise ValueError(message)


def rows(path):
    with path.open(encoding="utf-8") as f:
        for line in f:
            yield json.loads(line, parse_float=Decimal)


def usage(q, context):
    """Reconstruct nanodollars from disjoint token categories."""
    check(q["upstream_model"] == "gpt-6-luna" and q["profile"] == q["target_effort"] == "high"
          and not any(q[k] for k in ("switch_triggered", "handoff_triggered", "masking_triggered")),
          f"{context} 模型、档位或上下文配置不符")
    if q.get("estimated_cost_usd") is None and q["status_code"] != 200:
        return Counter(calls=1, unknown=1)
    values = [q[k + "_tokens"] for k in ("prompt", "cached", "cache_write", "cache_write_12h",
                                         "uncached", "completion", "reasoning")]
    check(all(type(v) is int and v >= 0 for v in values), f"{context} Token 缺失或非法")
    prompt, hit, write, long, ordinary, output, reasoning = values
    check(prompt == ordinary + hit + write and long <= write and reasoning <= output,
          f"{context} Token 分项不符")
    nano = 100 * ordinary + 10 * hit + 125 * (write - long) + 250 * long + 500 * output
    # Worker estimates are floating-point dollars rounded per request to nanodollars.
    check(round(q["estimated_cost_usd"] * 10**9) == nano, f"{context} 费用与 Token 不符")
    return Counter(calls=1, prompt=prompt, hit=hit, write=write, long=long,
                   output=output, reasoning=reasoning, nano=nano)


def audit(root, final):
    local = root / "local"
    cases = json.loads((root / "cases.json").read_bytes())
    pins = json.loads((root / "pins.json").read_bytes())
    sessions = {sha256((RUN + c["id"]).encode()).hexdigest()[:32]: i for i, c in enumerate(cases)}
    check(len(sessions) == len(cases) == 50, "样本数量不符或会话重复")
    requests, finished, extra = {}, {}, defaultdict(Counter)
    latest = ""
    for q in rows(local / "0.jsonl"):
        key, session = q["calibration_id"], q["session_id"]
        check(session in sessions, f"未知会话 {session} 请求 {key}")
        i = sessions[session]
        check(isinstance(key, str) and key and key not in requests, f"题 {i} 请求 ID 异常或重复 {key}")
        requests[key] = (i, usage(q, f"题 {i} 请求 {key}"), q["status_code"], q["http_status_code"])
        latest = max(latest, q["ts"])
    for node in range(1, 5):
        path = local / f"{node}.jsonl"
        if not path.exists():
            continue
        for r in rows(path):
            i = r["index"]
            context = f"节点 {node} 题 {i}"
            check(i not in finished and sessions.get(r["session"]) == i and cases[i]["id"] == r["id"],
                  f"{context} 题目或会话不符、重复判分")
            digest = pins[cases[i]["image"].split(":")[1]]
            check(r["image"].endswith("@" + digest), f"{context} 镜像摘要不符")
            check(r["resolved"] in (0, 1) and r["ids"], f"{context} 缺少判分或请求")
            total = Counter(graded=1, solved=r["resolved"])
            for key in r["ids"]:
                check(key in requests, f"{context} 请求 {key} 重复或缺失，请在工作节点之后重新导出网关")
                owner, counts, status, http = requests.pop(key)
                check(owner == i and status == http == 200 and not counts["unknown"],
                      f"{context} 请求 {key} 会话或响应异常")
                total.update(counts)
            check(r["estimated_nano"] == total["nano"], f"{context} 执行器与网关费用不一致")
            finished[i] = (r, total)
    for i, counts, _, _ in requests.values():
        extra[i].update(counts)
    check(not final or len(finished) == len(cases), f"仅判分 {len(finished)} 题")
    return cases, finished, extra, latest


def ratio(a, b):
    return f"{a / b:.2%}" if b else "—"


def usd(c, n=1):
    return f"${c['nano'] / n / 1e9:.6f}" if n else "—"


def metrics(c):
    values = [c[k] for k in ("calls", "prompt", "hit", "write", "output", "reasoning")]
    return " | ".join([*(f"{v:,}" for v in values), usd(c)]) + " |"


def render(root, final=False):
    cases, finished, extra, latest = audit(root, final)
    repos = [re.split(r"-[a-f0-9]{40}", c["id"])[0].removeprefix("instance_").replace("__", "/")
             for c in cases]
    totals, other = Counter(), Counter()
    groups = defaultdict(Counter)
    for i, name in enumerate(repos):
        groups[name]["sample"] += 1
        if i in finished:
            c = finished[i][1]
            totals.update(c)
            groups[name].update(c)
    for c in extra.values():
        other.update(c)
    all_calls = totals + other
    n, passed = totals["graded"], totals["solved"]
    title = "最终结果" if n == len(cases) else "阶段结果"
    template = (root / "EXPERIMENT.md").read_text(encoding="utf-8")
    prefix = template.split("## 3.")[0].split("<!-- report -->")[0].rstrip()
    columns = "请求 | 输入 | 缓存读 | 缓存写 | 输出 | 推理 | 估算费用 |"
    lines = [prefix, "", "<!-- report -->",
             f"**{title}**　已判分 {n}/50 题，通过 {passed} 题，未通过 {n-passed} 题，"
             f"已判分通过率 **{ratio(passed, n)}**。未判分的 {50-n} 题不计入分母。",
             "", f"网关最后一条记录时间为 `{latest or '—'}`。费用为模型调用估算，不含机器、存储及网络费用。",
             "", "## 3. 实验表格", "", "### 请求与费用", "",
             "| 范围 | " + columns, "|---|" + "---:|" * 7,
             "| 已判分轨迹 | " + metrics(totals), "| 未匹配请求 | " + metrics(other),
             "| 网关合计 | " + metrics(all_calls), "",
             f"已判分轨迹共 {totals['prompt'] + totals['output']:,} Token，"
             f"缓存读取占输入 {ratio(totals['hit'], totals['prompt'])}，"
             f"其中长缓存写入 {totals['long']:,} Token。平均每题 {usd(totals, n)}，"
             f"已判分总费用除以通过数为 {usd(totals, passed)}。",
             "", "未匹配请求包括进行中的任务或未进入判分轨迹的尝试。"
             f"其中 {other['unknown']} 次没有计价回执，表中 Token 和费用仅合计可核算部分。"]
    if extra:
        lines.extend(["", "| 未匹配题号 | 未计价请求 | " + columns, "|" + "---:|" * 9])
        for i, c in sorted(extra.items()):
            lines.append(f"| {i} | {c['unknown']} | " + metrics(c))
    lines.extend(["", "### 按仓库汇总", "", "| 仓库 | 判分/抽样 | 通过 | 通过率 | " + columns,
                  "|---|" + "---:|" * 10])
    for name, c in sorted(groups.items()):
        lines.append(f"| {name} | {c['graded']}/{c['sample']} | {c['solved']} | "
                     f"{ratio(c['solved'], c['graded'])} | " + metrics(c))
    lines.extend(["", "### 逐题明细", "", "题号对应 [cases.json](cases.json) 的零起始序号。"
                  "耗时为 Agent 运行秒数，不含镜像下载和重判。", "",
                  "| 题号 | 仓库 | 判分 | 结束状态 | 秒 | " + columns, "|---|---|---|---|" + "---:|" * 8])
    for i, name in enumerate(repos):
        if i in finished:
            r, c = finished[i]
            lines.append(f"| {i} | {name} | {'通过' if r['resolved'] else '未通过'} | "
                         f"{r['status']} | {r['seconds']:.1f} | " + metrics(c))
        else:
            lines.append(f"| {i} | {name} | 待判分 |" + " — |" * 9)
    from audit_tests import audit as audit_tests
    lines.extend(["", audit_tests(root,final).rstrip(), "", "## 4. 结论", ""])
    if n == 50:
        lines.append(f"固定 Luna High 在这批非 Hard 任务上通过 {passed}/50（{ratio(passed, n)}），"
                     f"每题平均模型费用 {usd(totals, n)}。后续可按题号比较多模型路由的新增通过数和费用变化。")
    else:
        lines.append("各仓库镜像下载和执行速度不同，先完成的题可能偏向特定仓库。当前通过率不能代表完整 50 题。")
    lines.extend(["", "本实验仅测单一模型和单一推理档位，不能据此判断切档或协作能否改善成绩。"
                  "抽样排除了 Hard，结果不适用于完整 V2、Hard 子集或其他执行框架。", ""])
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--final", action="store_true")
    report = render(ROOT, parser.parse_args().final)
    (ROOT / "local/report.md").write_text(report, encoding="utf-8")
    print(report.split("<!-- report -->")[1].strip().splitlines()[0])
