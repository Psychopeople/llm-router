"""Generate the experiment tables and a self-contained, searchable HTML copy."""
from collections import Counter
from html import escape
from statistics import median, quantiles
import json

from policy06.metrics import load as history
from .decision import uniform
from .forecast import summarize
from .metrics import contrast, exposure, load
from .plan import ARMS, CASES, HERE, INDICES

LABELS = dict(bidir="双向路由", argmin="直接取最小值", sample="每步重抽", stable="每题固定分位")
HIST = dict(none="固定 None", low="固定 Low", medium="固定 Medium", high="固定 High", E="原 E 策略")


def price(nano):
    return f"{nano/1e9:.6f}"


def ratio(top, bottom):
    return f"{100*top/bottom:.1f}%" if bottom else "—"


def tasks(items):
    return "、".join("#"+str(i) for i in items) or "无"


def title(i):
    return f"#{i} " + CASES[i]["id"].split("__", 1)[1].rsplit("-", 2)[0].split("-")[0]


def report(groups, requests, findings):
    totals = {a:sum(g.values(), Counter()) for a, g in groups.items()}
    all_runs = sum(totals.values(), Counter())
    blocks = []

    def section(t):
        blocks.append(("h", t))

    def p(t):
        blocks.append(("p", t))

    def table(names, rows):
        blocks.append(("table", (names.split(), rows)))

    section("为什么做这轮实验")
    p("固定成功率先验后，直接取最低分会在特定步次集中换档。把分数换成概率能让分布更平滑，但同一题反复抽样又可能频繁来回切换。"
      "本轮同时观察通过率、整题费用和换档，检验整题复用一个随机分位是否值得。")
    p(f"2026-12-20 · SWE-bench Pro V2 非 Hard · GPT-6 Luna · 同一批 {len(INDICES)} 题 · "
      f"{len(requests)} 次独立生成和官方首判 · {all_runs['calls']} 次模型请求 · 合计 {price(all_runs['nano'])} 美元。全程未接入 Jev。")
    section("主要结果")
    for line in findings["lead"]:
        p(line)
    rows = []
    for a, t in totals.items():
        rows.append([LABELS[a], f"{t['solved']}/{len(INDICES)}", ratio(t["solved"],len(INDICES)),
                     price(t["nano"]), price(t["nano"]/len(INDICES)),
                     price(t["nano"]/t["solved"]) if t["solved"] else "—", t["calls"],
                     f"{100*(t['nano']/totals['bidir']['nano']-1):+.1f}%" if a!="bidir" else "基准"])
    table("方法 通过 通过率 总费用（美元） 平均每题 每通过一题 请求数 较双向费用变化", rows)
    p("费用按原实验单价和回执复算。通过表示官方要求的测试全部通过。每通过一题的费用为组内总费用除以通过数，包含失败题开销。"
      "每组每题只生成一次，一题就能影响 10 个百分点，无法用这组结果证明通过率等价。")
    section("四组做法")
    table("方法 选档方法 想验证的问题", [
        [LABELS["bidir"], "沿用实验 007，根据工具证据和原 Session Policy 效用选择相邻档", "原策略实跑的费用和通过率"],
        [LABELS["argmin"], "三档比较目标值，选最低分，允许跨级", "直接优化目标是否有收益"],
        [LABELS["sample"], "对典型输出量插值，再按 Softmin 概率逐步抽样", "平滑概率能否带来稳定执行"],
        [LABELS["stable"], "与每步重抽用同一分布，全题只抽一个分位", "减少重抽能否控制频繁换档"]])
    p("三种直接方案最小化 J = 预计费用 + V × (1 − 成功率先验)。Low、Medium、High 固定先验为 63%、68%、73%，"
      "V 为 0.0017 美元。两种采样的温度为 0.0000455 美元。双向对照保留原 V 0.005 美元和门槛 0.0001 美元。"
      "直接取最小值使用原始阶段表，两种采样额外对典型输出量做插值。仅两种采样之间单独改变抽样频率。")
    p("首步固定 Low。上下文长度影响总费用估计，但它对三档的贡献相同。固定先验下，直接取最小值在第 2～4 步选 High，"
      "第 5～8 步选 Medium，第 9 步起选 Low。三个直接方案都没有按工具反馈调整成功率。")
    section("实际换档")
    rows = []
    for a,t in totals.items():
        rows.append([LABELS[a],f"{t['low']} / {t['medium']} / {t['high']}",t["decisions"],
                     f"{t['up']} / {t['down']}",t["switches"],ratio(t["switches"],t["decisions"]),
                     t["reversals"],t["jumps"],t["retry"]])
    table("方法 低/中/高请求 可决策步 升/降 换档 换档率 立即反向 跨两档 格式重试",rows)
    p("换档率的分母排除首步和格式重试。跨两档计一次换档。相邻两个可决策步连续换档且方向相反，计一次立即反向。"
      "一个包含多个工具结果的批次只触发一次决策。档位请求数和费用包含重试。")
    lengths = [v["calls"]-v["retry"] for v in groups["stable"].values()]
    q = exposure(lengths)
    draws = [uniform(CASES[i]["id"], 2) for i in INDICES]
    observed = sum(1 for i in INDICES for r in requests["stable",i] if r["effort"]=="high" and r["attempt"]=="1")
    p(f"这批题的固定分位落在 {min(draws):.4f}～{max(draws):.4f}。保留这组的实际轨迹长度，排除重试并对均匀随机分位求平均，"
      f"估计 High 应使用 {q['high']:.1f} 次，当前种子实际用了 {observed} 次。相同长度下，每步重抽和每题固定分位预计分别换档 "
      f"{q['sample']:.1f} 和 {q['stable']:.1f} 次。这项计算只检验抽样规则，无法预测换种子后的真实费用或通过率。")
    section("配对比较")
    rows = []
    for a,b in [("argmin","bidir"),("sample","bidir"),("stable","bidir"),("stable","sample")]:
        d = contrast(groups[a],groups[b])
        rows.append([f"{LABELS[a]} 对 {LABELS[b]}",tasks(d["wins"]),tasks(d["losses"]),len(d["cheaper"]),
                     f"{d['pct']:+.1f}%",f"{d['lo']:+.1f}% ～ {d['hi']:+.1f}%"])
    table("前者对后者 仅前者过 仅后者过 前者更便宜的题数 总费用变化 95%重采样区间",rows)
    p("变化按两组总费用之比计算，负值表示前者更便宜。以题为单位做 20,000 次配对 Bootstrap，"
      "按 2.5% 和 97.5% 分位数给出探索性区间。它没有计入模型重复生成和种子变化带来的额外不确定性。")
    common = [i for i in INDICES if all(groups[a][i]["solved"] for a in ARMS)]
    if common:
        values = "、".join(LABELS[a]+" "+price(sum(groups[a][i]["nano"] for i in common)) for a in ARMS)
        p(f"四组均通过的 {len(common)} 题（{tasks(common)}），各组总费用为 {values} 美元。"
          "这个子集按判分结果选出，仅用于查看共同完成的任务，不替代全量比较。")
    section("Token 与缓存")
    rows = []
    for a,t in totals.items():
        latency = [int(r["latency_us"])/1000 for i in INDICES for r in requests[a,i]]
        rows.append([LABELS[a],*[f"{t[k]:,}" for k in ("prompt","hit","write","output","reasoning")],
                     ratio(t["hit"],t["prompt"]),f"{median(latency):.3f} / {quantiles(latency,n=20,method='inclusive')[-1]:.3f}"])
    table("方法 输入 缓存读 缓存写 输出 推理 缓存读占输入 决策毫秒P50/P95", rows)
    p("缓存读写包含在输入中，推理包含在输出中。每组每题使用独立且稳定的缓存键，保留 configuration_update。"
      "缓存读比例受路径和长度影响，不能据此单独推断换档损失。决策耗时从提取可见工具证据到产生选档记录，不含模型和判分。")
    p("每百万 Token 费用按普通输入 0.10、缓存读 0.01、短写 0.125、12 小时写 0.25、输出 0.50 美元计算。"
      "费用表展示六位小数，原始 CSV 保留九位。不含服务器和网络开销。")
    p("以下单独检查费用预测。表中为平均绝对误差，单位为微美元，越低越好。所有估计均按同一条轨迹实际选择的档位计算。")
    rows = [[LABELS.get(a, "合并"), n, f"{old:.2f}", f"{raw:.2f}", f"{smooth:.2f}"]
            for a,(n,old,raw,smooth) in summarize(requests).items()]
    table("实际轨迹 预测点 三倍历史均价 原分段公式 插值公式",rows)
    p("从第 2 步开始，在非重试决策点预测当前及后续最多两次请求的费用，提前提交则截断，窗口内重试计费。"
      "历史均价来自另 100 题画像。预测点可能重叠，只用于衡量误差，不能相加作为实际总费用。"
      "这个检查无法知道同一步换成其他档位后会花多少钱。")
    section("逐题判分与费用")
    table("题目 "+" ".join(LABELS.values()), [[title(i)]+[
        ("通过 " if groups[a][i]["solved"] else "未过 ")+price(groups[a][i]["nano"]) for a in ARMS] for i in INDICES])
    p("题号采用原 cases.json 的零基下标。各单元格给出官方首次判分及该题完整生成费用，单位为美元。")
    for line in findings["cases"]:
        p(line)
    section("逐题选档轨迹")
    table("题目 分位 "+" ".join(LABELS.values()), [[title(i),f"{uniform(CASES[i]['id'],2):.4f}"]+[
          "".join(r["effort"][0].upper() if r["attempt"]=="1" else r["effort"][0] for r in requests[a,i])
          for a in ARMS] for i in INDICES])
    p("每个字母表示一次模型请求。L、M、H 分别为 Low、Medium、High，小写字母标记格式重试。分位列是整题固定分位，也是逐步重抽首次选档使用的分位。")
    section("同题历史参考")
    _, hist, _ = history()
    rows = []
    for a,label in HIST.items():
        t = sum((hist[a][i] for i in INDICES),Counter())
        rows.append([label, f"{t['solved']}/{len(INDICES)}", price(t["nano"]), t["calls"],
                     f"{t['prompt']:,}", f"{t['output']:,}"])
    table("历史策略 通过 总费用（美元） 请求数 输入 输出",rows)
    p("历史结果来自之前的原始轨迹，本轮未重新调用这些策略，费用不计入本轮总额。"
      "原 50 题的部分历史数据参与过成本参数估计，本轮复跑不属于全新独立测试集。")
    section("结论与适用范围")
    for line in findings["end"]:
        p(line)
    p("采用 mini-SWE-agent 2.4.6 官方 DefaultAgent 和 P2，单次输出上限 16,384 Token，生成时限 2,940 秒，判分时限 3,000 秒。"
      "每道题的四组同机、同镜像、同模板、独立会话和独立首次判分。题单以种子 808 预先固定。")
    return blocks


