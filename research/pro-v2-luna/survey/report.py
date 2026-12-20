"""Publish both the lab notebook and the portable, offline same-task comparison."""
import csv
import json
import sys

from .metrics import ARMS, HISTORY, HERE, LEVELS, publish
from .methods import METHODS, NAMES
from . import alignment, cache_turns, paired_outcomes, cost_components, judge_time

def cash(r):
    return f'${r["nano"]/1e9:.6f}'+("†" if r.get("unpriced") else "")

def saving(r):
    v=r["saved_pct"]
    if r.get("unpriced"):
        if v>0:
            return f'最多节省约 {v:.1f}%（未知金额合计达 ${r["missing_to_parity_usd"]} 即持平）'
        return f"至少多用约 {-v:.1f}%" if v<0 else "已知部分已与参照持平"
    return f"节省 {v:.1f}%" if v>0 else f"多用 {-v:.1f}%" if v<0 else "费用相同"

def difference(v):
    return f"多通过 {v} 题" if v>0 else f"少通过 {-v} 题" if v<0 else "通过数相同"

def names(levels):
    return "、".join(f"{k.title()} {levels[k]} 次" for k in LEVELS if levels.get(k)) or "尚无决策"

def distribution(d):
    return "，".join(f"{k} {v}" for k,v in sorted(d.items(),key=lambda t:(-t[1],t[0])))

def outcome(arm,row,b,vs,seq):
    flag=b["reason"]
    main=b["actions"]
    s=f'开局选档为 {names(b["opening"])}。'
    if arm=="mom":
        s+="加权评分只决定开局，整题不变。"
    elif arm=="task":
        s+=f'共 {main} 次通道判断，工具型通道命中 {flag.get("lane_agentic",0)} 次。'
    elif arm=="classifier":
        s+=f'直接问了 {main} 次，实际升档 {row["up"]} 次、降档 {row["down"]} 次。'
    elif arm=="stage":
        s+=f'上游判断 {main} 次，其中向较低锚点回退 {flag.get("fall_open",0)} 次，触发保持 {b["holds"]} 次。'
    elif arm in ("dual","saving"):
        s+=f'在 {main} 次两问判断中，层级建议被采纳 {b["accepted"]} 次，思考建议被采纳 {b["reasoning_accepted"]} 次。'
        if arm=="saving":
            s+=f'主动节费拦截 {b["gated"]} 次，层级默认回退 {main-b["accepted"]} 次。'
            if not b["gated"]:s+="本轮没有观测到门槛主动拦截，不能把成本差归给它。"
        else:s+=f'层级未采纳的 {main-b["accepted"]} 次回到 Strong。'
    elif arm=="catalog":
        s+=f'独立分类 {main} 次，费用 ${float(row["router_usd"]):.6f}，占本组 {100*row["router_nano"]/row["nano"]:.1f}%。无效清单回退 {flag.get("invalid_catalog",0)} 次。'
    elif arm=="complexity":
        s+=f'复杂度判断分布为 {distribution(b["tiers"])}。SIMPLE 走 Low，MEDIUM 走 Medium，COMPLEX 和 REASONING 走 High。'
    elif arm=="alias":
        s+=f'{row["main_calls"]} 次执行请求的别名、目标档及外发档一致。'
    elif arm=="table":
        s+=f'实际出现 {len(b["labels"])} 个标签组合，查表时只保留可映射的 OpenAI 档位。'
    elif arm=="adaptive":
        if seq:
            changes=sum(q["incumbent_before"]!=q["incumbent_after"] for q in seq)
            s+=f'按题探索 {b["roles"].get("test",0)} 次，常用档更换 {changes} 次，最后一次选档后的常用档为 {seq[-1]["incumbent_after"].title()}。'
    if b["expired"]["calls"]:
        s+=f' 有 {b["expired"]["calls"]} 次长时间中断后的请求保留了缓存键，网关会话已过期。费用计入本组，热会话统计单列。'
    if b["agent_status"].get("TimeExceeded"):
        s+=f' 有 {b["agent_status"]["TimeExceeded"]} 题执行超时，仍按官方测试对工作区补丁判分。'
    if row["unpriced"]:
        s+=f' 有 {row["unpriced"]} 次请求未返回用量，费用仅为可计量部分。'
    active=[lv for lv in LEVELS if row[lv]]
    if len(active)==1:
        s+=f'所有主请求均走 {active[0].title()}，本次没有产生档位差异。'
    elif row["changed"]:
        s+=f'有 {row["changed"]} 题在执行中换过档。'
    elif arm not in ("mom","table","adaptive"):
        s+="选档只随题目变化，未出现题内换档。"
    comp=vs[arm,"medium"]
    sentence=f'与同题固定 Medium 相比，{difference(comp["wins"]-comp["losses"])}，费用{saving(comp)}。'
    if arm=="alias":
        sentence+="只能据此验证别名接入和观察复跑波动。"
    if arm=="saving" and (arm,"dual") in vs:
        r=vs[arm,"dual"]
        sentence+=f'与双维组相比，{difference(r["wins"]-r["losses"])}，费用{saving(r)}。'
    if arm=="adaptive":
        sentence+="本次观察对应这一条有顺序的反馈历史。"
    return dict(observed=s,conclusion=sentence)

def interpretation(rows,vs):
    new=[rows[a] for a in ARMS]
    base=rows["medium"]
    exact=[r for r in new if not r["unpriced"]]
    def qualifying(ref):
        return [r for r in new if r["solved"]>=ref["solved"] and r["nano"]<ref["nano"]]
    def pending(ref):
        arm_names="、".join(NAMES[r["arm"]] for r in qualifying(ref) if r["unpriced"])
        return "另有"+arm_names+"缺少用量，能否更省取决于未知费用。" if arm_names else ""
    matched=[r for r in qualifying(base) if not r["unpriced"]]
    cheapest=min(exact,key=lambda x:x["nano"])
    best=min(new,key=lambda x:(-x["solved"],x["unpriced"],x["nano"]))
    leader=min(matched,key=lambda x:x["nano"]) if matched else best
    arm=leader["arm"]
    c=vs[arm,"medium"]
    if matched:
        title=f'{NAMES[arm]}达到 {leader["solved"]}/50，比固定 Medium {saving(c)}'
        text=f'{len(matched)} 组可确认本轮至少通过 {base["solved"]} 题，且费用低于固定 Medium。其中{NAMES[arm]}花费最低，为 {cash(leader)}。'
    else:
        same=[r for r in new if r["solved"]==base["solved"]]
        if best["solved"]==base["solved"] and all(r["nano"]>base["nano"] for r in same) and not leader["unpriced"]:
            title=f'同样通过 {base["solved"]} 题，固定 Medium 成本最低'
            text=(f'新增 {len(new)} 组里，{len(same)} 组追平固定 Medium，没有一组超过它。'
                  f'固定 Medium 的 50 题总费用为 {cash(base)}。追平它的方案中，'
                  f'{NAMES[arm]}最省，花费 {cash(leader)}，')
        else:
            title="本轮未能确认有新方案达到固定 Medium 的通过数并降低费用"
            text=(f'固定 Medium 通过 {base["solved"]}/50，花费 {cash(base)}。'
                  f'新策略最高通过 {best["solved"]}/50。{NAMES[arm]}达到这一通过数，'
                  +("已知" if leader["unpriced"] else "")+f'费用 {cash(leader)}。')
        if not leader["unpriced"] and leader["nano"]>base["nano"]>0:
            text+=f'比固定 Medium 贵 {100*(leader["nano"]/base["nano"]-1):.2f}%。'
    text+=("两组解出的题完全相同。" if not c["wins"] and not c["losses"] else
           f'与固定 Medium 逐题对照，它多解出 {c["wins"]} 题，同时漏掉对方解出的 {c["losses"]} 题。')+pending(base)
    inexpensive=f'账单完整的 {len(exact)} 个新组里，{NAMES[cheapest["arm"]]}最便宜，花费 {cash(cheapest)}，通过 {cheapest["solved"]}/50。'
    session=rows["session"]
    above=[r for r in qualifying(session) if not r["unpriced"]]
    inexpensive+=f'上次 Session Policy 通过 {session["solved"]}/50，花费 {cash(session)}。'
    inexpensive+=(f'本轮有 {len(above)} 组可确认达到这一通过数且更省。' if above else
                   '本轮仍未找到能保住这一通过数、费用更低的新策略。')+pending(session)
    return dict(arm=arm,title=title,text=text,economy=inexpensive,cheapest=cheapest["arm"])

