"""Produce paired tables from final snapshots only. All savings refer to the same 50 cases."""
from collections import Counter
import csv
import json
from datetime import datetime, timezone, timedelta
from math import ceil, comb
from statistics import median

import compare
from .audit import ARMS, CACHE, HERE, LEVELS, ROOT, audit, snapshot

NAMES=dict(ladder="Effort Ladder",session="Session Policy",none="固定 None",
           low="固定 Low",medium="固定 Medium",high="固定 High")
ARMS_ALL=tuple(NAMES)
USD=compare.usd
ratio=compare.ratio


def exact(w,l):
    n=w+l
    return min(1.,2*sum(comb(n,k) for k in range(min(w,l)+1))/2**n)


def saves(a,b):
    return f'{1-a["nano"]/b["nano"]:+.2%}' if b["nano"] else "—"


def paired(ga,gb,ids):
    wins=[i for i in ids if ga[i]["solved"]>gb[i]["solved"]]
    losses=[i for i in ids if ga[i]["solved"]<gb[i]["solved"]]
    return wins,losses


def table(out,head):
    out.extend(["","| "+head+" |","|"+"---|"*(head.count("|")+1)])


def row(out,*cells):
    out.append("| "+" | ".join(map(str,cells))+" |")


def cases_csv(cases,g,events):
    keys="solved calls prompt output reasoning hit write long nano low medium high up down retry".split()
    with (HERE/"pairs.csv").open("w",newline="",encoding="utf8") as f:
        w=csv.writer(f)
        w.writerow(["index","task","arm",*keys,"usd","switches_at_step_attempt"])
        for i,c in enumerate(cases):
            for a in ARMS_ALL:
                s=g[a][i]
                changes=[f'{x["step"]}.{x["attempt"]} {x["previous"]}->{x["effort"]} {x["reason"]}'
                         for x in events if x["arm"]==a and x["index"]==i and x["delta"]]
                w.writerow([i,c["id"],a,*[s.get(k,0 if a in ARMS else "") for k in keys],
                            f'{s["nano"]/1e9:.9f}',"; ".join(changes)])
    with (HERE/"steps.csv").open("w",newline="",encoding="utf8") as f:
        w=csv.writer(f)
        keys="arm index step attempt previous effort delta reason latency_us calls status finish gateway_previous wire_switch committed".split()
        units="prompt hit write long output reasoning nano".split()
        w.writerow([*keys,"issues","test_signals",*units,"usd","request_id","input_sha256"])
        for x in sorted(events,key=lambda t:tuple(t[k] for k in keys[:4])):
            w.writerow([*[x[k] for k in keys],",".join(x["issues"]),",".join(x["tests"]),
                        *[x["counts"][k] for k in units],f'{x["counts"]["nano"]/1e9:.9f}',
                        x["request_id"],x["input_sha256"]])


