"""Short protocol / input / effort diagnostics shared by both offline reports."""
from .methods import METHODS, NAMES


def distribution(counts):
    return "、".join(f'{counts[level]} 次 {level.title()}' for level in ("low","medium","high")
                    if counts.get(level))


def service_note(details):
    stats=details.get("systemone",{})
    if not stats:return ""
    total=sum(v["n"] for v in stats.values())
    cw=sum(stats[a]["n"] for a in ("dual","saving"))
    diff=sum(v["different"] for v in stats.values())
    direct=details["direct_stats"]["comparison"]["all"]
    users=details["native_inputs"]
    count=direct["scored"]+sum(v["scored"] for v in users.values())
    inputs=direct["changed"]+sum(v["changed"] for v in users.values())
    return (f'保持判别输入和当时的模型分数不变，改走 Open-Jev 官方 HTTP 服务，'
            f'{total:,} 次回放里选档改变 {diff:,} 次。CodeWhale 的 {cw:,} 份旧回执缺少模型名与用量，'
            '新接口返回的完整回执全部通过上游校验。'
            f'另对照 {count} 次原生输入，{inputs} 次选档与正式摘要不同。用相同原生输入和分数走 HTTP 时，'
            '全部保持本地选档。两个对照都没有重新调用求解模型。')


def dispatcher_note(d):
    r=d.get("dispatcher")
    if not r:return ""
    return (f'原版分派器复核了 {r["n"]:,} 份双问答案。{r["qualified"]} 份思考建议单独达到门槛，'
            f'其中 {r["qualified"]-r["used"]} 份随低置信度的层级建议一起被舍弃，最终采纳 {r["used"]} 份。'
            '只给 Luna 增加档位别名，原版仍找不到快慢模型对。')