def note_table(headers,rows):
    def cells(row):return "| "+" | ".join(str(v) for v in row)+" |"
    return "\n".join([cells(headers),cells(["---"]*len(headers)),*(cells(r) for r in rows)])

def pp(v):
    return f'{v:+.1f}' if v else '0.0'

def sensitivity_count(r,base):
    lower,upper=r[base+"_count_at_least_as_many_and_cheaper"],r[base+"_possible_count"]
    return f"{lower}/50" if lower==upper else f"{lower}–{upper}/50"


def sensitivity_note(details,groups):
    rows=details["sensitivity"]
    if not rows:return "待全部同题判分完成后复算。"
    def qualify(r,c):
        return not r.get("unpriced",0) and r["solved"]>=c["solved"] and r["nano"]<c["nano"]
    retained={r["arm"]:r for r in rows}
    notes=[]
    for base in ("medium","session"):
        original=[a for a in ARMS if qualify(groups[a],groups[base])]
        restricted=[a for a in ARMS if qualify(retained[a],retained[base])]
        changes=[a for a in ARMS if (a in original)!=(a in restricted)]
        note=(f'以{NAMES[base]}为参照，达到同等或更高通过数且更省的组，'
              f'完整 50 题有 {len(original)} 个，移除第 19 题后有 {len(restricted)} 个。')
        note+=("变化涉及"+"、".join(NAMES[a] for a in changes)+"。" if changes else "符合条件的组没有变化。")
        notes.append(note)
    masks=[("clean","去掉第 18、19、28、33 题后，余下 46 题"),
           ("common","在 46 题中再去掉迁移后重算开局的第 40 题，余下 45 题")]
    if details.get("verifier_timeouts"):
        masks.append(("graded","在 46 题中改为去掉判分超时的第 21 题，余下 45 题"))
    for label,desc in masks:
        subset={r["arm"]:dict(solved=r[label+"_solved"],nano=r[label+"_nano"]) for r in rows}
        parts=[]
        for base in ("medium","session"):
            before=[a for a in ARMS if qualify(groups[a],groups[base])]
            after=[a for a in ARMS if qualify(subset[a],subset[base])]
            changed="、".join(NAMES[a] for a in ARMS if (a in before)!=(a in after))
            parts.append(f'相对{NAMES[base]}达标的有 {len(after)} 组'+
                         (f"（与完整结果相比有变化的为{changed}）" if changed else "（名单不变）"))
        notes.append(desc+"，"+"，".join(parts)+"。")
    return "以下达标名单只包含能确认完整费用的组。"+"".join(notes)

def adaptive_subsets(details,pairs):
    """Explain the small subset where the order-dependent method ties the control."""
    if not details.get("matched"):return ""
    by={(v["scope"],v["arm"]):v for v in details["matched"]}
    outcomes={(r["arm"],r["index"]):r["official_solved"] for r in pairs}
    def ids(scope):
        return set(details["openings"][scope]["indices"])
    def exclusive(group,arm,base):
        return sorted(i+1 for i in group if outcomes[arm,i] and not outcomes[base,i])
    def label(values):return "第 "+"、".join(map(str,values))+" 题" if values else "无"
    strict=ids("all")
    primary=ids("primary")
    if not strict<=primary or any(outcomes[a,i] not in (0,1) for i in primary for a in ("adaptive","session")):
        raise ValueError("unmatched or ungraded subset")
    a,b=(by["all",k] for k in ("adaptive","session"))
    c,d=(by["primary",k] for k in ("adaptive","session"))
    achieved=exclusive(strict,"adaptive","session")
    missed=exclusive(strict,"session","adaptive")
    extra=exclusive(primary-strict,"session","adaptive")
    if a["solved"]!=b["solved"] or not a["session_saved_pct"]>0 or c["solved"]>=d["solved"]:
        return ""
    if (a["session_wins"],a["session_losses"])!=(len(achieved),len(missed)):
        raise ValueError("inconsistent matched wins")
    return (f'有一个受样本范围影响的结果。开局完全相同的 {len(strict)} 题里，历史自适应和 Session Policy '
            f'都通过 {b["solved"]} 题，费用分别为 {cash(a)} 和 {cash(b)}，前者少花 {a["session_saved_pct"]:.2f}%。'
            f'对比两组，历史自适应独解{label(achieved)}，Session Policy 独解{label(missed)}。'
            f'放宽到两条主要基线一致的 {len(primary)} 题后，两组分别通过 {c["solved"]} 和 {d["solved"]} 题。'
            f'新增的 {len(primary-strict)} 题中，Session Policy 比历史自适应多解出了{label(extra)}。'
            '这是事后筛选的子集，历史自适应沿用实际反馈顺序。')


def matching_note(details):
    if not details["openings"]:
        return "全部 17 组判分后再进行首轮消息的严格配对。"
    m,s,p,a=(details["openings"][k] for k in ("medium","session","primary","all"))
    numbers=lambda x:"、".join(str(i+1) for i in x["different"]) or "无"
    return (f'核对 850 条轨迹，11 个新组每题的系统消息和首条用户消息均逐字节一致。'
            f'历史固定 Medium 在第 {numbers(m)} 题、Session Policy 在第 {numbers(s)} 题与新组不同。'
            f'差异均限于 Linux 版本行。17 组间共有 {len(a["different"])} 题存在这种差异。'
            f'去掉四道中断题和所有未取得官方判分的题后，开局与两条主要基线都相同的有 {p["n"]} 题，'
            f'与全部历史组都相同的有 {a["n"]} 题。只比较同一列内的结果，两个子集都保留原来的工作流反馈。')