def produce():
    data=snapshot()
    groups,events=audit(data,final=True)
    cases,static,extras,_=compare.audit(ROOT,True)
    groups.update(static)
    ids=list(range(50))
    totals={a:compare.aggregate(g,ids) for a,g in groups.items()}
    cases_csv(cases,groups,events)
    ts=max(r["ts"] for r in data[0]["routing"])
    date=datetime.fromisoformat(ts).astimezone(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    out=["# 实验 004 · 用工具反馈动态调整 GPT-6 Luna 推理强度","",
         f'**Session Policy 通过 {totals["session"]["solved"]}/50，Effort Ladder 通过 {totals["ladder"]["solved"]}/50。** '
         f'两组有用量回执的费用合计 ${sum(totals[a]["nano"] for a in ARMS)/1e9:.6f}。'
         '另有两次首步超时未取得用量回执，费用未知。',"",
         "## 1. 为什么做","",
         "固定 Low 最省钱，但上一轮比固定 Medium 少通过 7 道。这里检验从 Low 开始、遇到困难才升档，能否靠近 Medium 的通过率并节省费用。重点比较两套策略何时升档、能否及时降档。","",
         "## 2. 实验设计","",
         "沿用[冻结的 50 题](../cases.json)和[原镜像摘要](../pins.json)，均为 SWE-bench Pro V2 非 Hard。"
         "两组分别实际请求主模型，独立会话、补丁和判分容器。四个固定档复用[实验 002](../COMPARISON.md)的同题首判。"
         "本轮没有重跑固定档，也没有用旧轨迹估算新策略通过率。最后一条网关回执时间为 "+date+"。","",
         "使用原 mini-SWE-agent 2.4.6、P2 模板及官方 tests/test.sh。两组在下一次请求前消费上一批已返回的工具结果，"
         "格式重试不重复消费。Ladder 按测试失败或重复错误升档，Session 根据官方效用函数和独立画像先验决定。"
         "识别到可信通过信号后允许降档。详见[复现说明](README.md)。",
         "两组复用 vLLM Semantic Router 的部分 Go 代码，针对单题任务适配触发条件与价格。实验结果只对应这里的适配版本。","",
         "## 3. 实验结果","",
         "### 正式判分与费用"]
    table(out,"策略 | 通过率 | 请求 | 总 Token | 总费用 | 均费/题 | 总费用/通过数 | 较 Medium 节省 | 较 High 节省")
    for a in ARMS_ALL:
        t=totals[a]
        row(out,NAMES[a],compare.score(t),t["calls"],f'{t["prompt"]+t["output"]:,}',USD(t),USD(t,50),
            USD(t,t["solved"]),saves(t,totals["medium"]),saves(t,totals["high"]))
    out+=["","### 用量与缓存"]
    table(out,"策略 | 输入 | 缓存读 | 缓存写 | 其中 12h | 缓存读占输入 | 输出 | 其中推理")
    for a in ARMS_ALL:
        t=totals[a]
        row(out,NAMES[a],*[f'{t[k]:,}' for k in ("prompt","hit","write","long")],ratio(t["hit"],t["prompt"]),
            f'{t["output"]:,}',f'{t["reasoning"]:,}')
    out+=["","缓存读写是输入的子集，推理是输出的子集。费用由回执按固定费率复算，每百万 Token 普通输入、缓存读、短写、长写、输出分别为 $0.10、$0.01、$0.125、$0.25、$0.50。"
          "美元数值为模型用量估算，未计主机、镜像下载与本地 Go 路由的硬件成本。","",
          "### 逐题配对","",
          "赢表示左侧通过、右侧失败，输反之。题号从 0 开始。p 为双侧精确 McNemar 检验，未做多重比较校正。"]
    table(out,"左侧 | 对照 | 赢 / 输 | 通过率差 | 费用变化 | p | 赢的题号 | 输的题号")
    for a,b in [("session","ladder")]+[(a,b) for a in ARMS for b in ("low","medium","high","none")]:
        w,l=paired(groups[a],groups[b],ids)
        row(out,NAMES[a],NAMES[b],f"{len(w)} / {len(l)}",f"{2*(len(w)-len(l)):+} 个百分点",
            f'{totals[a]["nano"]/totals[b]["nano"]-1:+.2%}',f"{exact(len(w),len(l)):.4f}",
            ", ".join(map(str,w)) or "—",", ".join(map(str,l)) or "—")
    out+=["","### 路由器实际做了什么"]
    table(out,"策略 | 换过档的题 | 到达 High 的题 | 升 / 降 | Low / Medium / High 请求 | 格式重试 | 决策中位数 / P95")
    for a in ARMS:
        t=totals[a]
        ms=sorted(x["latency_us"]/1000 for x in events if x["arm"]==a)
        row(out,NAMES[a],t["changed"],t["touched_high"],f'{t["up"]} / {t["down"]}',
            " / ".join(str(t[k]) for k in LEVELS),t["retry"],f"{median(ms):.3f} / {ms[ceil(len(ms)*.95)-1]:.3f} ms")
    out+=["","延迟计入工具解析、Go 调用和输入哈希，不含进程启动、网关及主模型网络等待。"
          "档位以发送到上游的参数为准，不能从请求字段直接证明供应商内部推理过程。"]
    for x in events:
        if x["committed"]:
            continue
        out+=["",f'{NAMES[x["arm"]]} 第 {x["index"]} 题第 {x["step"]} 步尝试 {x["attempt"]} '
              f'以 {x["finish"]} 结束，输出 {x["counts"]["output"]:,} Token，已计费 {USD(x["counts"])}。'
              "网关只在完整响应后提交档位历史。格式重试沿用路由器已选档位，再次发送同一个配置更新。"
              "两次调用分别计费，升档只计一次。"]
    table(out,"策略 | Low → Medium | Medium → High | 首次升档的步骤中位数 | 首次升档即最后请求的题 | 升档前一批有错误 | 其中有可信测试失败 | Medium 与 High 费用占比")
    for a in ARMS:
        seq=[x for x in events if x["arm"]==a]
        upgrades=[x for x in seq if x["delta"]>0]
        first={}
        for x in upgrades:
            first.setdefault(x["index"],x)
        last={x["index"]:x for x in seq}
        row(out,NAMES[a],sum(x["previous"]=="low" for x in upgrades),sum(x["previous"]=="medium" for x in upgrades),
            median(x["step"] for x in first.values()) if first else "—",
            sum(x is last[i] for i,x in first.items()),sum("error" in x["issues"] for x in upgrades),
            sum("fail" in x["tests"] for x in upgrades),
            ratio(sum(x["counts"]["nano"] for x in seq if x["effort"]!="low"),totals[a]["nano"]))
    out+=["","首次升档步骤只对实际升档的题取中位数。高于 Low 的费用包含这些请求本身的输入、缓存和输出，不能直接当成升档额外开销。"]
    table(out,"策略 | 观察总数 | 多工具批次 | 缺工具 | 空检索 | 普通错误信号 | 可信测试失败 / 通过 | 实际换档原因及次数")
    for a in ARMS:
        seq=[x for x in events if x["arm"]==a]
        issues=Counter(z for x in seq for z in x["issues"])
        tests=Counter(z for x in seq for z in x["tests"])
        reasons=Counter(x["reason"] for x in seq if x["delta"])
        row(out,NAMES[a],sum(issues.values()),sum(x["calls"]>1 for x in seq),issues["missing"],issues["search"],
            issues["error"],f'{tests["fail"]} / {tests["pass"]}',"、".join(f"{k} × {v}" for k,v in sorted(reasons.items())) or "无")
    out+=["","普通错误信号统计所有可归因的非零返回，可能包含测试失败。只计进入下一次决策的工具观察，提交后没有后续请求的工具不计。"
          "复杂 shell 组合、管道、缺失工具及打印的测试摘要不会单独作为可信通过证据。"]
    table(out,"轨迹复核 | 命令文本含测试工具名 | 其中复合或无法解析 | 其中工具缺失 | 可直接识别的测试调用 | 复合命令中被排除的通过 / 失败摘要")
    checks=[json.loads((CACHE/f"{i}-tools.json").read_bytes()) for i in range(len(data))]
    counts={}
    for a in ARMS:
        evidence=Counter()
        for node,doc in zip(data,checks):
            assert set(node["exported"].get(a,{}))==set(doc.get(a,{}))
            for values in doc.get(a,{}).values():
                evidence.update(values)
        assert evidence["calls"]==sum(x["calls"] for x in events if x["arm"]==a)
        assert evidence["accepted"]==sum(bool(t) for x in events if x["arm"]==a for t in x["tests"])
        counts[a]=evidence
        row(out,NAMES[a],evidence["mention"],evidence["compound_mention"],evidence["compound_missing"],
            evidence["eligible"],f'{evidence["compound_pass"]} / {evidence["compound_fail"]}')
    out+=["","从真实轨迹重新构建每个工具批次，逐一核对路由输入哈希。测试工具名的文本匹配也可能命中脚本内容或注释，"
          "不表示一定执行了测试。最后一列离线放宽命令归因限制，只检查官方摘要格式与整体返回码。"
          "这些摘要未参与真实换档，也不能据此推断放宽规则后的通过率。"]
    out+=["","### 是否有机会降档","",
          "按工具批次统计，使用调用这些工具时的档位。批次内若同时有普通错误，则不作为干净的通过信号。"
          "最后两列只统计本来没有可信通过、但出现了复合命令通过摘要且没有普通错误的批次。"]
    table(out,"策略 | 工具批次 | 其中 Medium 或 High | 可信通过且在 Low | 可信通过且在更高档 | 排除的疑似通过且在 Low | 排除的疑似通过且在更高档")
    for a in ARMS:
        t=counts[a]
        row(out,NAMES[a],t["batches"],t["above_low"],t["clean_pass_low"],t["clean_pass_higher"],
            t["excluded_clean_low"],t["excluded_clean_higher"])
    if not any(counts[a]["clean_pass_higher"] for a in ARMS):
        out+=["","两组均未在高于 Low 时获得满足条件的通过证据。降档逻辑在模拟测试中可触发，本轮真实任务无法验证其效果。"
              "下一步可单独采集管道中测试进程的退出码，并把输出与该进程配对，再衡量降档收益。"]
    out+=["","### 换档组和未换档组"]
    table(out,"策略 | 分组 | 通过 | 该组费用 | 同题固定 Low 通过 | 同题固定 Low 费用 | 对 Low 赢 / 输")
    for a in ARMS:
        for changed in (True,False):
            selected=[i for i in ids if bool(groups[a][i]["changed"])==changed]
            d=compare.aggregate(groups[a],selected)
            b=compare.aggregate(groups["low"],selected)
            w,l=paired(groups[a],groups["low"],selected)
            row(out,NAMES[a],"换过档" if changed else "全程 Low",compare.score(d),USD(d),compare.score(b),USD(b),f"{len(w)} / {len(l)}")
    interruptions=[v for node in data for v in node.get("interruptions",[])]
    if interruptions:
        out+=["","### 未取得模型用量的传输失败","",
              "以下尝试在第一步返回 HTTP 504，没有得到模型回复、Token 或费用回执，也没有执行任何工具。"
              "核对工作进程记录和网关记录后原样归档，从相同题面重新发起首步。两组均只判分一次。"
              "上表汇总有用量回执的请求，这些超时的供应商实际扣费未知。"]
        table(out,"题号 | 策略 | 首次请求 ID | 耗时 | HTTP | 恢复后判分")
        lookup={t["id"]:i for i,t in enumerate(cases)}
        for v in interruptions:
            i,a=lookup[v["task"]],v["arm"]
            row(out,i,NAMES[a],v["key"],f'{v["attempts"][0]["elapsed_s"]:.2f} s',504,
                "通过" if groups[a][i]["solved"] else "未通过")
        affected={lookup[v["task"]] for v in interruptions}
        rest=[i for i in ids if i not in affected]
        clean=[i for i in rest if i!=26]
        out+=["","全量比较保留所有题。下表另列剔除动态首步超时题后的结果，以及同时剔除历史 Low 遇到 HTTP 400 的第 26 题后的结果。"]
        table(out,"策略 | 排除首步超时题 | 费用 | 再排除第 26 题 | 费用")
        for a in ARMS_ALL:
            t=compare.aggregate(groups[a],rest)
            u=compare.aggregate(groups[a],clean)
            row(out,NAMES[a],compare.score(t),USD(t),compare.score(u),USD(u))
    out+=["","### 计量核对与限制","",
          f'- 网关共记录 {len(data[0]["routing"])} 次请求，其中 {len(events)} 次有用量回执，{len(interruptions)} 次未取得用量。另有 {len(data[0]["redeliveries"])} 次同 ID 的链路重传。每次有回执的请求均交叉核对会话、步次、档位、缓存键、历史更新、Token 及费用。'
          '每题核对补丁摘要、必测项目数、通过数和奖励。没有将传输重试作为新模型调用。',
          "- 固定档采用实验 002 正式轨迹口径。该轮另有 None、Low、Medium 非主轨迹可计价费用各 "
          + "、".join(USD(extras[a]) for a in ("none","low","medium"))
          +"。Low 第 26 题曾发生 HTTP 400 且没有该次计价回执，仍按官方未通过计入分母。High 第 47 题沿用实验 001 对原写入命令恢复的补丁。",
          "- 动态第 47 题两组并行判分时主机内存紧张，官方脚本超时，未取得判分。原补丁分开判分，两份结果均可用。生成记录、补丁、轨迹、调用和决策文件在恢复前后哈希一致，未重新生成代码。",
          "- 两组动态策略重新生成轨迹。即使全程 Low，与历史固定 Low 也可能给出不同补丁。换档子组由执行过程决定，不能当成随机对照。"
          "每题每组只有一次正式判分，不能把单轮表现视为稳定提升。","",
          "## 4. 结论",""]
    for a in ARMS:
        t=totals[a]
        out.append(f'- {NAMES[a]} 通过 {t["solved"]} 题，比 Low 多通过 {t["solved"]-totals["low"]["solved"]} 题，'
                   f'费用增加 {t["nano"]/totals["low"]["nano"]-1:.2%}。比 Medium 少通过 {totals["medium"]["solved"]-t["solved"]} 题，'
                   f'节省 {saves(t,totals["medium"]).lstrip("+")}。')
    session,ladder=totals["session"],totals["ladder"]
    wins,losses=paired(groups["session"],groups["ladder"],ids)
    p=exact(len(wins),len(losses))
    out+=["",f'**本轮优先保留 Session Policy 继续研究。** 相对 Ladder 多通过 {session["solved"]-ladder["solved"]} 道，'
          f'已知费用多 ${(session["nano"]-ladder["nano"])/1e9:.6f}。两者直接配对为 {len(wins)} 赢 {len(losses)} 输，'
          f'双侧 p = {p:.4f}。单轮差异不足以证明稳定优势。',""]
    for a in ARMS:
        w,l=paired(groups[a],groups["low"],ids)
        changed=[i for i in w if groups[a][i]["changed"]]
        unchanged=[i for i in w if not groups[a][i]["changed"]]
        fmt=lambda v: "、".join(map(str,v)) or "无"
        out.append(f'- {NAMES[a]} 相对 Low 赢 {len(w)} 道、输 {len(l)} 道。'
                   f'赢的题里，发生过换档的题号为 {fmt(changed)}，全程 Low 的题号为 {fmt(unchanged)}。')
    out+=["","第 26 题的历史 Low 请求异常，第 10 题两种动态策略均未换档。两题的结果差异均不能归功于升档。"
          "第 22、40、46 题值得逐步复核。Session 在这三题都升过档且通过，固定 Low 均未通过。"
          "第 12、33 题中，Session 已升档仍未通过，固定 Medium 通过。后续可从同一工具批次分支对照保持 Low、提前升档和当前时机，隔离生成随机性的影响。",
          "","Session 的第 36 题有一次输出达到上限的重试。研究成本时应连同该请求一起计算，避免低估失败尝试的代价。"
          "两套策略只验证到了升档。若继续优化降档，应先改善测试进程的归因，再用独立题目复验。"]
    out+=["","[逐题数据与换档位置](pairs.csv) · [逐请求用量、决策原因与工具信号](steps.csv)","",
          "CSV 的 usd 为美元，nano 为十亿分之一美元。固定档没有采集动态档位与重试明细，相应列留空。steps 中 previous 表示上一请求发送的档位，gateway_previous 表示网关已提交的档位。"
          "delta 为相邻请求档位之差，wire_switch 表示本请求相对已提交档位是否切换，committed 表示是否更新网关历史。"]
    (HERE/"EXPERIMENT.md").write_text("\n".join(out)+"\n",encoding="utf8")


if __name__=="__main__":
    produce()