def rows(d,groups):
    """Each item compares a single boundary. A missing offline run is never a zero."""
    if not all(groups.get(a,{}).get("n")==50 for a in METHODS):return []
    v=d["vllm_openings"]
    s=d["stage_observations"]
    first=d["native_inputs"]
    p=d["pool_stats"]["table"]
    t=d["turn_stats"]["catalog"]
    z=d["precedence"]
    a=d["awf_controller"]
    full=d["direct_stats"]["comparison"]["all"]
    held=d["same_state"]
    obs=d["behavior"]
    def total(k):return sum(held[x][k] for x in ("dual","saving"))
    def original(name):
        h=first[name]
        if not h["n"]:return "原生用户输入的复核仍在进行。"
        return (f'直接用首条用户消息后，{h["scored"]} 个开局有 {h["changed"]} 个选档改变，'
                f'最终选出 {distribution(h["levels"])}。')
    def item(arm,aspect,finding,file):
        return dict(arm=arm,name=NAMES[arm],project=METHODS[arm]["project"],
                    aspect=aspect,finding=finding,file=file)
    direct=(f'原生窗口能放进 4,096 Token 的有 {full["scored"]}/{full["n"]} 个，'
            f'其中 {full["changed"]} 个选档改变。其余 {full["over"]} 个超长，未打分。' if full["n"] else
            f'{d["direct_stats"]["over"]} 个窗口超过正式服务的请求大小限制。原生输入的判别仍在进行。')
    hook=first["complexity"]
    if hook["n"]:
        lite=(f'原生钩子有 {hook["same_as_opening"]}/{hook["calls"]} 次看到与开局相同的分类文本。'
              f'开局选出 {distribution(hook["levels"])}。'
              f'能逐步匹配的 {hook["matched"]} 次中，{hook["matched_changes"]} 次选档改变。')
    else:
        lite=original("complexity")
    pins=d.get("lite_sessions",{})
    if pins:
        lite+=(f' 传入会话 ID 并启用 user_turn 后，分类从 {pins["every"]} 次降为 {pins["turn"]} 次，'
               '与逐请求处理原生输入时同档。')
    controller=(f'原版按基础模型名去重。同名三档从 Medium 起步时探索 {a["model_ranked"]["tests"]} 次，'
                f'选择 {distribution(a["model_ranked"])}。无起始档时选择 {distribution(a["model_cold"])}。'
                if a else "按历史反馈检查基础模型名相同时能否探索其他档。")
    return [
        item("mom","只看原版加权分数，是否会用 Low？",
             f'首轮得分 {v["min_score"]:.3f} 至 {v["max_score"]:.3f}，Low 分界为 0.4。'
             f'实际选择 {distribution(obs["mom"]["opening"])}。',"vllm_routes.csv"),
        item("task","单独保留工具需求，是否足以触发高档？",
             f'{v["tools_alone"]}/{v["n"]} 题仅凭工具需求就触发工具通道。'
             f'实测 {groups["task"]["high"]:,}/{groups["task"]["main_calls"]:,} 次主请求走 High。',"vllm_routes.csv"),
        item("classifier","有界摘要换成上游原生消息窗口",direct,"direct_contrast.csv"),
        item("stage","工具输出增加可识别的退出状态",
             f'{s["batches"]} 个工具批次中，{s["severity"]} 个改变错误严重度，'
             f'{s["different"]} 个改变档位，涉及 {s["cases"]} 题。',"stage_observations.csv"),
        item("dual","原版 Rust 直接读取首条用户消息",
             original("dual")+(dispatcher_note(d) or f'正式双问有 {held["dual"]["by_fallback"]} 次因默认回退与节费设置选档不同。'),"native_inputs.csv"),
        item("catalog","每批工具后再调用一次清单分类",
             f'开局后多调用 {t["extra_calls"]} 次，另花 ${t["extra_nano"]/1e9:.7f}，'
             f'共 {t["different_steps"]} 次偏离开局档。这里只统计分类费。',"turns.csv"),
        item("saving","相同判别结果下切换节费开关",
             f'{total("requests"):,} 次配对中，默认回退造成 {total("by_fallback")} 次差异，'
             f'75% 门槛造成 {total("by_gate")} 次。'+original("saving"),"same_state.csv"),
        item("complexity","原始消息及工具轮是否触发重复分类",lite,"lite_sessions.csv" if pins else "native_inputs.csv"),
        item("alias","别名与显式档位冲突时谁优先？",
             f'{z["n"]} 次原生出站检查中，{z["overridden"]} 次故意冲突，显式档位优先。'
             '实测已移除会覆盖别名的默认值。',"lite_precedence.csv"),
        item("table","只给原表提供 Luna 的三个档位",
             f'实测按原表中可映射的 OpenAI 项选出 {distribution(p["actual"])}。'
             f'候选严格限于 Luna 时选出 {distribution(p["strict"])}。',"offers.csv"),
        item("adaptive","原表排序后，同名模型能否探索不同档？",controller,"awf_controller.csv"),
    ]

def session_note(probes):
    if not probes:return ""
    a,b=probes["session"],probes["alias"]
    def total(key):return sum(s[key] for s in probes.values())
    rejected=sum(s["admission"].get("unparsed_command",0) for s in probes.values())
    return (f'在 Session Policy 的 {a["batches"]} 个工具批次和 LiteLLM 别名组的 {b["batches"]} 个批次中，'
            f'只恢复上游的任务价值与换档门槛，分别有 {a["effects"]["value_margin"]["higher"]} 次和 '
            f'{b["effects"]["value_margin"]["higher"]} 次会选更高档。同一 Luna 的 {total("candidates"):,} 个候选动作'
            '在原效用函数中均未产生跨模型缓存重写费、换模型摩擦或回切惩罚。'
            f'加上 Effort Ladder，三组共 {total("tools"):,} 条工具返回。原文解析器读到 '
            f'{total("parsed_pass")} 条通过和 {total("parsed_fail")} 条失败摘要，'
            f'其中 {rejected} 条未通过单条命令解析。最终只有 {total("accepted_fail")} 条失败、'
            f'{total("accepted_pass")} 条通过被采纳。测试通过后的降档规则没有触发。')


def session_rows(probes):
    if not probes:return []
    out=[]
    for key,label in (("value_margin","任务价值与换档门槛"),("prior","三档成功率先验"),
                      ("tariff","按 Token 单价与默认长度估算"),("no_pace","去掉测试通过后的提速信号"),
                      ("joint","同时改变以上四项")):
        row=[label]
        for arm in ("session","alias"):
            v=probes[arm]["effects"][key]
            row.extend((v["higher"],v["changed"]-v["higher"],v["tasks"]))
        out.append(row)
    return out