def matched_table(details):
    data={(r["scope"],r["arm"]):r for r in details["matched"]}
    return note_table(["方法","与两条基线一致","费用","比 Medium 节省","比 Session 节省","17 组一致","费用"],
        [[NAMES[a],f'{p["solved"]}/{p["n"]}',cash(p),f'{p["medium_saved_pct"]:+.1f}%',
          f'{p["session_saved_pct"]:+.1f}%',f'{g["solved"]}/{g["n"]}',cash(g)]
         for a in ("medium","session",*ARMS) for p,g in [(data["primary",a],data["all",a])]])


def deadline_note(details,groups):
    if not details["verifier_timeouts"]:return ""
    g=groups["adaptive"]
    return (f'新跑的 {details["task_count"]} 份任务有 {details["graded"]} 份官方判分。第 21 题的 gh-aw 历史自适应组'
            f'已提交补丁，判分到 3,000 秒上限仍未返回结果。主表按限时内解决 {g["solved"]}/{g["n"]} 统计，'
            f'已有官方判分的样本为 {g["solved"]}/{g["graded"]}。若将未判题视为未知，完整样本解决数范围是 '
            f'{g["solved"]} 至 {g["solved_upper"]} 题。没有填补单测分数或工作流反馈。'
            f'实际选档 50 次，确认反馈 {details["feedback_received"]} 次，未确认的是最后一次。'
            '配对胜负、通过率差和区间也按限时统计。若对照通过该题，超时格计入本组漏解。')


def stage_session_note(details):
    x=details["stage_session"]
    if not x:return ""
    cut=lambda name:100*(1-x["delta_"+name]/x["full_"+name])
    return (f'把 Switchyard 原版 Stage 的状态保留到本题结束，{x["cases"]} 题的 {x["requests"]} 次请求'
            f'均与原记录相符，包含 {x["multiple"]} 批多工具和 {x["retries"]} 次格式重试。'
            f'两侧都使用常驻进程。只发送新增消息后，原版 drive 调用从 {x["full_drives"]:,} 次降到 '
            f'{x["delta_drives"]:,} 次，减少 {cut("drives"):.1f}%。送入 Rust 的 JSON 数据从 '
            f'{x["full_bytes"]:,} 降到 {x["delta_bytes"]:,} 字节，减少 {cut("bytes"):.1f}%。'
            f'{x["tools"]} 个工具批次的本地耗时中位数由 {x["full_tool_ms"]:.3f} 毫秒变为 '
            f'{x["delta_tool_ms"]:.3f} 毫秒。这是同一轨迹的离线测量，主模型上下文、用量和账单不变。')


def pin_note(details):
    p=details.get("lite_sessions")
    if not p:return "会话开关等待原生输入判别完成。"
    return (f'在 {p["tasks"]} 条轨迹上固定原生用户输入和分类分数。除 {p["retries"]} 次格式修复外，'
            f'逐请求分类 {p["every"]} 次，只设 user_turn 却没有会话 ID 时仍分类 {p["anonymous"]} 次。'
            f'提供稳定 ID 后，user_turn 和 session_affinity 分别分类 {p["turn"]} 和 {p["affinity"]} 次。'
            f'两者均复现原生逐请求档位。减少的是本地分类，主模型请求数不变。'
            '单条任务没有新用户追问，工具错误也不会触发新判别。此处没有模拟会话过期。')


