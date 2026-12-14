"""Compose chronological chapters around the existing Step06 and RouteFM cards."""
from html import escape
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
EV = json.loads((HERE / 'evidence.json').read_bytes())
NANO = 1_000_000_000


def money(nano):
    return f'${nano / NANO:.6f}'


def mix(values):
    return ' / '.join(map(str, values))


def delta(value, reference):
    return f'{value / reference - 1:+.2%}' if value != reference else '0.00%'


def old_rows(table, data, labels, base='medium'):
    ref = data[base][-1]
    head = ['策略', '低 / 中 / 高 · 状态', '加权通过率', '平均续跑费', '比中档']
    lines = []
    for k, label in labels:
        counts, rate, cost = data[k]
        lines.append([label, mix(counts), f'{rate:.2%}', f'${cost:.6f}', '基线' if k == base else delta(cost, ref)])
    return table([head, *lines])


def whole(table, data, labels):
    head = ['策略', '通过', '低 / 中 / 高 · 请求', '路径总费', '比中档']
    lines = []
    for k, label in labels:
        r = data[k]
        lines.append([label, f"{r['solved']}/{r['n']}", mix(r['mix']), money(r['nano']),
                      '基线' if k == 'medium' else delta(r['nano'], data['medium']['nano'])])
    return table([head, *lines])


def totals(tasks, i):
    runs = [t['arms'][i] for t in tasks]
    passed = sum(r['passed'] for r in runs)
    amount = sum(r['nano'] for r in runs)
    levels = [sum(r['mix'][j] for r in runs) for j in range(3)]
    return passed, amount, levels


def paired(table, study, route_test):
    batch = EV[study]
    tasks = batch['tasks']
    names = ['固定 Medium', 'V3', 'V4+' if study == 'repeat' else 'V4']
    rows = [['策略', '通过', '通过率', '低 / 中 / 高 · 请求', '总费用', '比中档', '每解一题']]
    base = totals(tasks, 0)[1]
    for i, name in enumerate(names):
        ok, amount, counts = totals(tasks, i)
        rows.append([name, f'{ok}/{len(tasks)}', f'{ok/len(tasks):.1%}', mix(counts), money(amount),
                     delta(amount, base) if i else '基线', money(amount/ok)])
    assert sum(totals(tasks,i)[1] for i in range(3)) + batch['extra'] == batch['charge']
    assert sum(sum(totals(tasks,i)[2]) for i in range(3)) == batch['requests']
    details = [['题号', *[label + ' · USD' for label in names], 'V3 比中档', '首次改动档位']]
    levels = {'low':'低', 'medium':'中', 'high':'高'}
    for task in tasks:
        path = task['arms']
        detail = [task['issue']]
        detail += [('通过 ' if r['passed'] else '未过 ') + money(r['nano']) for r in path]
        detail += [delta(path[1]['nano'],path[0]['nano']), mix([levels[r['first']] for r in path])]
        details.append(detail)
    special = 'sphinx-doc__sphinx-11445' if study == 'repeat' else 'sympy__sympy-21612'
    short = {'pilot':'SymPy 21612', 'repeat':'Sphinx 11445'}[study]
    options = ''.join(f'<option value="omit-{i}">排除 {escape(t["issue"])}</option>'
                      for i,t in enumerate(tasks) if t['issue']!=special)
    omitted = next(i for i,t in enumerate(tasks) if t['issue']==special)
    values = [[t['issue'] in route_test, *[[a['passed'], a['nano']] for a in t['arms']]] for t in tasks]
    block = f"""
<details class="matrix" id="pairs-{study}">
<summary>逐题核对　{len(tasks)} 题 · 查看分歧和单题影响</summary>
<p>首次改动档位依次为中档基线、V3、{names[2]}。浅黄色表示三组判分有差异。统计只计算可见题目。<a href="#cases" data-shared>查看 RouteFM 的重合题 →</a></p>
<label class="scope">核对范围 <select>
<option value="all">全部 {len(tasks)} 题</option>
<option value="omit-{omitted}">排除 {short}</option>
<option value="diff">三组判分有差异</option>
<option value="common">三组都通过</option>
<option value="shared">与 RouteFM 测试集同题</option>{options}</select></label>
<output aria-live="polite"></output>
{table(details)}
<script type="application/json">{json.dumps([names,values],ensure_ascii=False)}</script>
</details>"""
    note = (f'<p class="ledger">三组 {batch["requests"]} 次正式请求合计 ${(batch["charge"]-batch["extra"])/NANO:.9f}，'
            f'另计未纳入配对的调用 ${batch["extra"]/NANO:.9f}，本轮合计 ${batch["charge"]/NANO:.9f}。</p>')
    return table(rows) + block + note


