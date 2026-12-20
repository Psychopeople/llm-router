"""Build the self-contained C/E comparison using only the audited CSVs."""
from collections import Counter
import csv
from html import escape

from .metrics import HERE, NEW, NAMES, load, paired, interventions, read, cost_interval


def money(value):
    return f"${value/1e9:.6f}"


def write(name, rows):
    with (HERE/name).open("w", encoding="utf8", newline="") as f:
        out = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        out.writeheader()
        out.writerows(rows)


def table(headers, rows):
    return ("<div class='scroll'><table><thead><tr>" +
            "".join("<th>"+h+"</th>" for h in headers.split()) +
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def tr(kind, *cells):
    return f'<tr class="{kind}">' + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


def main():
    tasks, groups, steps = load()
    totals = {a:sum(rows.values(), Counter()) for a, rows in groups.items()}
    totals_list, score_rows, token_rows = [], [], []
    for name, s in totals.items():
        cost, solved = s["nano"], s["solved"]
        count = s["prompt"]+s["output"]
        pos = "fresh" if name in NEW else ""
        rate = 2*solved
        totals_list.append(dict(arm=name, source="live" if pos else "historical", solved=solved,
                                n=50, percent=rate, calls=s["calls"], total_tokens=count,
                                **{k:s[k] for k in "prompt hit write long output reasoning nano".split()},
                                usd=f"{cost/1e9:.9f}", mean_usd=f"{cost/5e10:.9f}",
                                per_solved_usd=f"{cost/solved/1e9:.9f}" if solved else ""))
        score_rows.append(tr(pos, NAMES[name], "本轮" if pos else "历史",
                             f'<b>{solved}/50</b> · {rate}%<span class="rate"><i style="width:{rate}%"></i></span>',
                             f'{s["calls"]:,}', f"{count:,}", money(cost),money(cost/50),
                             money(cost/solved) if solved else "—"))
        if pos:
            token_rows.append(tr("", name, *(f"{s[k]:,}" for k in "prompt hit write output reasoning".split()),
                                 f'{s["low"]} / {s["medium"]} / {s["high"]}', f'{s["up"]} / {s["down"]}', s["retry"]))
    write("summary.csv", totals_list)
    comparisons, pair_rows = [], []
    for left, right in [("E","C")]+[(a,b) for a in ("C","E") for b in ("session","alias","low","medium","high")]:
        p = paired(groups[left],groups[right])
        comparisons.append(dict(left=left, right=right, wins=len(p["wins"]), losses=len(p["losses"]),
                                 pp=p["pp"], mcnemar=f'{p["p"]:.6f}', cheaper=p["cheaper"],
                                 delta_nano=p["delta_nano"], cost_percent=f'{p["percent"]:.5f}',
                                 win_indices="|".join(map(str,p["wins"])), loss_indices="|".join(map(str,p["losses"]))))
        pair_rows.append(tr("fresh" if right=="C" else "", left+" 对 "+(right if right in NEW else NAMES[right]),
                            f'{len(p["wins"])} / {len(p["losses"])}', f'{p["pp"]:+d}',
                            f'{p["percent"]:+.2f}%', f'{p["cheaper"]}/50', f'{p["p"]:.4f}'))
    write("paired.csv", comparisons)
    labels, affected, marginal, trace = interventions(steps)
    impacted = Counter(int(x["index"]) for x in marginal)
    edits = Counter(int(x["index"]) for x in affected)
    code = {"search_miss":"搜索无匹配", "search_error":"搜索命令错误",
            "lookup_error":"查询路径、选项或权限异常", "shell_syntax":"不完整的 shell 命令"}
    label_text = "、".join(f"{code[k]} {n} 次" for k,n in labels.most_common()) or "无"
    effort = {"low":"L","medium":"M","high":"H"}
    lookup = {(a,i):[] for a in NEW for i in range(50)}
    for row in steps:
        lookup[row["arm"],int(row["index"])].append(effort[row["effort"]])
    case_rows = []
    for i, task in enumerate(tasks):
        c,e = (groups[arm][i] for arm in NEW)
        info = escape(task.removeprefix("instance_").rsplit("-",1)[0].replace("__","/"))
        def cell(s):
            return '<b class="ok">通过</b>' if s["solved"] else '<b class="fail">未过</b>'
        def path(a):
            return '<code class="path">'+"".join(lookup[a,i])+"</code>"
        kind = "same" if c["solved"] == e["solved"] else "diff"
        kind += " touched" if edits[i] else " untouched"
        case_rows.append(tr(kind, f'<span title="{escape(task)}">{i:02d}　{info}</span>',
                            cell(c),money(c["nano"]),cell(e),money(e["nano"]),
                            f'{(e["nano"]-c["nano"])/1e9:+.6f}',f'{edits[i]} / {impacted[i]}',
                            path("C")+"<br>"+path("E")))
    p = comparisons[0]
    diff = sorted(int(x["index"]) for x in read(HERE/"pairs.csv")
                  if x["arm"]=="C" and groups["C"][int(x["index"])]["solved"] != groups["E"][int(x["index"])]["solved"])
    lower, upper = cost_interval(groups["E"],groups["C"])
    headline = f'通过率{"相同" if not p["pp"] else "相差 "+str(abs(p["pp"]))+" 个百分点"}，'
    headline += f'E 的总费用比 C {"低" if p["delta_nano"]<0 else "高"} {abs(float(p["cost_percent"])):.2f}%'
    replace = dict(
        TITLE=headline,
        GRADES=f'C 通过 {totals["C"]["solved"]} 题，费用 {money(totals["C"]["nano"])}。'
               f'E 通过 {totals["E"]["solved"]} 题，费用 {money(totals["E"]["nano"])}。'
               f'仅 C 通过 {p["losses"]} 题，仅 E 通过 {p["wins"]} 题。',
        INTERVAL=f'以题为单位对 50 对费用做 20,000 次配对重采样，E 相对 C 的总费用变化 95% 百分位区间为 {lower:+.2f}% 至 {upper:+.2f}%。区间反映题目构成变化，不包含同一道题多次运行的波动。',
        MAIN=table("策略 来源 通过率 请求 总Token 总费用 每题 每通过一题", score_rows),
        USAGE=table("组 输入 缓存读 缓存写 输出 其中推理 低/中/高 升/降 格式重试", token_rows),
        PAIRS=table("左侧对右侧 独过/独失 通过率差（百分点） 费用变化 左侧更便宜 双侧p", pair_rows),
        EDITS=f'E 在 {len(edits)} 道题的 {len(affected)} 个批次中重新分类了 {sum(labels.values())} 个工具结果，其中{label_text}。'
              f'保留此前状态、只换回当前批次的原识别结果，{len(marginal)} 次请求会选到不同档位，涉及 {len(impacted)} 道题。'
              f'从开局起按旧逻辑重算，同一轨迹共有 {len(trace)} 个请求档位不同。',
        DIFFERENT=str(len(diff)), FILTERED=str(len(edits)),
        TASKS=table("下标与仓库 C判分 C费用 E判分 E费用 费用差(E−C) 修正批次/改档 请求档位(C在上)", case_rows))
    page=(HERE/"page.html.in").read_text(encoding="utf8")
    for key,value in replace.items():
        assert "@"+key+"@" in page
        page=page.replace("@"+key+"@",value)
    (HERE/"comparison.html").write_text(page, encoding="utf8")


if __name__ == "__main__":
    main()