def markdown(dest,details,groups,vs,info,top,seq):
    summary=list(groups.values())
    new=[groups[k] for k in ARMS]
    paid=sum(r["calls"]-r["unpriced"] for r in new)
    total=details["total_nano"]/1e9
    amount=sum(r["router_nano"] for r in new)/1e9
    with (HERE/"pilot.csv").open(encoding="utf8") as f:pilot=sum(float(z["cost_usd"]) for z in csv.DictReader(f))
    lines=["# 实验 005 · 五个开源项目的推理强度策略",
           "[交互报告](experiments.html) · [原始设计](PLAN.md) · [复核运行手册](RUNBOOK.md) · [上一轮](../dynamic/EXPERIMENT.md)",
           "## 为什么做",
           "上一轮同题实验里，固定 Medium 和 High 都通过 47 题，Session Policy 用更少费用通过 45 题。这次要看其他开源路由方法能否在同一批题上进一步降低成本，同时保住解决数。另一个问题是，接入单个模型后究竟有多少策略仍会换档。",
           "## 本轮观察",f'**{top["title"]}。** '+top["text"],top["economy"],
           "每组只跑一轮。先看新增解出和漏解的题数，再看费用。别名组是复跑对照。只用一个档位的组相当于再次采样该档，数据差异不能直接归因于切换策略。",
           "## 同题结果",deadline_note(details,groups),
           "[第 21 题的判分超时凭据](timeout20.json) · [中断和复核记录](INCIDENT.md)" if details["verifier_timeouts"] else "",
           "前六行为历史对照，后十一行为本次新跑。美元费用覆盖成功和未通过任务的全部可计量请求，含清单分类。每解决一题费用为整组可计量总额除以解决数。第 18 题清单组和第 33 题节费组各有一次 HTTP 500，第 33 题历史自适应组有一次 HTTP 504。这三次均未收到用量。带 † 的费用为已知小计，节省率是按已知金额计算的上限。三个缺失金额均未知，本轮总计也只统计可核对部分。",
           note_table(["方法","通过","通过率","总费用","每题","每解决一题","主请求","独立分类 API","本地 Jev","题内换档数"],
            [[NAMES[r["arm"]],f'{r["solved"]}/{r["n"]}',f'{r["rate"]:.0f}%',cash(r),f'${float(r["per_case"]):.6f}',
              f'${float(r["per_solved"]):.6f}' if r["per_solved"] else "—",r["main_calls"],r["router_calls"],r["judge_calls"],
              r["up"]+r["down"]] for r in summary]),
           "## 费用和 Token",
           f'正式新增 {details["task_count"]} 份轨迹，其中 {details["graded"]} 份有官方判分，{paid:,} 次 API 请求有用量，{details["unpriced"]} 次用量未知。按已知回执，主模型 ${total-amount:.9f}，独立分类 ${amount:.9f}，合计 ${total:.9f}。[接入试跑](pilot.csv) 另有 4 份、55 次调用，共 ${pilot:.9f}，不计入对照。',
           "推理 Token 已包含在输出中。缓存读写属于输入。全部 API 读占比包含清单分类的输入，主请求读占比只算执行模型。每百万 Token 按普通输入 $0.10、缓存读 $0.01、短写 $0.125、长写 $0.25、输出 $0.50 复算。CPU 成本未折成 API 费用，Vela 开局信号复用上次结果。",
           note_table(["方法","输入","缓存读","缓存写","全部 API 读占比","主请求读占比","输出","其中推理","执行费用","分类费用"],
               [[NAMES[r["arm"]],f'{r["prompt"]:,}',f'{r["hit"]:,}',f'{r["write"]:,}',f'{r["hit_pct"]:.2f}%',f'{r["main_hit_pct"]:.2f}%',
                 f'{r["output"]:,}',f'{r["reasoning"]:,}',f'${float(r["main_usd"]):.6f}',f'${float(r["router_usd"]):.6f}']for r in summary]),
           "### 哪一部分花费最多",
           cost_components.gap(details["components"]),
           note_table(["方法",*cost_components.LABELS,"合计"],
                      [[NAMES[a]+("†" if groups[a]["unpriced"] else ""),
                        *[f'${details["components"][a][k]/1e9:.6f}' for k in cost_components.FIELDS],
                        cash(groups[a])] for a in (*HISTORY,*ARMS)]),
           "上表分项互斥，按美元显示，四舍五入后可能与合计有微小差异。其他输出包含工具调用。"
           "[逐题费用拆分](cost_components.csv) 使用十亿分之一美元计量。",
           "## 固定 Medium 配对对照",
           "胜与负分别表示本组单独解出的题数和只有对照解出的题数。正节省率表示费用更低。区间按同题配对重抽 20,000 次，随机种子 20261219。在线自适应组有顺序依赖，区间只能描述本次序列。多组比较和单次生成均不足以证明稳定非劣。三组带 † 的费用区间只反映已知部分的抽样波动，不包含缺失金额的不确定性。",
           note_table(["方法","胜 / 负","通过差（百分点）","95% 区间","费用节省","95% 区间","相对 Session 节省"],
               [[NAMES[a]+("†" if r["unpriced"] else ""),f'{r["wins"]} / {r["losses"]}',pp(r["pp"]),f'{pp(r["pp_low"])} 至 {pp(r["pp_high"])}',
                f'{r["saved_pct"]:+.1f}%',f'{r["saved_low"]:+.1f}% 至 {r["saved_high"]:+.1f}%',
                f'{vs[a,"session"]["saved_pct"]:+.1f}%']for a in ARMS for r in [vs[a,"medium"]]]),
           "## 通过数相同，解出的题也一样吗",
           paired_outcomes.describe(details["overlap"],NAMES)+" [逐题核对](outcomes.csv)",
           "## 哪些组可以当作复跑对照",
           "只有整组所有主请求都使用同一档位，才按该档的复跑对照列出。另将别名组与相同的 Session Policy 配对。即使所选档位相同，重新生成、执行时序和可用预算也会使结果不同。费用差按本轮减去对照计算，负值代表更省。比较仅针对这批题，不能据此断言某项策略永远不换档。",
           note_table(["本轮","对照","通过数","独解 / 漏解","主模型费用差","独立分类费","合计费用差"],
              [[NAMES[r["arm"]],NAMES[r["baseline"]],f'{r["solved"]} / {r["baseline_solved"]}',f'{r["wins"]} / {r["losses"]}',
                f'${r["main_difference"]/1e9:+.6f}',f'${r["router_nano"]/1e9:.6f}',f'${r["total_difference"]/1e9:+.6f}'] for r in details["controls"]]),
           "[导出复跑分解](controls.csv)",
           "## 实际换档与时间",
           "Low、Medium、High 按主执行请求计，换档按相邻请求的目标档计算。路由耗时包含取证、分类器排队和通信，剔除单纯保持与格式重试。Open-Jev 计算中位数取自原始服务回执。Vela 复用开局信号，不计信号推理时间。任务分流的分位数含题内已经算过的通道结果。历史自适应由 0 号机在启动执行器之前选档。执行机仅记录读取选档结果的时间，故该组在线分位数留空，原版 JS 的单独复测见下文。",
           note_table(["方法","Low","Medium","High","换档题数","升 / 降","路由 P50 毫秒","路由 P95 毫秒","Jev P50 毫秒"],
               [[NAMES[r["arm"]],r["low"],r["medium"],r["high"],r["changed"],f'{r["up"]} / {r["down"]}',
                *(f'{r[key]:,.2f}' if r[key] is not None else "—" for key in ("p50_ms","p95_ms","jev_p50_ms"))]for r in new]),
           "### 逐请求判别的时间花在哪里",
           judge_time.note(details["judge_time"]),
           note_table(["方法","开局","续用原档","换档","计算（秒）","等锁（秒）","其余（秒）","工具后计算（秒）"],
                      [[NAMES[a],r["opening"],r["hold"],r["switch"],
                        *[f'{r[k]/1e6:,.1f}' for k in ("compute_us","queue_us","other_us","tool_compute_us")]]
                       for a,r in details["judge_time"].items() if a!="all"]),
           "只统计有本地判别器回执的请求。一次工具批次只做一次判别。工具后计算是计算列的子集。"
           "续用原档需要先完成判别，不能事后将全部续用当作可以省去的调用。"
           "[按阶段拆分](judge_time.csv) · [第 19 题中断记录](INCIDENT.md)",
           "## 换档后的缓存读数",cache_turns.describe(details["cache"]),
           note_table(["方向","主请求","缓存读取大于零","上次总输入","本次总输入","本次缓存读取","读占本次输入","单次差值范围"],
               [[cache_turns.LABELS[r["turn"]],r["n"],r["positive"],f'{r["previous_prompt"]:,}',f'{r["prompt"]:,}',
                 f'{r["hit"]:,}',f'{r["hit_pct"]:.2f}%',str(r["gap_min"]) if r["gap_min"]==r["gap_max"] else
                 f'{r["gap_min"]} 至 {r["gap_max"]}'] for r in details["cache"]["directions"]]),
           "本次输入包括新增工具输出，直接比较读占比会混入新增文本长度的影响。[按方法和方向检查](cache_turns.csv) · [同一轨迹内对照](cache_within.csv) · [逐请求核对](steps.csv)",
           "## 复用原版程序能缩短多少本地等待",
           "同一执行机用原来的调用方式与常驻子进程各回放一遍。每次都重新构造可见状态并核对正式决策。单位为毫秒。整题保持和格式重试不计时。两种模式都按题和实验组清空特征缓存，保留题内复用，调用程序的次数可能少于决策数。更快次数仅比较这一次配对回放。",
           note_table(["方法","次数","调用常驻程序","原 P50","复用 P50","原 P95","复用 P95","复用更快"],
               [[NAMES[r["arm"]],r["n"],r["invoked"],*[f'{r[k]:.3f}' for k in
                 ("fresh_p50_ms","reused_p50_ms","fresh_p95_ms","reused_p95_ms")],r["faster"]] for r in details["streams"]]),
           "复用的仅是 Go、Rust、Node 进程。LiteLLM 两组的调用方式没有变化，用于观察两次测量之间的波动。历史自适应单独在控制机运行原版 JS，原模式与复用模式都取三次中位数。模拟分类传输复用正式记录，不含神经网络前向、API 或排队。三档、历史和主实验费用均保持不变。[分项用时](streams.csv) · [调用说明](STREAMS.md)",
           "### Switchyard 每个工具批次只处理一次",
           stage_session_note(details)+" [逐步对照](stage_session.csv) · [源码接入](stage_native/README.md)",
           "## 官方源码接到单模型上，什么会影响选档",
           "[五个项目的源码与覆盖范围](SOURCES.md) · [Open-Jev 服务接口](SYSTEMONE.md) · [摘要输入协议核对](systemone.csv) · [原生输入协议核对](native_http.csv)",
           alignment.service_note(details),
           "下面把输入、阈值、候选范围分开核对。沿用正式轨迹，改变某个条件后只比较当次选档。回放结果不能换算成新的通过率或整题节省。",
           note_table(["项目","策略","核对点","结果","数据"],[
                [v["project"],v["name"],v["aspect"],v["finding"],f'[逐条]({v["file"]})']
                for v in alignment.rows(details,groups)]),
           "### LiteLLM 的会话开关能减少多少次分类",
           pin_note(details)+" [逐请求原因](lite_sessions.csv) · [如何接入](LITELLM.md)",
           "## 为什么 Session Policy 复跑组与原版设置会选不同的档",
           alignment.session_note(details["session_probe"]),
           "逐次保留实测历史和候选，临时替换参数并调用原版 Go。每列均与各自的正式选择比较，方向表示相对于该次实测档位的变化。各行可能命中同一个请求，不可相加。",
           note_table(["替换项","Session 更高","更低","涉及题数","别名组更高","更低","涉及题数"],
                      alignment.session_rows(details["session_probe"])),
           "[参数和工具结果如何核验](session_native/README.md) · [逐步选择](session_probe.csv) · [逐工具证据](session_signals.csv)",
           "## 逐项解释"]

    for arm in ARMS:
        item=info[arm]
        result=groups[arm]
        lines.extend([f'### {item["project"]} · {NAMES[arm]}',
            item["question"],item["method"]+" "+item["adapter"],
            f'本组通过 {result["solved"]}/50，费用 {cash(result)}。'+item["observed"],
            item["conclusion"],
            f'[上游实现]({item["url"]}) · [适配文件]({item["link"]})'])
    lines.extend(["## 适配边界与额外成本",
        "CodeWhale 原版在外层用户轮次选择方案。这批任务每题只有一轮真实用户输入。表中额外分类只计算收到工具结果后再次发起的分类，格式重试不重复分类。费用与耗时均来自实际记录。若改变首次选档或后续路径，主模型成本和最终结果都可能变化。",
        note_table(["组","开局数","额外分类","其中额外 API 费用","额外 Jev 计算秒数","与开局不同的请求","涉及题数"],
           [[NAMES[a],v["n"],v["extra_calls"],f'${v["extra_nano"]/1e9:.9f}',f'{v["extra_compute_us"]/1e6:.1f}',
             v["different_steps"],v["different_cases"]] for a,v in details["turn_stats"].items()]),
        "另用 gh-aw 上游 Go 路由表只提供 Luna 三档，按每一条原始开局重新选档，仅比决策。历史固定 High 的 50 个首轮输入也单独核对。不同候选池的回放没有额外判分。",
        "[CodeWhale 逐题额外调用](turns.csv) · [gh-aw 两种候选池](offers.csv) · [原生标签与正文](awf_labels.csv) · [原模型名与档位别名](awf_models.csv) · [vLLM 信号对照](VLLM.md) · [逐题通道复核](vllm_routes.csv) · [Switchyard 前缀](stage_native/prefix_check.md) · [状态行对照](stage_observations.csv) · [结构化请求长度](direct_inputs.csv) · [Switchyard 原始输入](direct_contrast.csv) · [CodeWhale 与 LiteLLM 原始输入](native_inputs.csv) · [节点迁移](allocation.csv) · [CodeWhale 清单边界](cw_native/CATALOG.md) · [LiteLLM 传输](LITELLM.md) · [逐请求本机复核](lite_transport.csv) · [档位覆盖检查](lite_precedence.csv) · [gh-aw 顺序回放](orders.csv)",
        "## 查表和自适应串联后还能探索吗",
        "总共 300 次原版控制器选择，按 50 题的实际到达顺序建立六条独立历史。先取得控制器回执，再读取相应档位在历史实验中的成绩。表中次数为整题选择。历史通过数和美元都是旧样本重算，没有新增主模型实验。",
        note_table(["模型名","排序","初始档","Low","Medium","High","探索","历史通过","历史费用"],
            [["三个逻辑名" if k.startswith("aliases") else "同一个 Luna",
              "固定" if k.endswith("fixed") else "查表","空" if k.endswith("cold") else "Medium",
              r["low"],r["medium"],r["high"],r["tests"],r["solved"],f'${r["nano"]/1e9:.9f}']
             for k,r in details["awf_controller"].items()]),
        "控制器按基础模型名去重探索候选。同名时预设 Medium 就一直用 Medium，留空时从这批题的表内首选 High 开始并沿用。三个逻辑名允许探索，但本轮探索集中在开局。换成三种推理强度会改变原机制的含义。[接入和复核](gh_controller.md) · [原版控制器回放](awf_controller.csv)",
        "## gh-aw 如果改变答题顺序或失败代价",
        "以下只用固定档历史成绩。每次先执行原版 JS，再查所选档位的历史成败和费用。每种失败代价使用相同的 1,000 个排列。三档的美元换算比例固定，正式实验仅使用 balanced。表中为排列分布，不能解读成新题通过率或 1,000 次独立模型实验。",
        note_table(["设置","一次失败代价","通过数中位","通过数 P5–P95","费用中位","49 次 Low 的序列","达到 Medium 通过数且更省"],
          [[k,f'${v["price_usd"]:.3f}',f'{v["solved"]["median"]:g}/50',f'{v["solved"]["p05"]}–{v["solved"]["p95"]}',
            f'${v["nano"]["median"]/1e9:.6f}',f'{v["all_after_first_low"]:,}/1,000',f'{v["medium_meets"]:,}/1,000']
           for k,v in details["price_levels"].items()]),
        "另有一次发送前的输入校验中止。第 40 题迁移到不同内核后，按实际首轮消息重新运行原版 Vela，原始尝试没有到达主模型。全题 11 组独立运行。见[补充信号](vela39.json)和[处置记录](INCIDENT.md)。",
        "## 四道中断任务对比较结果的影响",
        "第 18 题的清单组第 30 次主请求返回 HTTP 500。保留这次中断及全部已知费用。工作区根据原写入命令恢复并核对 9 项证据，未重新请求模型。没有原始完整补丁可逐字节对照，保留原样本。",
        "4 号机出现内存等待并长时间失联。两次判分在产生结果前超时，恢复后沿用原补丁判分。另有两组生成超时，保留原轨迹，其中直接分类组从完整工具输出恢复补丁并在两个干净容器中逐字节核对。恢复未重新请求模型。见[处置和证据](INCIDENT.md)。",
        "第 28 题迁移时过早写入停止标记，导致任务分流和复杂度分类各有一次本地连接失败，两个请求均未到达网关。按原 ID、消息、工具记录和先前用量接续，两次各有一条实际回执。任务分流复建了两批文件写入，无法核对超时前的完整工作区快照。两组延续原计时上限。见[接续证据](continuation27.json)与[后续批次的停止保护测试](DRAIN.md)。",
        "第 33 题的历史自适应组在第 5 次主请求收到 HTTP 504。此前仅检查文件与搜索源码，原镜像两次导出均为空补丁。保留这次超时，反馈采用实际判分和前四次已知费用。同一题的节费组第 3 次主请求返回 HTTP 500，前两步只读。保留原有三次 Jev 决策，独立验证空补丁。第 40 题迁移后仅首轮 Linux 版本行变化，三个依赖 Vela 的组使用对应实际输入重算的原模型信号。",
        "单独检查缺一笔费用对历史自适应的影响。使用原版 JS 调整第 43 次反馈中的费用，在第一次选档变化处停止。加价只用于压力测试，实际账单保留未知。逐步记录见 [feedback_cost.csv](feedback_cost.csv)。",
        note_table(["假设额外费用","核对的后续选择","首次选档分歧（序列位置）"],
            [[f'${r["extra_nano"]/1e9:.9f}',r["checked"],r["first_change"] or "无"] for r in details["feedback_cost"].values()]),
        sensitivity_note(details,groups),
        "以下 17 组同时移除第 19 题。带 † 的费用仍是小计，节省率为上限。末两列将 50 题逐一各去掉一题，统计有几次能在余下 49 题里至少达到对照的通过数且 API 总费用更低。若有未计价请求，范围下限只计已确认的次数，上限包括金额仍可能达标的次数。这是对单题影响的检查，不能视作 50 轮独立实验。在线自适应组仍沿用实际反馈序列。",
        note_table(["方法","通过","费用","相对 Medium 节省","相对 Session 节省","逐一去题达标 · Medium","逐一去题达标 · Session"],
            [[NAMES[r["arm"]],f'{r["solved"]}/49',cash(r),*[f'{r[b+"_saved_pct"]:+.1f}%'+("†" if r["unpriced"] else "") for b in ("medium","session")],
              sensitivity_count(r,"medium"),sensitivity_count(r,"session")] for r in details["sensitivity"]]),
        "同时移除第 18、19、28、33 题后，剩余 46 题没有这些中断且都有完整费用。再去掉迁移后重算开局的第 40 题得到 45 题。另见下文逐题比对实际历史消息的结果。节省比例基于相同的 46 题。另从 46 题中去掉未获判分的题，单列已判分子集。48 题和 47 题的中间结果保留在 CSV 中。排除只改变汇总范围，不重置既有反馈。",
        note_table(["方法","通过 / 46","费用 · 46 题","相对 Medium 节省","相对 Session 节省","排除迁移题 / 45","费用 · 45 题","仅完整判分","费用 · 完整判分"],
            [[NAMES[r["arm"]],f'{r["clean_solved"]}/46',f'${r["clean_nano"]/1e9:.6f}',
              f'{r["medium_clean_saved_pct"]:+.1f}%',f'{r["session_clean_saved_pct"]:+.1f}%',
              f'{r["common_solved"]}/45',f'${r["common_nano"]/1e9:.6f}',f'{r["graded_solved"]}/{r["graded_n"]}',
              f'${r["graded_nano"]/1e9:.6f}'] for r in details["sensitivity"]]),
        "[下载单题影响和费用区间](sensitivity.csv)",
        "## 首轮消息完全一致时的结果",matching_note(details),details["adaptive_subsets"],matched_table(details),
        "节省率对应两条主要基线都一致的题。另附[逐题开局哈希](openings.csv)及[四种匹配范围和逐组胜负](matched.csv)。",
        "## 复现与限制",
        "从 `research/pro-v2-luna` 运行 `python -I -B survey/verify_export.py`，可用仓库内的公开表复核 Token 计费、请求顺序、原版选档对照与配对结果。仅需 Python 标准库。原始回执与官方判分的审计另见[运行手册](RUNBOOK.md)。",
        "使用同一份 SWE-bench Pro V2 非 Hard 50 题。沿用 mini-SWE-agent 2.4.6、P2、固定镜像摘要、官方提交和判分。主执行每题 2940 秒，cost_limit 3.0，step_limit 0，每次输出上限 16,384 Token，官方判分上限 3000 秒。隐藏测试只参加判分。不同组分别生成，不复用对方的补丁和 API 回答。",
        "同题同组保持一个 prompt_cache_key，换档使用 configuration_update。不同会话使用不同键。实际缓存读 Token 不能证明物理 KV 缓存完全共享，也不能单独归因于换档。每次请求单独核验发送档位和缓存更新链。",
        "本轮只对比适配到单个执行模型的路由机制，不代表这些项目原生多模型部署下的性能。开源分类器给出的选择概率并非修复成功率。判别后端、输入压缩及档位合并均可能改变结果。",
        "历史对照取此前正式可计量的同题结果。原报告中已归档的中断开销和无回执请求不再重复计算。当前核验范围与例外见[运行手册](RUNBOOK.md)。",
        f'从原始 logits 复算的 [Open-Jev 判别](decision_check.csv) 共 {details["decision_checks"]:,} 次。温度校准、概率、置信度及上游选择均复核，校验过程中未重新运行神经网络。CodeWhale 两组的公式与正对照见[节费条件核验](GATE.md)。',
        "[总表](summary.csv) · [配对差异](paired.csv) · [逐题结果](pairs.csv) · [逐请求记录](steps.csv) · [反馈顺序](workflow.csv) · [原生回放](replay.csv) · [双维与节费同状态复核](same_state.csv) · [机器可读的汇总](details.json)"])
    (dest/"EXPERIMENT.md").write_text("\n\n".join(lines)+"\n",encoding="utf8")