def markdown(blocks):
    body = ["# 实验 008 · 三档路由的十题配对实测",
            "[交互报告](results.html) · [复现说明](README.md) · [逐题数据](pairs.csv) · "
            "[逐请求数据](steps.csv) · [开局核对](openings.csv)"]
    for kind, content in blocks:
        if kind == "table":
            columns, rows = content
            def line(xs):
                return "| " + " | ".join(map(str, xs)) + " |"
            body.append("\n".join([line(columns), line(["---"]*len(columns)), *map(line,rows)]))
        else:
            body.append(("## " if kind == "h" else "") + content)
    return "\n\n".join(body) + "\n"


def html(blocks, groups, requests):
    body = []
    section = ""
    number = 0
    for kind, content in blocks:
        if kind == "h":
            section = content
            number += 1
            body.append(f'<h2 id="s{number}">{escape(content)}</h2>')
        elif kind == "p":
            body.append(f"<p>{escape(content)}</p>")
        else:
            columns, rows = content
            table = ["<div class='scroll'><table><thead><tr>"]
            table.extend(f"<th scope='col'>{escape(s)}</th>" for s in columns)
            table.append("</tr></thead><tbody>")
            for row in rows:
                if len(row) != len(columns):
                    raise ValueError(section)
                table.append("<tr>")
                for i, x in enumerate(row):
                    text = escape(str(x))
                    if section == "逐题选档轨迹" and i > 1:
                        text = marks(text)
                    cls = "bad" if text.startswith("未过") else "good" if text.startswith("通过") else ""
                    table.append(f"<td class='{cls}'>{text}</td>")
                table.append("</tr>")
            table.append("</tbody></table></div>")
            body.append("".join(table))
    data = []
    for i in INDICES:
        arms = []
        for a in ARMS:
            t = groups[a][i]
            arms.append(dict(name=LABELS[a], price=price(t["nano"]), solved=t["solved"],
                             path="".join(r["effort"][0].upper() if r["attempt"]=="1" else
                                          r["effort"][0] for r in requests[a,i]), switches=t["switches"]))
        data.append(dict(title=title(i), arms=arms))
    template = (HERE/"template.html").read_text(encoding="utf8")
    return template.replace("<!--REPORT-->", "\n".join(body)).replace("/*DATA*/",json.dumps(data, ensure_ascii=False))


def marks(levels):
    return '<span class="path">' + "".join(f'<b class="{l.upper()}">{l}</b>' for l in levels) + "</span>"


if __name__ == "__main__":
    groups, requests = load()
    findings = json.loads((HERE/"findings.json").read_text(encoding="utf8"))
    blocks = report(groups, requests, findings)
    (HERE/"EXPERIMENT.md").write_text(markdown(blocks), encoding="utf8", newline="\n")
    (HERE/"results.html").write_text(html(blocks, groups, requests), encoding="utf8", newline="\n")
