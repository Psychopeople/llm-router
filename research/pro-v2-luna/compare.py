"""Compare four fixed Luna efforts on the frozen sample. No network or model calls."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import re

import audit_tests
import report
from report import ROOT, RUN, check, ratio, rows, usd

NEW = ("none", "low", "medium")
ARMS = (*NEW, "high")


def usage(q, arm, context):
    # report.usage is specific to High. Here the arm must match both the session
    # namespace and the gateway recommendation. Never coerce a missing effort to none.
    check(q["upstream_model"] == "gpt-6-luna" and q["profile"] == q["target_effort"] == arm
          and not any(q[k] for k in ("switch_triggered", "handoff_triggered", "masking_triggered")),
          f"{context} 非预期模型、档位或上下文配置")
    if q.get("estimated_cost_usd") is None and q["status_code"] != 200:
        return Counter(calls=1, unknown=1)
    fields = ["prompt", "cached", "cache_write", "cache_write_12h", "uncached", "completion"]
    values = [q[k + "_tokens"] for k in fields]
    reasoning = q.get("reasoning_tokens")
    check(all(type(x) is int and x >= 0 for x in values), f"{context} Token 不完整")
    prompt, hit, write, long, ordinary, output = values
    check(prompt == ordinary + hit + write and long <= write
          and (reasoning is None or type(reasoning) is int and 0 <= reasoning <= output),
          f"{context} Token 分项不符")
    nano = 100 * ordinary + 10 * hit + 125 * (write - long) + 250 * long + 500 * output
    check(round(q["estimated_cost_usd"] * 10**9) == nano, f"{context} 费用与 Token 不符")
    return Counter(calls=1, prompt=prompt, hit=hit, write=write, long=long, output=output,
                   reasoning=reasoning or 0, missing=int(reasoning is None), nano=nano)


def audit(root, final=False):
    local = root / "local"
    folder = local / "compare"
    index, required = audit_tests.required_counts(root)
    cases, high, high_extra, latest = report.audit(root, final)
    audit_tests.audit(root, final)
    pins = json.loads((root / "pins.json").read_bytes())
    sessions = {sha256((RUN + "-" + a + t).encode()).hexdigest()[:32]: (a, i)
                for a in NEW for t, i in index.items()}
    check(len(sessions) == 150, "对照组会话冲突")
    seen = {q["calibration_id"] for q in rows(local / "0.jsonl")}
    done = {a: {} for a in ARMS}
    extra = {a: Counter() for a in ARMS}
    for counts in high_extra.values():
        extra["high"].update(counts)
    for i, (r, counts) in high.items():
        done["high"][i] = counts
    receipts = {}
    gateway = folder / "gateway.jsonl"
    for q in rows(gateway) if gateway.exists() else ():
        key = q["calibration_id"]
        check(q["session_id"] in sessions, f"对照组请求 {key} 会话未知")
        arm, i = sessions[q["session_id"]]
        ctx = f"{arm} 题 {i} 请求 {key}"
        check(isinstance(key, str) and key and key not in seen, f"{ctx} ID 无效或重复")
        seen.add(key)
        counts = usage(q, arm, ctx)
        receipts[key] = (arm, i, counts, q["status_code"], q["http_status_code"])
        latest = max(latest, q["ts"])
    for node in range(5):
        path = folder / f"{node}.jsonl"
        tests = folder / f"{node}-tests.json"
        logs = json.loads(tests.read_bytes(), object_pairs_hook=audit_tests.unique) if tests.exists() else {}
        check(isinstance(logs, dict) and set(logs) <= set(NEW)
              and all(isinstance(v, dict) for v in logs.values()), f"节点 {node} 测试摘要格式错误")
        for r in rows(path) if path.exists() else ():
            arm, i, task = r["arm"], r["index"], r["id"]
            ctx = f"节点 {node} {arm} 题 {i}"
            check(arm in NEW and type(i) is int and index.get(task) == i and i not in done[arm]
                  and sessions.get(r["session"]) == (arm, i), f"{ctx} 题号、档位、会话不符或重复判分")
            digest = pins[cases[i]["image"].split(":")[1]]
            check(r["image"].endswith("@" + digest), f"{ctx} 镜像摘要不符")
            check(task in logs.get(arm, {}), f"{ctx} 缺少官方测试摘要")
            log = logs[arm].pop(task)
            n, p = log["required"], log["passed"]
            check(type(n) is int and n == required[task] and type(p) is int and 0 <= p <= n,
                  f"{ctx} 必测项目数或通过数错误")
            check(type(r["resolved"]) is int and r["resolved"] == int(n == p)
                  and log["result"] == ("PASSED" if n == p else "FAILED"), f"{ctx} 判分不符")
            check(isinstance(r["ids"], list) and r["ids"], f"{ctx} 缺少请求")
            total = Counter(graded=1, solved=r["resolved"])
            for key in r["ids"]:
                check(key in receipts, f"{ctx} 请求 {key} 缺失或重复")
                a, j, counts, status, http = receipts.pop(key)
                check((a, j) == (arm, i) and status == http == 200 and not counts["unknown"],
                      f"{ctx} 请求 {key} 会话或响应异常")
                total.update(counts)
            check(total["nano"] == r["estimated_nano"], f"{ctx} 执行器与网关费用不符")
            done[arm][i] = total
        check(not any(logs.values()), f"节点 {node} 有多余测试摘要，请同步导出首判和记录")
    for arm, _, counts, _, _ in receipts.values():
        extra[arm].update(counts)
    if final:
        for arm in ARMS:
            check(len(done[arm]) == len(cases), f"{arm} 仅判分 {len(done[arm])} 题")
    return cases, done, extra, latest


def aggregate(group, ids):
    counts = Counter()
    for i in ids:
        counts.update(group[i])
    return counts


def score(c):
    n = c["graded"]
    return f"{c['solved']}/{n}（{ratio(c['solved'], n)}）" if n else "—"


def savings(c, base):
    return ratio(base["nano"] - c["nano"], base["nano"])


def table(lines, headings, records):
    lines.extend(["", "| " + " | ".join(headings) + " |", "|---|" + "---:|" * (len(headings) - 1)])
    for record in records:
        check(len(record) == len(headings), "表格列数不符")
        lines.append("| " + " | ".join(map(str, record)) + " |")


def render(root, final=False):
    cases, done, extra, latest = audit(root, final)
    repos = [re.split(r"-[a-f0-9]{40}", c["id"])[0].removeprefix("instance_").replace("__", "/")
             for c in cases]
    common = set.intersection(*(set(done[a]) for a in ARMS))
    totals = {a: aggregate(done[a], done[a]) for a in ARMS}
    paired = {a: aggregate(done[a], common) for a in ARMS}
    lines = ["# 实验 002 · GPT-6 Luna 四档推理强度对照", "", "## 1. 为什么做", "",
             "检验在相同的编程任务上降低推理强度能否减少请求费用，以及具体哪些题会从通过变为未通过或相反。",
             "", "## 2. 实验设计与结果", "",
             "沿用实验 001 冻结的 [50 题](cases.json) 和 [镜像摘要](pins.json)，排除 SWE-bench Pro V2 Hard。"
             "复用原 High，由同一模型分别固定为 none、low、medium，按题独立会话。"
             "none 指显式指定该档。档位依据网关记录，无法仅凭请求参数确认服务端内部的推理行为。",
             "", "每题采用首次正式判分，要求官方 fail_to_pass 与 pass_to_pass 并集中的测试全部通过。"
             "缺失结果不计为失败，重复判分拒绝汇总。"
             f"截至网关记录 {latest or '—'}，四档共同完成 **{len(common)}/50** 题。", "",
             "四档共同题通过情况为" + "，".join(f" {a} {score(paired[a])}" for a in ARMS) + "。",
             "", "## 3. 实验结果表格", "", "### 四档都已判分的相同题目"]
    table(lines, ["档位", "通过率", "请求", "总 Token", "总费用", "均费/题", "总费用/通过数", "较 High 节省"],
          [(a, score(c), c["calls"], f"{c['prompt']+c['output']:,}", usd(c), usd(c, c["graded"]),
            usd(c, c["solved"]), savings(c, paired["high"]) if a != "high" else "—")
           for a, c in paired.items()])
    lines.extend(["", "### 各档分别与 High 配对", "",
                  "每行只比较该档和 High 均已判分的题。节省比例以该行对应的 High 费用为分母，负值表示花费增加。"])
    pairs = []
    for a in NEW:
        ids = set(done[a]) & set(done["high"])
        c, h = aggregate(done[a], ids), aggregate(done["high"], ids)
        wins = Counter((done[a][i]["solved"], done["high"][i]["solved"]) for i in ids)
        diff = f"{100*(c['solved']-h['solved'])/len(ids):+.2f}" if ids else "—"
        pairs.append((a, len(ids), wins[1, 1], wins[1, 0], wins[0, 1], wins[0, 0], diff,
                      usd(c), usd(h), savings(c, h)))
    table(lines, ["档位", "配对题数", "均通过", "仅本档", "仅 High", "均未通过", "通过率差（百分点）",
                  "本档费用", "High 费用", "节省"], pairs)
    lines.extend(["", "### 已判分全部轨迹的 Token 与费用", "",
                  "各档覆盖范围可能不同。输入含缓存读取与写入，输出含推理。每百万 Token 估算美元单价为"
                  "普通输入 0.10、缓存读 0.01、短写 0.125、长写 0.25、输出 0.50。"
                  "仅计模型调用。推理计数缺失时显示破折号。"])
    table(lines, ["档位", "通过率", "请求", "输入", "缓存读", "缓存写", "输出", "推理", "总费用"],
          [(a, score(c), c["calls"], *(f"{c[k]:,}" for k in ("prompt", "hit", "write", "output")),
            "—" if c["missing"] else f"{c['reasoning']:,}", usd(c)) for a, c in totals.items()])
    lines.extend(["", "进行中的任务和未进入首判轨迹的请求单列。未计价请求不计入已知费用。"])
    table(lines, ["档位", "未匹配请求", "其中未计价", "未匹配已知费用", "网关已知费用"],
          [(a, c["calls"], c["unknown"], usd(c), usd(c + totals[a])) for a, c in extra.items()])
    lines.extend(["", "### 按仓库比较四档共同题", "", "各档显示通过题数和总费用。"])
    groups = defaultdict(set)
    for i, repo in enumerate(repos):
        groups[repo].add(i)
    by_repo = []
    for repo, ids in sorted(groups.items()):
        subset = ids & common
        counts = [aggregate(done[a], subset) for a in ARMS]
        by_repo.append([repo, f"{len(subset)}/{len(ids)}",
                        *(f"{c['solved']} · {usd(c)}" if subset else "—" for c in counts)])
    table(lines, ["仓库", "共同完成/抽样", *ARMS], by_repo)
    lines.extend(["", "### 逐题配对", "", "题号从 0 开始，每格依次为判分、请求次数和费用，破折号表示待判分。"])
    def cell(c):
        return f"{'通过' if c['solved'] else '未通过'} · {c['calls']} · {usd(c)}" if c else "—"
    table(lines, ["题号", "仓库", *ARMS],
          [(i, repo, *(cell(done[a].get(i)) for a in ARMS)) for i, repo in enumerate(repos)])
    lines.extend(["", "### 异常与复查", "",
        "- 第 26 号题 Low 在执行 8 次只读操作后第 9 次请求返回 HTTP 400。没有代码改动，空补丁按官方脚本未通过。该题保留在端到端分母中，不能据此归因于推理能力。该次请求无计价回执。",
        "- 第 44 号题三个新档位均在获得第一条回复前连接中断，网关已收到上游响应。首轮请求单列为未匹配开销，恢复后独立执行至首判。",
        "- High 的第 47 号题采用原始写入命令恢复补丁，见 [实验 001](EXPERIMENT.md)。",
        "- 独立能力探测返回 effort=none、推理 0 Token，输入 17、输出 5。它不属于题单，费用约 $0.0000042，不并入实验。",
        "", "## 4. 结论", ""])
    if len(common) < len(cases):
        lines.append("四档尚未全部完成。任务执行顺序会影响先完成的题目构成，暂不据此推荐档位。")
    else:
        best = max(c["solved"] for c in paired.values())
        leaders = [a for a in ARMS if paired[a]["solved"] == best]
        cheap = min(leaders, key=lambda a: paired[a]["nano"])
        lines.append(f"通过题数最高的档位为 {'、'.join(leaders)}（{best}/50）。"
                     f"在达到这一通过数的档位中，{cheap} 的总费用最低，为 {usd(paired[cheap])}。")
        for a, _, _, gained, lost, _, _, _, _, save in pairs:
            lines.extend(["", f"- {a} 相比 High 多通过 {gained} 道 High 未通过的题，"
                          f"另有 {lost} 道 High 通过的题未通过，费用节省比例为 {save}。"])
        lines.extend(["", "### 哪些题改变了比较结果", ""])
        failed={a:{i for i in common if not done[a][i]['solved']} for a in ARMS}
        fmt=lambda ids:"、".join(map(str,sorted(ids))) or "无"
        table(lines, ["档位", "未通过题号", "本档通过但 High 未通过", "High 通过但本档未通过"],
              [(a,fmt(failed[a]),fmt(failed["high"]-failed[a]),fmt(failed[a]-failed["high"])) for a in ARMS])
        lines.extend(["",f"四档都未通过的题号为 {fmt(set.intersection(*failed.values()))}。"
                      f"如果事后逐题挑选任一成功轨迹，最多通过 {len(common-set.intersection(*failed.values()))}/50。"
                      "这个数字只表示已有答案的覆盖范围，实际路由器无法预知结果。", "",
                      "去掉遇到 API 拒绝的第 26 号题，同一批 49 题的通过数为"
                      +"，".join(f" {a} {len(common-{26}-failed[a])}/49" for a in ARMS)+"。", "",
                      f"None 显式关闭推理，但发出了 {paired['none']['calls']} 次请求，"
                      f"Low 为 {paired['low']['calls']} 次。"
                      "成本还受上下文长度、重复请求和缓存命中影响。", "",
                      f"四组首判轨迹合计 {usd(sum(totals.values(),Counter()))}，"
                      f"加上额外请求后网关可核算金额为 {usd(sum(totals.values(),Counter())+sum(extra.values(),Counter()))}。"
                      "两者均不含机器费用和独立探测。", "",
                      "这批题建议以 Medium 作为下一轮成本基线。Medium 和 High 只在第 20、40 号题互有胜负，"
                      "不足以证明两者能力相同。若目标是进一步提高通过率，优先看新候选能否解决第 21、39 号题。"])
    lines.extend(["", "每档每题仅取一次判分，个别差异可能来自采样波动。"
                  "这些结果只适用于本次非 Hard 样本，无法直接推断完整榜单成绩或动态路由收益。", ""])
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--final", action="store_true")
    text = render(ROOT, parser.parse_args().final)
    (ROOT / "local/comparison.md").write_text(text, encoding="utf-8")
    print(next(line for line in text.splitlines() if line.startswith("四档共同题通过情况")))