def review(parts, table, episodes):
    assert len(parts) == 15
    # Retain every original fragment even though navigation follows a new reading order.
    cards = {f'e{i}': p[1:] for i,p in enumerate(parts,1)}
    def add(key, *record):
        assert key not in cards and len(record) == 7
        cards[key] = record

    add('jev-head', '分支判分能教会 Jev 选档吗？', 'Open-Jev 2B · 历史分支回放',
        '从同一段对话和工作区出发，看一次选档能否降低此后全部模型费用。只算当步费用，可能漏掉后续返工。',
        '用 18 道开发题的 44 个状态、56 轮三档对照，补充可见报错、修改和历史失败。冻结 INT8 权重与适配器，只训练原生打分头。另留 4 题、7 个状态、10 轮。每轮仅下一步换档，之后固定中档，先在状态内平均，再按题等权。',
        old_rows(table, EV['head'], [('low','固定 Low'),('medium','固定 Medium'),('high','固定 High'),
                                    ('stock','原版 Jev'),('tuned','微调 Jev')]),
        '留出组 30 条分支全部通过，两个版本的 Jev 都在 7 个状态选中档。补充的 xarray 6461 第 8 步只有高档通过，两版仍选中档。样本中能区分成功与失败的决策太少。',
        'jev-effort/PLAN.md · run_1/final_info.json · run_1/states.json')

    lite = EV['lite']
    lines = [['方案', '依据', '加权通过率', '平均续跑费', '比中档']]
    methods = [('medium','固定 Medium','固定档位'),('Semantic','Semantic','题意与样例的向量相似度'),
               ('Complexity','Complexity','复杂度启发式'),('Quality','Quality','关键词与质量等级'),
               ('Switchyard','Switchyard','执行阶段'),('Adaptive','Adaptive','历史对话反馈与抽样'),
               ('Complexity-v2','补充 · Complexity v2','预训练分类器'),('Jev','补充 · Jev','已有打分头')]
    for k,label,source in methods:
        rate,cost = lite[k]
        lines.append([label,source,f'{rate:.2%}',f'${cost:.6f}','基线' if k=='medium' else delta(cost,lite['medium'][1])])
    add('lite', '五种 LiteLLM 方案中，哪些信号值得保留？', '单步回放 · 27 题',
        '扩大到与上轮 Jev 不重合的任务，比较语义、复杂度、质量等级、执行阶段和历史反馈。',
        '将开源路由方案映射到同一个模型的三个推理档位。49 个状态、73 轮、219 条历史分支。测试期间不更新 Adaptive，随机策略取 256 个种子均值。最后两行是补充对照。',
        table(lines,4),
        '五个主方案都没能在保持解决率的同时降费。Switchyard 持平但贵 1.59%。Adaptive 的历史正反馈会被原题中的致谢触发。后续 Jev 因而借用阶段信息和更新机制，用官方判分及费用作反馈。补充配置不到 0.2% 的平均节省仍需复验。',
        'router-five/PLAN.md · summary.csv · feedback.json')

    add('jev-phase', '把执行阶段和真实回报交给 Jev，选择会改变吗？', '历史回放 · 38 题开发，12 题留出',
        '检验阶段信息能否帮助识别值得升档的状态，同时避免把对话中的感谢当成修复成功。',
        '沿用前面两轮的 50 道历史题，重新划分开发与留出。把阶段、近期命令、改动和失败写入摘要，按判分和剩余费用更新 Jev 自带的共享打分头。仅由 Jev 选择最高分档位。表中是已分析过的 12 题、22 个状态、32 轮。',
        old_rows(table, EV['validation'], [('medium','固定 Medium'),('plain','不加阶段'),('original_staged','原版头＋阶段'),
                 ('staged','完整摘要'),('brief','短摘要'),('no_cost','完整摘要，去掉费用项')]),
        '完整摘要在 22 个状态中仍有 21 次选中档，费用高 1.66%。单步回放把后续都固定为中档，无法观察连续选择是否会改变解题路径。因此再用新题从第一步跑到提交。',
        'jev-stage/PLAN.md · replay/validation.json')

    j = EV['jev']
    add('jev-live', '让 Jev 从开局选到提交，能多修几题？', '旧执行器 · 36 题实跑',
        '观察连续选档后真实工具动作、缓存与判分的变化。这一批和 Step06 的执行效率研究同时进行。',
        '各组从同一前缀出发，选档相同时共用调用，第一次分歧后独立续跑。完整摘要保留具体修改与报错，短摘要侧重阶段、检查和计数。均冻结参数。表中各组都计完整路径费，共享请求在实际账单中只付一次。',
        whole(table, j['frozen'], [('medium','固定 Medium'),('staged','完整摘要'),('brief','短摘要')]),
        '完整摘要多解 1 题，但贵 13.03%。唯一多解的是 Sphinx 9658，第 2 步改选高档。完整摘要总共只选了 1 次低档。接下来用另一批题分离反馈更新本身的影响。',
        'jev-stage/LIVE_PLAN.md · live/tasks.csv · live/summary.json')

    add('jev-feedback', '题后反馈会让 Jev 一直选中档吗？', '旧执行器 · 逐题更新，完成 12 / 24 题',
        '比较同一摘要在冻结和逐题更新时的不同表现。题目顺序固定，每题结束并完成判分后，反馈才对下一题生效。',
        '只用各自实际走过的路径、最终判分和逐步剩余费用更新。旧汇总停在第 9 题，本次从 12 份完整轨迹重新核对模型打分、回执、判分和连续权重。未运行的题不记失败。各行按完整路径计费，共享费用不能相加。',
        whole(table, j['online'], [('medium','固定 Medium'),('static_staged','完整摘要 · 冻结'),
              ('staged','完整摘要 · 更新'),('static_brief','短摘要 · 冻结'),('brief','短摘要 · 更新')]),
        f'前 9 题完整摘要更新版的 135 次请求全为中档。补齐后 176 次中有 12 次高档，仍无低档。更新与冻结在 {j["changed"]["staged"]} 题上走了不同路径，均通过 7 题。更新版比冻结版贵 3.30%，比中档贵 25.67%。短摘要更新版全程中档。这是阶段性结果。',
        'jev-stage/AFTER_TASK.md · follow/trials/* · live/ledger · online_trial.replay')

    add('s1-check', '外部路由给出的档位和网关发出的一致吗？', '独立复核 · Step06 4474124',
        '通用接口通过后，还需用真实的 System1Router 权重检查每次决策、工具证据、档位和计费。两项验收复用同一批请求前缀。',
        '对照 23c2113 与 4474124。框架侧修复四类问题，路由侧重新跑反例和双账本检查。历史计量和模拟发送分开核验。',
        table([['复核对象','覆盖范围','结果'],['历史 P2 计量','339 次请求 · 3,592,527 Token','$0.143276590，逐笔相符'],
               ['模拟上游','固定中档＋五种输入 · 174 个会话','2,034 / 2,034 匹配'],
               ['异常场景','费用与档位、过期证据、逐工具归因、反馈去重','4 项通过']]),
        '可以在同一官方执行循环里比较按题选档和逐请求选档。这些调用使用模拟响应，没有生成新的解决率。命令缺失提示后紧跟标点的识别仍有边界情况，本批回放没有触发。',
        'system1-effort/reports/bridge_recheck.md · bridge_wire_4474124.json · bridge_history_4474124.json')

    freq = EV['router']['frequency']
    freq_table = [['重选时机','低 / 中 / 高 · 请求','题内换档']]
    for key,label in [('task','开局选一次'),('stage','阶段变化时'),('step','每次请求前'),('recorded','原轨迹实际执行')]:
        freq_table.append([label,mix(freq[key][:3]),f'{freq[key][3]} / 310'])
    add('s1-frequency', '同一个分类器，多久重选一次？', 'System1Router · 29 题回放',
        '先固定输入，再检查决策频率能否改变对中高档的偏好。',
        '冻结 System1Router-effort 的 Ettin 32M，在 CPU 上读取官方 P2 的 339 个历史前缀。开局只有题面，后续读取题面与可见历史。表中按每次请求采用的档位计数，跨题不计切换。',
        table(freq_table),
        '29 次开局有 22 次选中档、7 次选高档。即使每步重选也没有一次低档。于是保持权重和决策时机不变，只改变送入分类器的文字。',
        'system1-effort/reports/decisions.csv · decisions.md')
    variants = [['输入','低 / 中 / 高 · 请求','低档占比','题内换档','首次触及提交文件时选低档']]
    for i,label in enumerate(['原题与历史','子任务','上一批工具与返回','阶段、修改与异常','题意、子任务与反馈']):
        d = EV['router']['inputs'][f'v{i+1}']
        variants.append([f'V{i+1}　{label}',mix(d[:3]),f'{d[0]/339:.1%}',d[3],f'{EV["router"]["first_file_low"][i]} / 29'])
    add('s1-inputs', '看题面、工具还是阶段，低档用在哪里？', '同一批 339 个前缀 × 5 种输入',
        '希望在观察和搜索时减少推理，同时避免在开始修改时过早降档。',
        '同一批 P2 轨迹上完成 1,695 次分类。开局均读原题，之后才区分输入。最后一列在预测结束后，通过原补丁路径定位首次触及提交文件的请求。未来修改从未用于选档。',
        table(variants,2),
        'V3 有 64 次低档，其中 61 次对应观察或提交，首次触及提交文件时仅 1 次低档。V4 的低档更多，但有 62 次不同请求被压缩为同一份探索状态，全部选低档。选这两组实跑，检验能否真正省钱。',
        'system1-effort/reports/inputs.csv · inputs_checks.md')

    route_test = {r['task'] for r in episodes if r['split']=='test'}
    route_profile = {r['task'] for r in episodes if r['split']=='profile'}
    all_ids = {t['issue'] for k in ('pilot','repeat') for t in EV[k]['tasks']}
    overlap = EV['overlap']
    assert len(all_ids) == 26 and len(all_ids & route_test)==overlap['test']
    assert len(all_ids & route_profile)==overlap['profile'] and not route_test & route_profile

    add('s1-pilot', '同样通过 8 题，V3 的节省来自哪里？', 'System1Router · 9 题 × 3 组实跑',
        '验证分类器接管真实模型请求后，能否在维持解决率的同时减少整题费用。',
        '选 9 道不同于回放集的题。固定 Medium、V3 和原 V4 在相同镜像、模板与预算下独立求解。每题每组单独使用缓存键，项目内轮换运行次序。下表包含正常失败的费用。',
        paired(table,'pilot',route_test),
        'V3 与中档解出相同的 8 题，总费用低 16.69%。净节省的 89.62% 来自双方都没通过的 SymPy 21612。只看共同通过的 8 题，节省 2.23%。原 V4 少解 2 题，9 次首次改动中 7 次为低档。由此保留 V3，并为 V4 补充改动前的信息。',
        'system1-effort/reports/pilot9.json · pilot9_episodes.csv · beb8722')

    tasks = EV['repeat']['tasks']
    keep = [t for t in tasks if not t['issue'].endswith('-11445')]
    common = [t for t in tasks if all(a['passed'] for a in t['arms'])]
    check = [['比较范围','固定中档','V3','V3 费用变化','V4+ 费用变化']]
    for label,items in [('排除 Sphinx 11445',keep),('仅三组均通过',common)]:
        b,x,y = [totals(items,i) for i in range(3)]
        check.append([label,f'{b[0]}/{len(items)}',f'{x[0]}/{len(items)}',delta(x[1],b[1]),delta(y[1],b[1])])
    joint = EV['pilot']['tasks'] + tasks
    jb, jv = [totals(joint, i) for i in (0,1)]
    context = (f'<p class="ledger">两轮中档和 V3 的配置相同。合看 {len(joint)} 道题，中档通过 {jb[0]} 题，'
               f'V3 通过 {jv[0]} 题，合计费用变化 {delta(jv[1],jb[1])}。首轮用于筛选方案，独立复测只看新增的 17 题。'
               'V4 与 V4+ 的输入已改变，分开报告。</p>')
    add('s1-repeat', '扩大样本后，V3 还能在不丢题的情况下省钱吗？', 'System1Router · 17 题实跑',
        '首轮节省集中在一题。保持 V3 不变，另将 V4 改为 V4+，在首次改动前增加题面首尾、近期命令、可见输出和最近失败。改动后恢复原输入。求解模型仍使用相同的 P2。',
        '预选 18 题，与首轮 9 题及回放 29 题没有交集。Astropy、SymPy 各 6 题，Sphinx 5 题完成三组。Sphinx 10673 的 V4+ 通过，中档因费用预占中断，V3 未启动，三组均排除该题。另两题保留已完成的独立提交，重新从干净会话补齐中档。',
        paired(table,'repeat',route_test)+table(check)+context,
        '两种动态策略都少解了 Sphinx 11445 和 11510。11445 上中档用 27 次请求通过，V3 用 8 次但没修好。排除它后 V3 反而贵 8.52%。含失败分摊后，V3 每解一题贵 18.85%。每题只保留一次完整结果，不能由此认定总体差异的大小。',
        'system1-effort/reports/expand18.json · expand18_episodes.csv · expand18_sensitivity.json · 237b3f0')

    replay = EV['replay']
    after = EV['after']
    excess = (after['s1_v4p']-after['fixed_medium']) / (totals(tasks,2)[1]-totals(tasks,0)[1])
    add('s1-preedit', '改动前补足信息，V4+ 还会过早降档吗？', '同前缀回放 · 真实费用分段',
        '判断输入改动是否影响了选档，并定位额外费用主要出现在什么时候。',
        '让两个版本读取同一份固定中档历史，先预测，再核对随后发生的工作区变化。下表两行有重叠，后一行按结果定位。原 V4 本轮没有独立实跑，不能从回放估计它的通过率。',
        table([['固定中档历史','原 V4 · 低 / 中 / 高','V4+ · 低 / 中 / 高'],
               *[[label,*map(mix,replay[k])] for label,k in [('改动前的 85 次请求','pre_edit'),('首次改动的 17 次请求','first_change')]]]),
        f'首次改动时选低档从 9 次降为 0 次。实跑中 V4+ 在首次改动后花了 {money(after["s1_v4p"])}，中档为 {money(after["fixed_medium"])}，相差约占总额外费用的 {excess:.1%}。分段只描述各自轨迹，无法把差异归因于某次选择。',
        'system1-effort/reports/expand18_replay.json · expand18_sensitivity.json')

    return chapters(cards, overlap, sorted(all_ids & route_test))


