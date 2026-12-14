"""Add the rule, cache, and paired-effort studies to the offline review."""
import re
from pathlib import Path


def append_studies(parts, table, rows, md, episodes):
    research = Path(__file__).resolve().parents[2]
    docs = research.parent/'docs'
    def doc(name):
        return md(docs/(name+'.md'))
    def add(key,*data):
        assert key not in parts and len(data)==7
        parts[key]=data
    # 归档汇总与逐题判分，构建报告时无需加载含原始对话的本机实验目录。
    arms = ['Low', 'High', '自动', '关闭交接', '关闭遮蔽']
    results = [
        ['12907','空','过','过','空','空'],
        ['13033','未过','未过','未过','未过','未过'],
        ['13236','未过','未过','未过','未过','未过'],
        ['13398','未过','未过','未过','空','未过'],
        ['13453','未过','未过','过','未过','未过'],
        ['13579','空','过','未过','空','未过'],
        ['13977','未过','未过','未过','过','未过'],
        ['14096','过','过','未过','过','空'],
        ['14182','未过','未过','未过','空','未过'],
        ['14309','过','过','过','过','过'],
    ]
    summary = [['策略','通过','PGR','请求','切档','交接','遮蔽','缓存命中','已知费用']]
    for i, metrics in enumerate([
        [82,0,0,11,'81.7%','$0.275446'],
        [135,0,0,50,'80.5%','$0.683457'],
        [109,43,1,29,'79.7%','$0.447901'],
        [71,25,0,14,'78.4%','$0.530353'],
        [95,36,1,0,'86.9%','$0.449685'],
    ]):
        solved = sum(row[i+1]=='过' for row in results)
        summary.append([arms[i],f'{solved}/10',f'{(solved-2)/2:.0%}',*metrics])
    add('router-ten','逐步切档能追回 High 多解的两题吗？','12.11 晚至 12.12 凌晨 · Astropy 10 题 × 5 组',
        '先看固定低档与高档在哪些题上拉开差距，再看自动路由能否解出这些题。PGR 衡量补回的通过率差距，逐题结果检验解出的是否为同一批题。',
        '在<a href="#effort-cache">跨档缓存复测</a>后，用 mini-SWE-agent 文本模式跑 Verified 前十题。每题五组独立生成，均用 gpt-6-luna。自动组按请求选择低、中、高档，另两组各关闭一项上下文处理。这里以 Low 和 High 为基线。',
        table(summary,2)
        +'<details class="scope-note"><summary>逐题查看五组判分与 8 个空补丁</summary>'
        '<p>题号前缀为 astropy__astropy-。“未过”指非空补丁未通过官方测试。“空”指连续格式错误后未生成补丁，计入十题分母。</p>'
        +table([['题号',*arms],*results])+'</details>'
        '<p>492 次请求中有 488 次成功。Low 有 2 次 HTTP 400，自动和关闭交接各 1 次，缺少用量。这三组只列已知费用。关闭遮蔽组比 High 省 34.2%，少解 3 题。42 个非空补丁均完成判分。</p>',
        'High 比 Low 多解 12907 和 13579。自动组追回 12907，丢了两档都解出的 14096，独自解出 13453。关闭交接也解出 3 题，两组仅在 14309 上同时通过。单次小样本难以分离交接效果与轨迹差异。',
        'experiments/verified-10x5-20261211T150214Z · report.md、各组 evaluation.json 与轨迹 · c19a2fd')
    add('router-replay','看到报错字样，该立即升档吗？','12.12 · Step 03 复用十题历史',
        '查明旧自动组的 43 次切档中，有哪些判断缺少执行证据。题面引用异常、命令执行失败、修改引入回归，需要分别判断。',
        '保留上轮自动组的消息顺序。109 条记录中，13236 第 2 步返回 HTTP 400。Step 03 对其余 108 条成功请求离线重算，不重新生成补丁。',
        table([['口径','低 / 中 / 高','切档','可核验内容'],
               ['原始审计','11 / 33 / 65',43,'包含一次失败请求'],
               ['成功请求回放','11 / 33 / 64',42,'复现原规则'],
               ['按进展回放','0 / 108 / 0',0,'缺少工作区版本，回退中档']])
        +'<p>例如 13033 开局引用了异常，12907 第 4 次请求前成功读取的文本含有失败字样。旧规则两次都选 High。此时还没有证据表明本次修改破坏了测试。</p>'
        '<details class="scope-note"><summary>开局推理、交接与分块遮蔽实际发生了多少次？</summary>'
        '<p>十题逐题计算首步占已记录推理词元的比例，均值 28.16%。合并词元后为 18,624 / 34,218（54.43%），其中 13453 首步就用了 13,338 个。排除缺一条用量的 13236 后，九题均值为 25.97%。</p>'
        '<p>交接只发生在 14309 第 4 步。6 题共 29 次请求使用遮蔽，其中 9 次推进冻结边界，20 次重用旧边界。</p></details>',
        '历史记录可以复现旧判断，却无法验证失败与哪次改动有关。<a href="#progress-first">接下来的六题实跑</a>单独检查有执行证据时，进展策略能否切档。',
        'verified-10x5-20261211T150214Z/routing.jsonl · docs/step03.md 的实际轨迹核验')
    add('progress-first','为什么第一版一直选 Medium？','Step 03–04 · 6 题 × 5 组',
        '先比较固定档、旧自动路由和按进展选档，检查路由在真实任务里是否会触发。',
        '固定三档从第一步用到结束。进展策略从 Medium 开始，只有明确回归、反复修补失败或机械收尾等证据才能换档。',
        doc('step04'),
        '旧路由切了 29 次，进展策略的 92 次请求却全选 Medium。v2 在同一批历史上放宽触发条件，回放得到 8 次 Low、80 次 Medium、4 次 High。回放只能确认规则会触发。',
        'docs/step04.md · docs/step03-v2.md')
    add('progress-v2','能切档之后，有没有多解题？','Step 04 v2 · 12 道新题',
        '将规则触发与实际解题收益分开验证。',
        '长时间有效探索或修改后出现可信测试失败时，给一次 High 复核机会。验证后任务状态保持不变，允许短暂使用 Low。逐题对照固定 Medium。',
        doc('step04-v2'),
        'v2 发生 20 次切换，解出的 8 题与 Medium 完全相同，总费用高 13%。后续缓存实验把 v2 固定下来以隔离上下文改动，选档研究仍需保留固定 Medium。',
        'docs/step04-v2.md')
    add('effort-cache','换推理档位后，上一轮输入还能复用吗？','12.11 · 四轮接口探针与同题复测',
        'Astropy 12907 首跑第 4 步命中 4,543 / 5,032 个输入词元。同为 High 的第 5–8 步逐轮改写旧观察，连续四步命中为零。先单独检查换档，再看完整轨迹。',
        '直连 Responses，四轮共用缓存键，顶层固定 Low，关闭截断。第 2 轮在新问题前插入 configuration_update，第 3 轮原位重放，第 4 轮追加降档。四轮均返回 HTTP 200。',
        table([['轮次','目标档位','输入词元','缓存读取','推理词元'],
               [1,'Low',4093,0,0],[2,'Low → High',4160,4090,670],
               [3,'High',4277,4157,146],[4,'High → Low',4341,4274,0]],1)
        +'<p>再让 Chat 客户端经网关转到 Responses，同时将逐轮遮蔽改为分批冻结。两次均通过官方判分。下表用缓存读取量除以对应请求的输入总量。</p>'
        +table([['12907','请求','切档','含遮蔽请求','全程命中','切档步命中','估算费用'],
                ['首跑',11,4,7,'20.4%','3,298 / 15,742','$0.047075'],
                ['复测',8,3,0,'83.0%','12,275 / 12,755','$0.038568']],1),
        '复测三次切档都读到缓存，合计命中 96.2%。本题复测未触发遮蔽，且轨迹缩短了三步，无法单独估算冻结策略节省的费用。<a href="#router-replay">十题实跑</a>记录了真实的边界推进。下一个问题是不同题之间能否共用仓库索引。',
        '四轮探针实测记录 · experiments/verified-smoke-20261211T132926Z-r2 与 verified-smoke-cacheshare-20261211T143545Z 的 routing.jsonl、report.md')
    add('cache-index','缓存命中率超过 95%，费用也会降吗？','Step 05 · 6 题与 2 题',
        '固定 <a href="#progress-v2">v2</a>，检验同仓库任务共享前缀的实际收益。',
        '在 Astropy 和 Sphinx 各跑三题，计入冷启动。分别加入工具预览与选择、名称索引、行号索引。',
        doc('step05-cache')+'<details class="scope-note"><summary>再减到两项机制，前缀标记与可回读预览</summary>'
        '<p>借鉴 LiteLLM 做法，在两道 Astropy 题上去掉共享索引。两组都通过，轻量版费用却增加 43.99%。第二题首轮没有读到缓存。</p>'+doc('step05-cache-lite')+'</details>',
        '行号索引组达到 96.58%，四组都通过 4 题。索引扩大了输入规模，原版 v2 的总费用最低。下轮把工具选择和指令顺序拆开比较。',
        'docs/step05-cache.md · docs/step05-cache-lite.md')
    add('cache-tools','拆开工具选择、指令顺序和输出清洗，哪项省钱？','Step 05 · 同五题，两轮实跑',
        '同时检查通过数、未命中输入和每解一题的成本。',
        '第一轮将自动工具选择和固定指令前置分别与原版比。第二轮重新跑原版和工具输出清洗，沿用同五题，基准费用按轮分别计算。',
        doc('step05-cache-abc5')+'<p><b>第二轮</b>　原版也从 3/5 变成 4/5。跨轮的一题差距可能来自运行波动。</p>'+doc('step05-clean-tools'),
        '第一轮 C 每解一题最便宜。第二轮清洗让未命中量减少 4.23%，费用却增加 7.76%。这些开发题只用于筛选方案。<a href="#e1">Step06 另从重复动作估算可节约的费用。</a>',
        'docs/step05-cache-abc5.md · docs/step05-clean-tools.md')
    ceiling=research/'routing-ceiling/report.md'
    blocks=re.findall(r'(?:^\|[^\n]+\n?)+',ceiling.read_text(encoding='utf8'),re.M)
    add('branch-ceiling','单步选对档位，最多能省多少？','12.13 · 历史分支复核',
        '复用早期分支记录，衡量选择空间，给逐步选档提供参照。',
        '27 题、49 个状态、73 轮。固定共同前缀，同一状态重复时选同档。只计这次干预起的续跑费用，事后查看结局，在不同约束下分别寻找最省的组合。',
        md(ceiling,next(i for i,b in enumerate(blocks) if '事后可选范围' in b)),
        '只保整体解决率时，续跑费最多省 10.06%，但未命中增加。若同时要求未命中减少，按每次解决成本优化，最多省 11.74%。另取 40 个重复状态，用上一轮的成功赢家选档，费用反增 3.18%。<a href="#fixed-nine">从开局固定一档</a>衡量的则是整题成本。',
        'research/routing-ceiling/report.md · joint.csv · replay.csv')
    path=research/'fixed-effort-30'
    seen=set()
    def cohort(n):
        folder=research/f'fixed-effort-{n}'
        runs=rows(folder/'episodes.csv')
        archived=[r for r in episodes if r['source']==folder.name]
        def signature(r):
            return tuple(r[k] for k in ('task','arm','solved','cost_nano','requests'))
        assert len(runs)==len(archived)==3*n and sorted(map(signature,runs))==sorted(map(signature,archived))
        tasks={r['task'] for r in runs}
        assert len(tasks)==n and not tasks & seen and all(r['split']=='profile' for r in archived)
        seen.update(tasks)
        values=[['固定档','通过','总费用 USD','每解一题','请求','缓存命中率','未命中输入','推理 Token']]
        for r in rows(folder/'summary.csv'):
            values.append([r['arm'].title(),f"{r['solved']}/{n}",f"${float(r['usd']):.6f}",f"${float(r['usd_per_solve']):.6f}",
                           r['requests'],f"{float(r['hit_pct']):.2f}%",f"{int(r['miss']):,}",f"{int(r['reasoning']):,}"])
        return table(values,1)
    add('fixed-nine','固定一档跑到底，三档会解出不同的题吗？','9 题 × 3 档 · 实跑',
        '去掉路由器，先看相同任务上的能力和成本差距。',
        'mini-swe-agent 2.4.6 官方模板，gpt-6-luna 关闭切档、遮蔽和交接。三档同题并行，独立会话与容器，按 SWE-bench Verified 判分。',
        cohort(9),
        '三个档位解出的都是同样 7 题，Low 每题均最便宜。小样本没有显示能力差异，因此另选 30 题扩大对照。这 9 题与 System1Router 的 9 题试跑分开统计。',
        'research/fixed-effort-9/episodes.csv · summary.csv')
    reasons={'14369':'提交前还原了解析表','8548':'漏掉继承属性，Medium 又改变默认行为',
             '11445':'改错插入位置，High 耗尽 30 步','13551':'删除分支，破坏两项原有行为',
             '14531':'多改通用打印器，引入回归','6528':'读取未初始化属性，目录过滤也不完整',
             '10673':'只改展示层，目录项已在解析时被过滤'}
    data=[['题目','Low','Medium','High','失败线索']]
    all_rows=[['仓库与题号','Low · USD','Medium · USD','High · USD']]
    for r in sorted(rows(path/'outcomes.csv'),key=lambda r:(r['results'],r['task'])):
        name=r['task'].split('__')[1]
        verdict=['通过' if b=='1' else '未过' for b in r['results']]
        all_rows.append([name]+[f"{v} ${float(r[a+'_usd']):.6f}" for v,a in zip(verdict,['low','medium','high'])])
        if r['results'] not in ('000','111'):
            data.append([name,*verdict,reasons.pop(name.split('-')[-1])])
    assert not reasons and len(all_rows)==31
    add('fixed-thirty','Low 没通过的 17 题，哪些能靠更高档解决？','7 个仓库 · 30 题 × 3 档',
        '检查同一题三种完整轨迹的差异，分别核对目标修复和原有回归测试。',
        '沿用 9 题配置，按已有镜像和仓库配额取另外 30 题。每题每档一次，最多 30 次调用、1,800 秒和 $0.10 发起阈值。空提交计失败。',
        cohort(30)+'<p><b>7 道有差异的题</b>　13 题全过，10 题全败。其余 7 题中，4 题两个高档都过，2 题仅 High 过，1 题仅 Medium 过。</p>'+table(data)
        +'<details class="scope-note"><summary>查看 30 题的三档结果与费用</summary>'+table(all_rows)+'</details>'
        '<details class="scope-note"><summary>补丁对照复测、网络异常与费用核对</summary>'
        '<p>Astropy #14369 给 Low 加回 High 的解析表后，735 项全过。去掉 High 的表，3 项修复全败，另丢 1 项回归。SymPy #14531 只撤回 Low 对通用打印器的修改，86 项全过。Pylint #6528 改成直接读配置后回归全过，目标只过 2/4。复测均不改原成绩。</p>'
        '<p>Sphinx #8269 三份补丁相同，Medium 判分超时后同配置复测。三档和参考补丁都未通过相同的联网测试。剔除后分别为 13、18、19 题通过，分母为 29。</p>'
        '<p>正式 90 条轨迹共 1,139 次请求，估价 $0.51729026。通信中断的两题整组重跑，原批次另计 $0.02307542，4 次请求无用量回执。</p></details>',
        'High 比 Medium 多过两题，也少过一题，净增一题，费用高 37.87%。这批轨迹随后用于<a href="#e9">RouteFM 逐题及跨仓库回放</a>。',
        'research/fixed-effort-30/summary.csv · outcomes.csv · supplement.csv · report.md')
    comparison=[['事后测算','通过','总费用','每解一题']]
    for file,labels in [('hindsight',['开局选 Low 或 Medium','开局选 Low 或 High','开局三档择一']),('restarts',['Low 失败后重跑 Medium','Low 失败后重跑 High'])]:
        for label,r in zip(labels,rows(path/(file+'.csv')),strict=True):
            comparison.append([label,r['solved']+'/30',f"${float(r['usd']):.6f}",f"${float(r['usd_per_solve']):.6f}"])
    add('fixed-choice','开局选对和失败后重跑，差多少钱？','同 30 题 · 事后测算',
        '区分开局选档、中途切档和整题重跑的收益边界。',
        '复用三档结果。假定预知结局，Low 能过就选 Low，否则选能过的低价档，全败仍计 Low。重跑则给全部 17 道 Low 失败题加上第二次完整执行费用。',
        table(comparison,2),
        '事后选对能解 20 题，估价约为全 High 的一半。即使准确辨认 Low 的全部失败，重跑 Medium 也比直接用 Medium 贵。实际开局能否选对，见<a href="#e9">题面回放</a>。中途切档需另做同状态对照。',
        'research/fixed-effort-30/hindsight.csv · restarts.csv · 无新增模型调用')
