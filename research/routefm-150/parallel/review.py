"""Group independent experiments by intervention and decision unit."""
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


def review(parts, table, episodes, md):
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
        '选取与 Jev 初测不重合的任务，比较语义、复杂度、质量等级、执行阶段和历史反馈。',
        '将开源路由方案映射到同一个模型的三个推理档位。49 个状态、73 轮、219 条历史分支。测试期间不更新 Adaptive，随机策略取 256 个种子均值。最后两行是补充对照。',
        table(lines,4),
        '五个主方案都没能在保持解决率的同时降费。Switchyard 持平但贵 1.59%。Adaptive 的历史正反馈会被原题中的致谢触发。后续 Jev 因而借用阶段信息和更新机制，用官方判分及费用作反馈。补充配置不到 0.2% 的平均节省仍需复验。',
        'router-five/PLAN.md · summary.csv · feedback.json')

    add('jev-phase', '把执行阶段和真实回报交给 Jev，选择会改变吗？', '历史回放 · 38 题开发，12 题留出',
        '检验阶段信息能否帮助识别值得升档的状态，同时避免把对话中的感谢当成修复成功。',
        '沿用此前收集的 50 道历史题，重新划分开发与留出。把阶段、近期命令、改动和失败写入摘要，按判分和剩余费用更新 Jev 自带的共享打分头。仅由 Jev 选择最高分档位。表中是已分析过的 12 题、22 个状态、32 轮。',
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

    from runpy import run_path
    from csv import DictReader
    def rows(path):
        return list(DictReader(path.read_text(encoding='utf-8-sig').splitlines()))
    run_path(str(HERE/'fixed.py'))['append_studies'](cards,table,rows,md,episodes)
    return chapters(cards, overlap, sorted(all_ids & route_test))


def chapters(cards, overlap, shared):
    # Codes describe research questions. Stable HTML ids keep existing links working.
    themes = {
        'A': ('先看选档空间', '固定整题与只改一步，能获得的收益不同。'),
        'B': ('四条独立的路由路线', '每条路线只和本轮基线比较。可直接打开任意一条。'),
        'C': ('执行成本与实验环境', '分别看输入、工具往返、提示词和请求链路。'),
    }
    groups = [
        ('A1','fixed','整题固定档','不同档位能解决哪些不同的题？',
         '30 题中 Medium 通过 18 题，High 通过 19 题。事后逐题选对最多通过 20 题。',
         '先看 9 题小样本，再看 30 题扩样，最后估算开局选档和失败重跑的成本。两批共 117 条轨迹进入 <a href="#e12">RouteFM 画像</a>。',['fixed-nine','fixed-thirty','fixed-choice']),
        ('A2','single','单步选档','只换下一步，能省多少钱？',
         '五种主要方案都没能在保持解决率时降费。事后最优的节省不能当作实跑收益。',
         '从相同工作区和消息前缀出发，比较 27 题上的候选信号，再估计已采集分支的上限。费用只含从该状态开始的续跑。',['lite','branch-ceiling']),
        ('B1','progress','规则路由','靠报错和执行进展，何时该切档？',
         'v2 在 12 题上切换 20 次，和 Medium 解出相同的 8 题，费用高约 13%。',
         '十题实跑发现误判风险，回放原始请求检查规则，再分别用 6 题和 12 题验证两版进展策略。各轮预算和题目不同。',['router-ten','router-replay','progress-first','progress-v2']),
        ('B2','feedback','Open-Jev','题后反馈能改善后续选档吗？',
         '12 题中，更新版和冻结版都通过 7 题。更新版比冻结版贵 3.30%。',
         '先用历史分支训练打分头，参考<a href="#lite">单步信号对照</a>加入阶段信息，再用旧执行器跑完整任务。最后一轮以冻结版为对照，单独看题后更新的影响。',['jev-head','jev-phase','jev-live','jev-feedback']),
        ('B3','request','System1Router','每次请求重选，能否省钱又不丢题？',
         '17 题复测中，V3 比 Medium 少花 7.56%，也少解 2 题。每解一题反而贵 18.85%。',
         '复用<a href="#e7">官方 P2 的 29 题</a>回放，依次筛选重选频率和输入，再核对接入。9 题试跑后用另 17 题复测，最后追查首次改动前的降档。',['s1-frequency','s1-inputs','s1-check','s1-pilot','s1-repeat','s1-preedit']),
        ('B4','task','RouteFM','按题面和历史画像，开局能选对档吗？',
         '画像扩大至 100 题后，50 题全选 High。与 Medium 各通过 37 题，费用高 52.68%。',
         '先用<a href="#fixed-thirty">30 题固定档轨迹</a>留出回放，再扩大画像并冻结预测。在独立 50 题上比较画像规模、策略及异常处理。<a href="#gateway">网关试跑</a>单列。',['e9','e12','e13','e14','e15']),
        ('C1','cache','输入缓存','缓存命中率上升，总费用也会降吗？',
         '换档后可以读到缓存。六题中共享行号索引的命中率达 96.58%，总费用仍高于原版。',
         '先检验单会话换档，再单独看同仓库跨题共享和输入清洗。关注未命中量、输出和总费用，不能只看命中率。',['effort-cache','cache-index','cache-tools']),
        ('C2','execution','工具与收尾','减少重复动作，节省能复现吗？',
         '预览和搜索提示同时开启，18 题省 33.03%，36 道新题只省 2.84%。',
         '从历史请求估算可删步骤，用两轮四组实跑验证，再回看重复探索、验证和收尾各占多少费用。',['e1','e2','e3','e4']),
        ('C3','framework','提示词与执行器','额外指导值得加入默认模板吗？',
         '官方循环下，两轮合计 P2 和 P3 均过 18/29，P3 多花 4.74%。保留 P2。',
         '先比较三种提示词，恢复官方执行循环后在原题复测，再对 P2 和 P3 扩样。旧执行器试跑不计入 29 题。',['e5','e6','e7']),
        ('C4','gateway','接口与网关','选档能否送达，计量是否可信？',
         '隔离接口验收通过。新网关长轨迹试跑出现中断，正式 RouteFM 扩样沿用原网关。',
         '第一项用模拟上游验证外部路由接口。后两项实际探测新网关的档位和传输。两种证据不能互相替代。',['e8','e10','e11']),
    ]
    ordered = [key for *_, ids in groups for key in ids]
    assert len(ordered)==len(set(ordered))==len(cards) and set(ordered)==set(cards)
    toc=['<a class="quick" href="#top">研究总览</a><a class="quick" href="#all">展开全文</a>']
    overview, body = [], []
    for code,anchor,title,question,summary,intro,ids in groups:
        if code.endswith('1'):
            label,hint=themes[code[0]]
            toc.append(f'<h4>{code[0]}　{label}</h4>')
            target={'A':'baselines','B':'replication','C':'systems'}[code[0]]
            overview.append(f'<h2 id="{target}">{label}</h2><p>{hint}</p><div class="catalog">')
        toc.append(f'<div class="navgroup" data-group="{anchor}"><a class="group-link" href="#{anchor}">{code}　{title}</a>')
        overview.append(f'<a href="#{anchor}"><small>{code}　{title}　↗</small><strong>{question}</strong><span>{summary}</span></a>')
        if code in ('A2','B4','C4'):
            overview.append('</div>')
        steps=[]
        articles=[]
        for n,key in enumerate(ids,1):
            name,mode,why,how,result,conclusion,src=cards[key]
            steps.append(f'<a href="#{key}">{n}. {name}</a>')
            articles.append(f'<article id="{key}"><small><a href="#{anchor}">{code}　{title}</a>　 /　第 {n} 项，共 {len(ids)} 项　 /　{mode}</small><h3>{name}</h3>'
                            f'<p><b>目的</b>　{why}</p><p><b>做法</b>　{how}</p>{result}'
                            f'<aside><b>结论</b>　{conclusion}</aside><footer>数据来源　{src}</footer>'
                            f'<div class="return"><a href="#{anchor}">↑ 本组目录</a><a href="#top">全部研究</a></div></article>')
        if anchor=='task':
            steps.append('<a href="#cases">附录 · 50 题明细</a>')
        toc.append('<div class="sub">'+''.join(steps)+'</div></div>')
        body.append(f'<div class="study" data-study="{anchor}"><div class="chapter" id="{anchor}">'
                    f'<small>{code}　 /　{themes[code[0]][0]}</small><h2>{title} · {question}</h2>'
                    f'<aside>{summary}</aside><p>{intro}</p><div class="steps">{"".join(steps)}</div></div>'
                    +''.join(articles)+'</div>')
    index=len(cards)
    overview = '<div class="atlas" id="all">'+''.join(overview)+f"""
<article class="guide"><small>复核说明　 /　{index} 项实验与复核 · {len(groups)} 个专题</small>
<h3>哪些数据被复用了？</h3>
<p>固定档的 9 题和 30 题进入 RouteFM 画像。官方 P2 的 5 题和 24 题用于 System1Router 回放。回放沿用已付费轨迹，不能再计一次费用。</p>
<details class="scope-note"><summary>查看原始时间线</summary>
<div class="tracks" aria-label="并行研究时间线">
<div><strong>规则路由</strong><a href="#effort-cache"><time>12.11　22:43</time>同题缓存复测</a>
<a href="#router-ten"><time>12.11　23:02</time>十题五组实跑</a><a href="#router-replay"><time>12.12</time>108 条请求回放</a></div>
<div><strong>固定档对照</strong><a href="#fixed-nine"><time>12.13　21:35</time>9 题试跑</a>
<a href="#fixed-thirty"><time>12.13　21:53</time>30 题扩样</a><a href="#fixed-choice"><time>同批测算</time>选档与重跑</a></div>
<div><strong>System1Router</strong><a href="#s1-inputs"><time>12.13　21:58</time>五种输入回放</a>
<a href="#s1-pilot"><time>12.13　23:05</time>9 题实跑</a><a href="#s1-repeat"><time>12.14　00:57</time>17 题复测</a></div>
<div><strong>RouteFM</strong><a href="#e9"><time>12.13　23:31</time>30 题回放</a>
<a href="#e13"><time>12.14　01:32</time>冻结开局预测</a><a href="#e14"><time>12.14　02:04</time>50 题独立测试</a></div>
</div>
<p class="ledger">北京时间。规则路由与固定档实跑标首次请求记录，回放标核验日期，其余标实验记录提交时间。点击节点跳转。两轮固定档共 39 题、117 条轨迹，已计入<a href="#e12">画像集</a>，费用只算一次。</p></details>
<details class="scope-note"><summary>比较口径与题号重合　·　两条路线有 {len(shared)} 道相同测试题</summary>
<p>早期十题与 System1Router 两轮实跑另有五道 Astropy 同题（13033、13236、13398、13579、14309），与 RouteFM 正式画像和测试集均无重合。十题沿用当时的网关价表，费用只在该轮内比较。</p>
<p>System1Router 两轮保留 26 道不同题，与 RouteFM 的 100 道画像题重合 {overlap["profile"]} 道，与 50 道测试题重合 {len(shared)} 道，也与早期 Jev 的两批实跑重合 {overlap["jev_system"]} 道。RouteFM 自身的画像题与测试题没有交集。</p>
<p>两边测试题号相同的有 {escape("、".join(shared))}。同题也分别生成、判分，不能将结果当成独立重复，或跨表合计费用。<a href="#cases" data-shared>在 RouteFM 表里查看这 {len(shared)} 题 →</a></p>
<p>System1Router 与 RouteFM 正式扩样均采用 SWE-bench Verified、mini-SWE-agent 2.4.6、P2、gpt-6-luna 与官方判分。单次求解最多 30 次请求、1,800 秒、$0.10，单次输出上限 16,384 Token。每题每组保留一次结果。</p>
<p>表中金额为按各轮价表估算的美元模型费，包含未解出题目的已知费用。每解一题成本等于总费用除以通过数。历史回放不增加模型费用，单步回放按题等权。新网关探测单列，旧执行器与新版结果分开解释。</p>
<p>并行研究的来源路径从各自项目根目录起算。随报告保留的脱敏数据见 research/routefm-150/parallel/evidence.json。</p></details>
<button onclick="window.print()">打印全部 / 存为 PDF</button></article></div>"""
    return dict(toc=''.join(toc), body=overview+''.join(body), count=index, shared=shared,
                css=(HERE/'review.css').read_text(encoding='utf8'),
                script=(HERE/'review.js').read_text(encoding='utf8'))