def build(final=False):
    dest,details,summary,pairs,comparisons,seq=publish(final)
    if final:
        from . import verify_export
        verify_export.verify(dest)
    groups={r["arm"]:r for r in summary}
    vs={(r["arm"],r["baseline"]):r for r in comparisons}
    observed={a:outcome(a,groups[a],details["behavior"][a],vs,seq)
                for a in ARMS if a in groups}
    info={a:{**item,**observed.get(a,dict(observed="等待完整判分",conclusion=""))} for a,item in METHODS.items()}
    first,repeated=(details["task_lookups"][k] for k in ("first","repeat"))
    if first["n"] and repeated["n"]:
        info["task"]["observed"]+=(
            f' 同题首次出现的通道输入 {first["n"]} 次，整次路由耗时中位 {first["p50_ms"]:.2f} 毫秒。'
            f'已有结果可复用的 {repeated["n"]} 次，中位 {repeated["p50_ms"]:.2f} 毫秒。'
            '这里复用的是路由选择结果，与主模型的提示词缓存分别统计。')
    if details["verifier_timeouts"]:
        info["adaptive"]["observed"]+=" "+deadline_note(details,groups)
    for control in details["controls"]:
        a=control["arm"]
        base=NAMES[control["baseline"]]
        change="多花" if control["main_difference"]>0 else "少花"
        info[a]["conclusion"]+=(
            f' 与 {base} 对照，新增解出 {control["wins"]} 题，同时漏掉 {control["losses"]} 题。'
            f'主请求{change} ${abs(control["main_difference"])/1e9:.6f}，另计分类费 ${control["router_nano"]/1e9:.6f}。'
            '重新生成引入的差异也会影响这两个数字。')
    timing=details["gh_selector"]
    if timing["n"]:
        info["adaptive"]["observed"]+=(
            f' 0 号机离线重放 {timing["n"]} 次选择，每个前缀独立运行三次原版 JS 并取中位数，'
            f'耗时 P50 为 {timing["p50_ms"]:.2f} 毫秒，P95 为 {timing["p95_ms"]:.2f} 毫秒。'
            '计入校验和 Node 启动，不含等待上一题判分、传输与排队。正式运行未独立计时该调用。')
    probes=details["feedback_cost"]
    if probes:
        ceiling=probes["prior_low_max"]
        start=probes["recorded"]["checked"]
        boundary=min((v for v in probes.values() if v["first_change"] is not None),
                     key=lambda record:record["extra_nano"],default=None)
        same=(f'后续 {start} 次选择均相同' if not ceiling["first_change"]
              else f'第 {ceiling["first_change"]} 次选择开始不同')
        text=(f' 第 43 次反馈缺一笔费用。用此前 Low 单次最高费用 ${ceiling["extra_nano"]/1e9:.9f} '
              f'作为额外费用代入原版 JS，{same}。')
        if boundary:
            text+=(f'所测增量中，首次造成选档差异的最小值是 ${boundary["extra_nano"]/1e9:.6f}，'
                   f'在序列第 {boundary["first_change"]} 次出现。')
        info["adaptive"]["observed"]+=text+'这是费用敏感性检查，未推算实际账单或新的通过率。'
    counter=details["order_replay"]
    if counter:
        u,v=counter["solved"],counter["nano"]
        info["adaptive"]["observed"]+=(
            f' 另用历史固定档重排 {counter["samples"]:,} 次，原版 JS 每题先选档再查对应旧结果。'
            f'通过数中位 {u["median"]:g}/50，第 5 至 95 百分位为 {u["p05"]} 至 {u["p95"]}。'
            f'费用对应为 ${v["median"]/1e9:.5f}，区间 ${v["p05"]/1e9:.5f} 至 ${v["p95"]/1e9:.5f}。'
            f'其中 {counter["medium_meets"]} 次至少达到固定 Medium 的通过数且更省。'
            '这只反映旧样本对顺序的敏感性，未增加真实判分。')
    if len(details["price_levels"])==3:
        summaries=details["price_levels"]
        info["adaptive"]["observed"]+=(" 用同一批排列改变失败代价，三种原生设置的通过数中位分别为"+
              "、".join(f'{k} {s["solved"]["median"]:g} 题' for k,s in summaries.items())+"。")
    z=details["stage_observations"]
    if z["batches"]:
        info["stage"]["observed"]+=(
            f' 对 {z["batches"]} 个工具批次做同一前缀的离线对照，仅改变是否提供由退出码转换的状态行。'
            f'包含 {z["multiple"]} 次多工具返回，{z["nonzero"]} 批有非零退出码。'
            f'严重度改变 {z["severity"]} 次，综合分数改变 {z["score"]} 次，选档改变 {z["different"]} 次，涉及 {z["cases"]} 题。'
            f'保留状态行后有 {z["higher"]} 次选得更高，{z["different"]-z["higher"]} 次更低。仅回放选档。')
    ds=details["direct_stats"]
    if ds["calls"]:
        info["classifier"]["observed"]+=(f' 同前缀复建 {ds["calls"]} 个原版输入，'
            f'原版保留题面和最近 10 条消息，必要时向前补齐工具调用。{ds["over"]} 个窗口超出实验 HTTP 服务的长度上限，其中开局 {ds["openings_over"]}/{ds["openings"]}。'
            f'统一摘要有 {ds["omitted_batches"]} 批只展开末两项，省略 {ds["omitted_calls"]} 项工具细节。'
            '以上只检查传输长度。')
        if w:=ds.get("windows"):
            info["classifier"]["observed"]+=(
                f' 原生窗口有 {w["dropped"]} 次省略较早的消息，{w["extended"]} 次向前补齐工具调用，'
                f'其中 {w["overlap"]} 次同时发生。')
        comparison=ds["comparison"]
        full=comparison["all"]
        if full["n"]:
            first,tools=comparison["opening"],comparison["tools"]
            info["classifier"]["observed"]+=(
                f' 另以同一 Open-Jev 重新判别原生结构化输入。{full["scored"]}/{full["n"]} 个原生窗口能完整放进 4096 Token，'
                f'其中 {full["over_http"]} 个超过旧接口的传输限制。其余 {full["over"]} 个窗口超出模型长度上限，未打分。'
                f'开局 {first["changed"]}/{first["scored"]} 次、工具返回后 {tools["changed"]}/{tools["scored"]} 次选档不同。'
                f'相对摘要，原生输入升档 {full["higher"]} 次，降档 {full["lower"]} 次。'
                '只比较同一前缀的选择，未重新执行解题或判分。')
        if ds["unmeasured"]:info["classifier"]["observed"]+=f'另有 {ds["unmeasured"]} 次未复建长度。'
    for arm,v in details["turn_stats"].items():
        if not v["n"]:continue
        text=(f' 相比只在开局分类，工具返回后额外分类 {v["extra_calls"]} 次。'
              f'{v["different_cases"]} 题中共 {v["different_steps"]} 次主请求偏离开局档位。'
              if v["different_cases"] else f' 工具返回后额外分类 {v["extra_calls"]} 次，所有主请求都保持开局档位。')
        if arm=="catalog":
            text+=(f'额外分类花费 ${v["extra_nano"]/1e9:.6f}，仅指分类请求。'
                   f'结束标记非 stop 的分类 {v["nonstop"]} 次，已解析但未明确思考档 {v["missing_thinking"]} 次。')
        else:
            text+=f'额外的本地 Jev 计算共 {v["extra_compute_us"]/1e6:.1f} 秒。'
        info[arm]["observed"]+=text
    for a,n in details["lite_transport"].items():
        if n:
            info[a]["observed"]+=(f' 另在本机复核 {n} 个请求前缀。在模拟中，真实模型名走 Responses，逻辑档位名走 Chat Completions。核对消息、工具与推理设置，未调用外部模型。')
    for a,m in details["native_inputs"].items():
        if not m["n"]:continue
        scope=(f'原生输入有 {m["scored"]}/{m["n"]} 个开局可重新判别，{m["changed"]} 次选档与实验摘要不同。'
               f'开局选出 {alignment.distribution(m["levels"])}。')
        if a=="complexity":
            text=(f' 另把原始消息列表交给 LiteLLM 原生预路由钩子。{m["calls"]} 次调用中，'
                  f'{m["same_as_opening"]} 次送进分类器的内容与本题开局完全相同。'+scope+
                  f'重放其中能配对的 {m["matched"]} 个请求，与实测档位不同 {m["matched_changes"]} 次。')
        else:
            text=(' 另由 CodeWhale 原版 Rust 直接处理首条用户消息，两组复用同一次两问判别。'
                  f'其中 {m["cutoff"]} 条触发原生 4,000 字符限制。'+scope+
                  f'有 {m["accepted"]} 次达到层级采纳门槛。')
            if a=="saving":text+=f'节费门槛拦截了 {m["gate"]} 次 Strong。'
        info[a]["observed"]+=text+'这里只复核选档，无法推断换用原始输入后的通过率。'
    if details.get("lite_sessions"):
        info["complexity"]["observed"]+=" "+pin_note(details)
    channels=details["vllm_openings"]
    if channels["n"]:
        info["mom"]["observed"]+=(f' 匹配的 {channels["n"]} 个开局得分为 {channels["min_score"]:.3f} 至 '
             f'{channels["max_score"]:.3f}，Medium 与 High 的分界为 0.675，低于 0.4 才会落入本次映射的 Low。')
        info["task"]["observed"]+=(f' 分别保留一个触发条件重跑原版 Go。{channels["n"]} 个开局里，'
             f'仅凭需要工具的概率就有 {channels["tools_alone"]} 个命中 agentic，'
             f'仅用任务标签命中 {channels["task_alone"]} 个，仅用工具使用评分命中 {channels["use_alone"]} 个。'
             f'仅在路由判断中撤去工具声明后，通道变为 {distribution(channels["undeclared"])}。'
             '这项诊断不改变实际工具，也不重新生成解答。')
    prec=details["precedence"]
    if prec["n"]:
        info["alias"]["observed"]+=(f' 两种协议的 {prec["n"]} 次本机检查中，{prec["overridden"]} 次故意让显式档位和别名冲突，'
              '均按显式档位发送。正式执行器已移除模板的默认 High，避免这种覆盖。')
    native=details["pool_stats"]
    p,h=native["table"],native["high_history"]
    if p["n"]:
        info["table"]["observed"]+=(f' 若候选严格限于 Luna，原表重选为 {names(p["strict"])}，'
            f'有 {p["different"]} 题与正式映射不同。另核对固定 High 历史开局，{h["n"]-h["different"]}/{h["n"]} 题选 High。回放只比较选档。')
    native_names=details["awf_identity"]
    if native_names["n"]:
        alias,plain=(native_names[k] for k in ("aliased","same_model"))
        first=(f'两路第 {native_names["first"]} 次选择开始不同。' if native_names["first"] else "两条选档序列一致。")
        info["adaptive"]["observed"]+=(
            f' 用本轮顺序和历史固定档成绩离线回放。三个逻辑名下探索 {alias["tests"]} 次，'
            f'选择 {names(alias["efforts"])}。三个档位同用 Luna 原名时探索 {plain["tests"]} 次，'
            f'选择 {names(plain["efforts"])}。'+first+
            '两路各自只接收自己所选档位的历史结果。此处只检查模型命名是否影响探索。')
    for k,label in (("projected","正式候选池"),("luna","仅 Luna 三档")):
        raw=details["awf_defaults"][k]
        if raw["n"]:
            info["table"]["observed"]+=(
                f' {label}下，保留 PR 正文，停用 Vela 后原版把难度记为 unknown，{raw["difficulty"]}/{raw["n"]} 题选档改变。'
                f'同样不传难度，换成含模板的首条用户消息，{raw["text_labels"]} 题标签改变，'
                f'{raw["text"]} 题档位改变。')
    if details.get("dispatcher"):
        for arm in ("dual","saving"):
            info[arm]["observed"]+=" "+alignment.dispatcher_note(details)
    for arm,cases in details["same_state"].items():
        if cases["requests"]:
            info[arm]["observed"]+=(f' 固定每次判断的原始输入，分别执行两套 Rust 逻辑，{cases["requests"]} 次里有 '
              f'{cases["by_fallback"]} 次因默认回退而选档不同，{cases["by_gate"]} 次因节费门槛而不同。该复核仅解释当次选档。')
    complete=(details["task_count"]==details["graded"]+details["verifier_timeouts"]==550 and
              all(groups.get(a,{}).get("n")==50 for a in ARMS))
    top=interpretation(groups,vs) if complete else dict(title="联调预览，等待全部正式判分",
        text="本地排版核验。各组当前任务不齐，禁止横向比较。",economy="统计表只列已核实部分。",arm="stage",cheapest="stage")
    if complete and not final:
        top["economy"]+=" 真实运行已结束。预览暂缺部分离线复核和下载文件。"
    details={**details,"adaptive_subsets":adaptive_subsets(details,pairs)}
    if final:markdown(dest,details,groups,vs,info,top,seq)
    # Columns in traces are kept compact for local file:// access. Full receipts remain private.
    traces={}
    with (dest/"steps.csv").open(encoding="utf8",newline="") as f:
        for row in csv.DictReader(f):
            def amount(k):return int(row[k]) if row[k] else None
            traces.setdefault(row["arm"],{}).setdefault(row["index"],[]).append(
                [int(row["step"]),int(row["attempt"]),row["effort"],row["reason"],None if int(row["unpriced"]) else int(row["nano"])+int(row["router_nano"]),
                 amount("prompt"),amount("hit"),amount("output"),amount("reasoning"),int(row["tools"]),int(row["latency_us"]),float(row["expired_idle_s"]) if row["expired_idle_s"] else None,int(row["router_nano"]),int(row["http_status"]),
                 row["cache_turn"],amount("previous_prompt"),amount("cache_gap")])
    case_names=json.loads((HERE.parent/"cases.json").read_bytes())
    data=dict(top=top,groups=groups,armlist=ARMS,history=HISTORY,names=NAMES,info=info,
              spending_note=cost_components.gap(details["components"]) if complete else "",
              time_note=judge_time.note(details["judge_time"]),
              alignment=alignment.rows(details,groups),service_note=alignment.service_note(details),
              utility_note=alignment.session_note(details["session_probe"]),
              utility_rows=alignment.session_rows(details["session_probe"]),
              stage_note=stage_session_note(details),overlap_note=paired_outcomes.describe(details["overlap"],NAMES),
              cache_note=cache_turns.describe(details["cache"]),match_note=matching_note(details),impact=sensitivity_note(details,groups),
              deadline_note=deadline_note(details,groups),stats=details,comparisons=comparisons,seq=seq,traces=traces,cases=[x["id"] for x in case_names],
              pairs={a:{p["index"]:{k:p[k] for k in ("solved","calls","nano","unpriced","prompt","output","reasoning","hit","write",
                   "main_calls","router_calls","judge_calls","efforts","required","passed","status","verification")}
                   for p in pairs if p["arm"]==a} for a in (*HISTORY,*ARMS)})
    html=(HERE/"web.html.in").read_text(encoding="utf8")
    for name,key in [("web.css","/*CSS*/"),("web.js","/*JS*/")]:
        html=html.replace(key,(HERE/name).read_text(encoding="utf8"))
    encoded=json.dumps(data,ensure_ascii=False,separators=(",",":"),allow_nan=False).replace("<","\\u003c")
    html=html.replace("/*DATA*/",encoded)
    (dest/"experiments.html").write_text(html,encoding="utf8")

if __name__=="__main__":build("--final" in sys.argv)