def chapters(cards, overlap, shared):
    groups = [
        ('single', '早期单步选档', '12.12 — 12.13', '历史分支',
         '固定工作区和消息前缀，只调整下一步推理档位。先问能否学到差异，再比较可用的输入信号。',
         ['jev-head', 'lite']),
        ('execution', '执行效率', '12.13', 'Step06',
         '另一条路线直接研究执行器。即使不更换档位，减少重复搜索和收尾动作，能省下多少费用？',
         ['e1','e2','e3','e4']),
        ('feedback', '阶段与真实反馈', '12.13', 'Jev',
         '与执行器研究并行。沿用<a href="#lite">五种方案的观察</a>，用 Switchyard 的阶段识别思路组织输入，借鉴 Adaptive 的反馈机制。选档仍由 Jev 单独完成。',
         ['jev-phase','jev-live','jev-feedback']),
        ('framework', '提示词与执行框架', '12.13', 'Step06',
         '先确定提示词与执行循环，再核对外部路由的档位、进度和费用。这一步为新实验提供共同基线。前面的 Jev 实跑使用旧执行器，结果只在各自组内比较。',
         ['e5','e6','e7','e8']),
        ('request', '逐请求选档', '12.13 晚', 'System1Router',
         '直接使用预训练分类器，复用前面<a href="#e7">两轮官方 P2</a> 的 29 道题做离线筛选。先改变重选时机，再改变输入，最后在不同题目上实跑。',
         ['s1-frequency','s1-inputs','s1-check','s1-pilot']),
        ('task', '按题选档与网关', '12.13 晚 — 12.14', 'RouteFM',
         '与 <a href="#s1-repeat">System1Router 的复测</a>同期，RouteFM 从另一端切入。它在开局为整题选择档位，先检验历史画像，再核验网关和多轮执行。',
         ['e9','e10','e11']),
        ('replication', '两条路线的扩样复核', '12.13 晚 — 12.14', '并行复测',
         '逐请求路线保留 V3、修订 V4，检验新增题上的节费。按题路线冻结开局预测，在固定测试集上改变画像规模。两边都与自己的固定中档配对。',
         ['s1-repeat','s1-preedit','e12','e13','e14','e15']),
    ]
    ordered = [k for *_, ids in groups for k in ids]
    assert len(ordered)==len(set(ordered))==len(cards) and set(ordered)==set(cards)
    toc, body, jumps = [], [], []
    index = 0
    for g,(anchor,title,date,project,intro,ids) in enumerate(groups,1):
        title_line = f'{g:02d}　{title}'
        jumps.append(f'<a href="#{anchor}">{title_line}</a>')
        toc.append(f'<h4><a href="#{anchor}">{title_line}</a></h4>')
        body.append(f'<div class="chapter" id="{anchor}"><small>{date}　 /　{project}</small>'
                    f'<h2>{title_line}</h2><p>{intro}</p></div>')
        for key in ids:
            index += 1
            title, mode, why, how, result, conclusion, src = cards[key]
            toc.append(f'<a href="#{key}">{index:02d}　{title}</a>')
            if key in ('s1-repeat','e12'):
                route, question = (('System1Router', '从 9 题到 17 道完整对照') if key=='s1-repeat'
                                   else ('RouteFM', '从 30 题回放到 100 题画像、50 题检验'))
                body.append(f'<div class="route-name">{route}　<span>{question}</span></div>')
            body.append(f'<article id="{key}"><small>实验 {index:02d}　 /　{mode}</small><h3>{title}</h3>'
                        f'<p><b>目的</b>　{why}</p><p><b>做法</b>　{how}</p>{result}'
                        f'<aside><b>结论</b>　{conclusion}</aside><footer>数据来源　{src}</footer></article>')
            if key=='s1-pilot':
                body.append('<p class="next">沿逐请求路线继续读　<a href="#s1-repeat">查看 V3 与 V4+ 复测 →</a></p>')
            elif key=='e11':
                body.append('<p class="next">沿按题路线继续读　<a href="#e12">查看 RouteFM 扩样 →</a></p>')

    # Dates refer to archived reports / commits, not inferred dependencies.
    overview = f"""
<article class="guide"><small>阅读说明　 /　{index} 项实验与复核 · {len(groups)} 个章节</small>
<h3>两条选档路线怎样展开？</h3>
<p>早期 Jev 研究了从分支结果学习选档。同期 Step06 先优化执行器，随后确定官方 P2 基线。进入统一框架后，两个实验分别研究每步重选和开局选一次。</p>
<div class="tracks" aria-label="并行研究时间线">
<div><strong>System1Router</strong><a href="#s1-inputs"><time>12.13　21:58</time>五种输入回放</a>
<a href="#s1-pilot"><time>12.13　23:05</time>9 题实跑</a><a href="#s1-repeat"><time>12.14　00:57</time>17 题复测</a></div>
<div><strong>RouteFM</strong><a href="#e9"><time>12.13　23:31</time>30 题回放</a>
<a href="#e13"><time>12.14　01:32</time>冻结开局预测</a><a href="#e14"><time>12.14　02:04</time>50 题独立测试</a></div>
</div>
<p class="ledger">北京时间，按实验记录的提交时间标注。两条路线并行，点击节点可直接跳到对应实验。</p>
<details class="scope-note"><summary>比较口径与题号重合　·　两条路线有 {len(shared)} 道相同测试题</summary>
<p>System1Router 两轮保留 26 道不同题，与 RouteFM 的 100 道画像题重合 {overlap["profile"]} 道，与 50 道测试题重合 {len(shared)} 道，也与早期 Jev 的两批实跑重合 {overlap["jev_system"]} 道。RouteFM 自身的画像题与测试题没有交集。</p>
<p>两边测试题号相同的有 {escape("、".join(shared))}。同题也分别生成、判分，不能将结果当成独立重复，或跨表合计费用。<a href="#cases" data-shared>在 RouteFM 表里查看这 {len(shared)} 题 →</a></p>
<p>System1Router 与 RouteFM 正式扩样均采用 SWE-bench Verified、mini-SWE-agent 2.4.6、P2、gpt-6-luna 与官方判分。单次求解最多 30 次请求、1,800 秒、$0.10，单次输出上限 16,384 Token。每题每组保留一次结果。</p>
<p>表中金额为按各轮价表估算的美元模型费，包含未解出题目的已知费用。每解一题成本等于总费用除以通过数。历史回放不增加模型费用，单步回放按题等权。新网关探测单列，旧执行器与新版结果分开解释。</p>
<p>并行研究的来源路径从各自项目根目录起算。随报告保留的脱敏数据见 research/routefm-150/parallel/evidence.json。</p></details>
<button onclick="window.print()">打印 / 存为 PDF</button></article>"""
    quick = ('<a class="quick" href="#top">↑ 概览</a><a class="quick" href="#jev-feedback">Jev 反馈</a>'
             '<a class="quick" href="#s1-repeat">逐步复测</a><a class="quick" href="#e13">画像扩样</a>'
             '<a class="quick" href="#e14">独立对比</a><a class="quick" href="#cases">逐题明细</a>')
    mobile = '<details class="chapters"><summary>按章节浏览</summary>'+''.join(jumps)+'</details>'
    return dict(toc=quick+mobile+''.join(toc), body=overview+''.join(body), count=index, shared=shared,
                css=(HERE/'review.css').read_text(encoding='utf8'),
                script=(HERE/'review.js').read_text(encoding='utf8'))
