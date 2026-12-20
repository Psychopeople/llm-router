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
    verdicts = {(x['arm'],int(x['index'])):x['verdict'] for x in read(HERE/'pairs.csv')}
    deadlines = {k for k,v in verdicts.items() if v == 'TIMEOUT'}
    for name, s in totals.items():
        cost, solved = s["nano"], s["solved"]
        count = s["prompt"]+s["output"]
        pos = "fresh" if name in NEW else ""
        rate = 2*solved
        totals_list.append(dict(arm=name, source="live" if pos else "historical", solved=solved,
                                verifier_timeout=sum(1 for a,_ in deadlines if a==name),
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
        def cell(s, arm):
            if (arm,i) in deadlines:
                return '<b class="fail">判分超时</b>'
            return '<b class="ok">通过</b>' if s["solved"] else '<b class="fail">未过</b>'
        def path(a):
            return '<code class="path">'+"".join(lookup[a,i])+"</code>"
        kind = "same" if c["solved"] == e["solved"] else "diff"
        kind += " touched" if edits[i] else " untouched"
        case_rows.append(tr(kind, f'<span title="{escape(task)}">{i:02d}　{info}</span>',
                            cell(c,'C'),money(c["nano"]),cell(e,'E'),money(e["nano"]),
                            f'{(e["nano"]-c["nano"])/1e9:+.6f}',f'{edits[i]} / {impacted[i]}',
                            path("C")+"<br>"+path("E")))
    p = comparisons[0]
    diff = sorted(int(x["index"]) for x in read(HERE/"pairs.csv")
                  if x["arm"]=="C" and groups["C"][int(x["index"])]["solved"] != groups["E"][int(x["index"])]["solved"])
    lower, upper = cost_interval(groups["E"],groups["C"])
    touched = sorted(edits)
    part = {a:sum((groups[a][i] for i in touched), Counter()) for a in NEW}
    changes = len([i for i in touched if groups["C"][i]["solved"] != groups["E"][i]["solved"]])
    c, e = totals["C"], totals["E"]
    cost_delta = c["nano"] - e["nano"]
    hit_delta = 10 * (c["hit"] - e["hit"])
    part_delta = part["E"]["nano"] - part["C"]["nano"]
    other_delta = -cost_delta - part_delta
    split = (f'这 {len(touched)} 题中，E 的费用比 C {"高" if part_delta>0 else "低"} {abs(part_delta)/part["C"]["nano"]:.2%}。'
             f'其余 {50-len(touched)} 题，E 比 C {"多" if other_delta>0 else "少"}花了 {money(abs(other_delta))}。'
             if part["C"]["nano"] else "")
    headline = f'确认通过率{"相同" if not p["pp"] else "相差 "+str(abs(p["pp"]))+" 个百分点"}，'
    headline += f'E 的总费用比 C {"低" if p["delta_nano"]<0 else "高"} {abs(float(p["cost_percent"])):.2f}%'
    replace = dict(
        TITLE=headline,
        DEADLINE=('下标 20 的 C 组官方测试在 3,000 秒时超时，未返回判分。E 组该题通过 6/7 项，官方判定未通过。'
                  '上表按 50 题内的确认通过数统计，保留超时题的全部费用。'
                  f'只计双方均有正式判分的 49 题，C 为 {c["solved"]}/49（{c["solved"]/49:.2%}），'
                  f'E 为 {e["solved"]}/49（{e["solved"]/49:.2%}）。' if deadlines else ''),
        HIT=(f'两组总费用相差 {money(abs(cost_delta))}。按固定单价拆分，缓存读取费用差为 {money(abs(hit_delta))}，'
             f'相当于净差额的 {abs(hit_delta / cost_delta):.1%}。输出 Token 相差 {abs(c["output"]-e["output"]):,}。'
             f'缓存读占输入的比例为 C {c["hit"]/c["prompt"]:.2%}、E {e["hit"]/e["prompt"]:.2%}。'
             if cost_delta else '总费用相同。'),
        PART=(f'按 E 实际触发过滤的 {len(touched)} 道题回看，C 通过 {part["C"]["solved"]} 题，花费 {money(part["C"]["nano"])}。'
              f'E 通过 {part["E"]["solved"]} 题，花费 {money(part["E"]["nano"])}。'
              f'这批题有 {changes} 道的通过情况不同。{split}分组依据是运行中发生的事件，只用于定位差异。'),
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
