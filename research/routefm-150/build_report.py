"""Build a standalone Chinese experiment review from the archived tables."""
import csv, json, re, statistics as st
from html import escape as esc
from pathlib import Path
here=Path(__file__).resolve().parent
step=here.parents[1]/'studies/step06'
orig=here/'original'
def read(p):return p.read_text(encoding='utf-8-sig')
def rows(p):return list(csv.DictReader(read(p).splitlines()))
def table(data,mark=-1):
    def line(row,k,i):
        return '<tr'+(' class="mark"' if i==mark else '')+'>'+''.join(f'<{k}>{esc(str(x))}</{k}>' for x in row)+'</tr>'
    return '<div class="scroll" tabindex="0"><table><thead>'+line(data[0],'th',-2)+'</thead><tbody>'+''.join(line(r,'td',i) for i,r in enumerate(data[1:]))+'</tbody></table></div>'
def md(p,n=0,mark=-1):
    blocks=re.findall(r'(?:^\|[^\n]+\n?)+',read(p),re.M)
    data=[]
    for line in blocks[n].splitlines():
        if re.match(r'\|\s*:?-',line):continue
        line=re.sub(r'\[(.*?)\]\(.*?\)',r'\1',line.replace('**','').replace(chr(96),''))
        data.append([v.strip() for v in line.strip('|').split('|')])
    assert len(data)>1 and all(len(r)==len(data[0]) for r in data),p
    return table(data,mark)
def old(file,n=0,mark=-1):return md(step/file,n,mark)
parts=[]
def item(group,title,mode,why,how,result,conclusion,src):
    parts.append((group,title,mode,why,how,result,conclusion,src))
item(0,'收尾和搜索，哪些请求可能省掉？','历史测算 · 18 题','模型导出补丁后经常重新读取文件，搜索命令不可用时还要换工具重试。先估算这些动作在总费用里占多少，决定是否值得改执行器。','检查 78 条历史轨迹的 1,250 次请求，合计 $0.380923。下表是同一批数据的严格和宽松两种筛选范围。',old('RESULTS.md')+old('RESULTS.md',1),'直接省下的请求费用约占 2.39%–3.37%。两行不能相加，也不能据此断定删掉这些步骤后仍能通过。下一轮优先验证补丁预览和搜索提示。','studies/step06/RESULTS.md')
item(0,'补丁预览和搜索提示，单独开还是一起开？','实跑 · 18 题 × 4 组','确认直接展示导出的补丁、提前告知容器里可用的搜索工具，能否减少模型往返，同时保持解题能力。','同一批题跑原始基线、只开预览、只加提示、两项都开。新增和丢失按题与基线配对。',old('live/RESULTS.md',0,3),'两项同时开少花 33.03%，通过数仍为 12，但换了两道通过题。只加搜索提示通过 13 题。观察到的差异超过历史直接节省估计，需要新题复验。','studies/step06/live/RESULTS.md')
item(0,'换 36 道新题，节省还能保持吗？','实跑 · 36 题 × 4 组','首轮样本小，少数长轨迹可能影响总费用。用新题检验节省幅度能否复现。','沿用四组设置，比较同一题的通过变化和每解决一题的分摊成本。',old('holdout/RESULTS.md',0,3),'两项同时开的节省率降至 2.84%，95% 区间为 −14.77% 至 16.76%。虽多过 1 题，仍无法确认稳定节省。','studies/step06/holdout/RESULTS.md')
item(0,'重复探索、验证和收尾各花了多少钱？','事后分析 · 54 题','前两轮效果差异大，需要区分重复读取、重复测试和提交前无有效动作造成的开销。','复用两轮四组记录，同一请求只计入一个主分类。测试入口缺失指当前环境无法直接调用该命令，项目仍可能有其他测试入口。',old('redundancy/README.md',0,4),'59 次可疑请求占 4.03%。反复调用缺失的 pytest 占 1.69%，比重复读取更值得处理。通过率影响尚未实测，不能把可疑开销全部计作节省。','studies/step06/redundancy/README.md')
item(1,'增加开发指导，能让模型少走弯路吗？','实跑 · 5 题 × 3 组','看额外开发指导能否减少无效动作，提高提交质量。','旧执行器使用 P2 官方适配模板。P3、P4 分别附加 DevSkills 和 OpenAI 指导文本，未引入对应项目的整套工具或执行框架。',old('pilot/README.md'),'P3 多过 1 题，但总费用高 61.44%。P4 没多过题，7 次请求没有有效动作。这个现象也可能受执行器影响，因此用官方循环复测。','studies/step06/pilot/README.md')
item(1,'恢复官方循环后，进度能对齐吗？','实跑与重放 · 同 5 题','旧执行器在未完成响应后可能与网关记住不同的尝试位置，干扰下一次选档。需要确认进度同步和三组表现。','使用 mini-SWE-agent 2.4.6 DefaultAgent，单独记录已送达的尝试位置。先重放旧请求，再跑原来五题。首次请求没有上一轮进度。',old('native/README.md')+old('native/README.md',1),'重放未匹配数从 72 降到 0，实跑也为 0。P3 比同轮 P2 少花 6.05% 并多通过 1 题。实跑没有无动作重试，此类修复由离线故障重放验证。','studies/step06/native/README.md')
item(1,'DevSkills 值得设为默认吗？','实跑 · 24 题 × 2 组','5 题复测中 P3 表现较好。扩大题量，确认提示词收益是否稳定。','原生执行器、auto-progress v2、题面及预算保持一致。合并行含前次官方循环的 5 题，不重复计入旧执行器试跑。',old('wide/README.md',0,1),'本轮 P3 多花 7.30%，少解 1 题。两轮合计同为 18/29，P3 贵 4.74%。保留 P2 官方模板。','studies/step06/wide/README.md')
item(1,'外部路由接入会破坏执行记录吗？','离线验收 · 模拟上游','外部模型需要可靠的工具证据、档位回执和反馈去重。先排除进度错位、错误计费和反馈重复。','在隔离网关重放 29 题、339 次请求。四种模式各运行一次，检查选择是否符合预期。'+ ' 真实主模型新增费用 $0，无新增通过率。',table([['模式','模拟请求','档位切换','符合预期'],['固定 Medium',339,0,339],['按题',339,0,339],['按阶段',339,25,339],['逐请求',339,43,339]]),'共 1,356 次模拟请求符合预期。验证了接入和记录逻辑，不能据此推断真实缓存收益或通过率。','studies/step06/bridge/ACCEPTANCE.md')
item(2,'历史题面能帮助 RouteFM 选档吗？','离线回放 · 30 题','先用已有轨迹检验开局选档，避免直接扩大付费实验。同时检查允许少量预测分差再选便宜档的效果。','复用 90 条固定档轨迹。逐题留出排除待测题的三档记录，按仓库留出排除整个仓库。每格为通过题数与 30 题估算美元。分差规则在接近最高分的候选里选历史均价最低者。',md(here.parent/'routefm-effort/README.md',0,5),'逐题留出有 27 题选 High，解出 18 题，与 Medium 持平但更贵。按仓库留出有 29 题选 High。放宽分差能省钱，也有丢题风险。本轮只回放，未新增解题费用。','research/routefm-effort/README.md')
probes=[['探测场景','成功且有用量','输入 Token','输出 Token','估价 USD']]
for file,label in [('probe','公开题面'),('tools','首次工具'),('followup','工具返回后'),('control','短答案计算'),('keepalive','连接复用')]:
    u=[json.loads(line).get('usage') for line in read(here/(file+'.jsonl')).splitlines()]
    u=[v for v in u if v and 'prompt_tokens' in v]
    x,y=[sum(v[k] for v in u) for k in ('prompt_tokens','completion_tokens')]
    probes.append([label,len(u),x,y,f'{(x+5*y)/1e7:.7f}'])
item(2,'新网关的思考强度有实际影响吗？','网关探测 · 同题三档','确认请求里的推理档位能否造成可观察差异，避免用行为相同的三个候选构建画像。','比较相同输入的推理 Token。第一表为明确上报次数 / 成功响应数，括号是已上报推理 Token 总量。未上报不能当作零。第二表按收到的 usage 估价，无官方判分。',md(here/'README.md')+table(probes),'短答案中仅两组三档均明确上报，分别为 471 / 516 / 2927 和 889 / 1192 / 1963。可见档位影响，但网关没有返回实际执行档位，无法逐请求证明执行情况。','research/routefm-150/{probe,tools,followup,control,keepalive}.jsonl')
item(2,'新网关能承载完整轨迹吗？','试跑 · 8 题','短请求成功后，还需检验多轮工具调用的连接可靠性与计费完整性。','190 个请求 ID，计入重试共有 344 次传输。探测及本轮试跑均按每百万输入 $0.10、输出 $0.50 粗估，不打缓存折扣，缺失用量不补零。',table([['传输','收到响应','HTTP 429','HTTP 502','连接类异常','已知费用'],[344,174,43,6,121,'$0.0961935']]),'仅 1 题核验了三档且均通过。其余未完整判分，不能记为失败。按用户授权切回旧密钥及原网关，正式画像排除本轮记录。','research/routefm-150/transport.json')
episodes=rows(orig/'episodes.csv')
arms=['low','medium','high']
assert len(episodes)==450
def usd(x):return f'＄{x:.6f}'.replace('＄','$')
def sums(split):
    data=[['档位','通过','通过率','总成本','每题成本','每解一题']]
    for a in arms:
        z=[v for v in episodes if v['split']==split and v['arm']==a]
        ok=sum(int(v['solved']) for v in z)
        c=sum(int(v['cost_nano']) for v in z)/1e9
        data.append([a.title(),f'{ok}/{len(z)}',f'{ok/len(z):.1%}',usd(c),usd(c/len(z)),usd(c/ok)])
    return table(data)
item(2,'100 道题构建的画像有什么差别？','实跑与复用 · 100 题','给同一个 gpt-6-luna 的 Low、Medium、High 分别建立历史样本，判断哪一档能力更强、代价多大。','每档用题面向量、是否解决和轨迹费用建画像。复用同配置的 39 道历史题，本轮新增 61 道。三档各自独立会话。原网关小探测的推理 Token 为 29 / 51 / 54，仅作链路检查。',sums('profile'),'High 在画像集多解 5 题，Medium 的单次解决成本更低。完整画像三档合计 $1.347707，含复用轨迹，不能算作本轮新增账单。','research/routefm-150/original/episodes.csv')
metrics=rows(orig/'results/metrics.csv')
scale=[['画像题数','抽样次数','High 占比','平均通过率','通过数范围','平均成本']]
for n in [8,16,30,64,100]:
    z=[r for r in metrics if r['method'].startswith(f'RouteFM-{n}-')]
    mean=lambda k:st.mean(float(r[k]) for r in z)
    v=[int(r['solved']) for r in z]
    scale.append([n,len(z),f"{mean('high')/50:.1%}",f"{mean('rate'):.1%}",f'{min(v)}–{max(v)}' if len(z)>1 else max(v),usd(mean('usd_est'))])
bars='<div class="bars"><b>每 50 题中平均选择 High 的比例</b>'+''.join(f'<div><span>{r[0]} 题</span><i><u style="width:{r[2]}"></u></i><strong>{r[2]}</strong></div>' for r in scale[1:])+'</div>'
item(2,'从 8 题增加到 100 题，路由变好了吗？','冻结预测 · 同一批 50 题','排查早期样本太少是否导致 RouteFM 偏好 High。保持测试题不变，只调整画像规模。','前四档按种子 150–169 各取 20 个嵌套子集，全量用一次。所有预测在测试前冻结。下表成本是选中轨迹的 50 题合计均值。',bars+table(scale,4),'从 30 到 100 题，平均通过率增加 0.5 个百分点，费用增加 4.02%。选择 High 的比例从 91% 升至 100%。这些抽样共享测试题，不能按独立测试集计数。','original/results/metrics.csv · 预测提交 6f9d62f')
main=[['方法','低 / 中 / 高','通过','通过率','总成本','每解一题','对 Medium 费用变化']]
for name,r in zip(['Low','Medium','High','历史平均最优','KNN-5','RouteFM 100'],metrics[:5]+metrics[-1:]):
    c=float(r['usd_est'])
    main.append([name,' / '.join(r[a] for a in arms),r['solved']+'/50',f"{float(r['rate']):.0%}",usd(c),usd(c/int(r['solved'])),f"{c/float(metrics[1]['usd_est'])-1:+.2%}"])
item(2,'独立测试中，哪种策略更划算？','三档实跑 · 策略配对回放','验证画像能否在未参与构建的题目上选到更合适的档位。目标是同时考察通过率和总费用。','50 题每题三档各实跑一次。按开局预测取对应整条轨迹。历史平均按画像集整体表现选档，KNN-5 看最相近的五道题，RouteFM 取预测分最高档，默认选择不扣成本。',table(main,5),'RouteFM 50 题全选 High。与 Medium 各自独赢 1 题，总成本多 $0.121656。KNN-5 省 21.32%，少通过 1 题。即便事先知道结果逐题挑档，也仅有 38 题能解出。','original/results/metrics.csv · original/results/frozen.json')
sets=[['复核范围','Low','Medium','High','RouteFM 100']]
for label,exclude in [('全部 50 题',[]),('排除网关拒绝 · 49 题',['blocked']),('三档正式判分 · 48 题',['blocked','empty'])]:
    bad={r['task'] for r in episodes if r['outcome'] in exclude}
    line=[label]
    for a in arms+['high']:
        z=[r for r in episodes if r['split']=='test' and r['task'] not in bad and r['arm']==a]
        line.append(str(sum(int(r['solved']) for r in z))+' 题 / '+usd(sum(int(r['cost_nano']) for r in z)/1e9))
    sets.append(line)
item(2,'剔除异常后，结论会改变吗？','敏感性复核 · 无新增请求','排除网关拒绝、空补丁和画像题替换影响结论的可能。','测试集原题保留。SymPy 13974 的 Low 第六次请求被拒，只计前五次已知费用。Sphinx 9229 的 High 达限且补丁为空。主分析均记未解决。下表每格为通过数和费用。',table(sets)+table([['画像处理','High 选择','通过','50 题费用']]+[[label,r['high']+'/50',r['solved']+'/50',usd(float(r['usd_est']))] for label,r in [('同仓库替补',metrics[-1]),('恢复超时题，Low 计未过',rows(orig/'results/timeout/metrics.csv')[-1])]]),'三档都有正式报告的 48 题上，Medium 和 High 仍各通过 37 题。画像集 SymPy 13615 被拒后由 24066 替补，13877 判分超时后由 12489 替补。恢复超时题也没有改变最终选择。','original/results/timeout/metrics.csv · original/verify.py')
groups=['执行效率','提示词与执行框架','RouteFM 与网关']
body=''
toc=''
for i,(g,title,mode,why,how,result,conclusion,src) in enumerate(parts,1):
    if i==1 or g!=parts[i-2][0]:
        toc+=f'<h4>0{g+1}　{groups[g]}</h4>'
        body+=f'<h2>0{g+1}　{groups[g]}</h2>'
    toc+=f'<a href="#e{i}">{i:02d}　{title}</a>'
    body+=f'<article id="e{i}"><small>实验 {i:02d}　 /　{mode}</small><h3>{title}</h3><p><b>目的</b>　{why}</p><p><b>做法</b>　{how}</p>{result}<aside><b>结论</b>　{conclusion}</aside><footer>数据来源　{src}</footer></article>'
detail=[['独立测试题','Low · USD','Medium · USD','High · USD','KNN-5','RouteFM']]
plan=json.loads(read(orig/'results/frozen.json'))
for i,t in enumerate(plan['tasks']):
    line=[t]
    for a in arms:
        r=next(r for r in episodes if r['task']==t and r['arm']==a)
        line.append(dict(passed='通过',failed='未过',empty='空补丁',blocked='拒绝')[r['outcome']]+' '+usd(int(r['cost_nano'])/1e9))
    detail.append(line+[arms[plan['choices']['knn5'][i]],arms[plan['choices']['100'][0]['choice'][i]]])
assert len(detail)==51
html="""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Agent Router · 执行效率与思考强度实验报告</title>
<style>
*{box-sizing:border-box}html{scroll-padding-top:20px}body{margin:0;background:#f1f4f4;color:#192e39;font:15px/1.75 "Microsoft YaHei",system-ui,sans-serif;font-variant-numeric:tabular-nums}
header{background:#102c39;color:white;padding:42px max(5%,calc((100% - 1330px)/2)) 38px;border-top:5px solid #4ad4ad}
header p{color:#c7d9df;font-size:16px;max-width:850px}h1{font-size:clamp(26px,3vw,43px);line-height:1.3;margin:20px 0 10px}
small,h4{color:#087464;font-size:13px;font-weight:700;letter-spacing:.07em}header small{color:#78e6c8}
section{display:grid;grid-template-columns:repeat(3,1fr);gap:22px;margin:28px 0 0}section div{border-top:1px solid #53717b;padding-top:12px;color:#c7d9df}section strong{display:block;font-size:32px;color:#80ebcf}section div:last-child strong{color:#ffc18b}
main{display:grid;grid-template-columns:256px minmax(0,1fr);gap:32px;width:92%;max-width:1330px;margin:0 auto 70px}
nav{position:sticky;top:0;height:100vh;overflow:auto;padding:18px 10px 35px 0}nav a{display:block;font-size:13px;color:#3e5762;text-decoration:none;padding:6px 8px;border-radius:5px}nav a:hover,nav a.active{background:#d6eee7;color:#006254}h4{margin:17px 0 5px}h2{margin:35px 0 14px;font-size:22px}h3{margin:5px 0 17px;font-size:clamp(20px,2vw,26px);line-height:1.45}
article{background:white;border:1px solid #dce4e6;border-radius:13px;padding:clamp(16px,2.4vw,33px);margin:0 0 20px;overflow-wrap:anywhere}
p{margin:10px 0;color:#405965}b{color:#0a6b5a}aside{padding:13px 16px;background:#e9f6f1;border-left:3px solid #168875}footer{font:12px/1.6 Consolas,monospace;color:#607580;margin-top:16px}
.scroll{overflow:auto;margin:20px 0}table{border-collapse:collapse;width:100%;font-size:14px;white-space:nowrap;text-align:right}th,td{padding:10px 13px;border-bottom:1px solid #e4eaed}th{background:#eaf0f3;color:#435d68;font-size:13px}th:first-child,td:first-child{text-align:left;font-weight:600}tbody tr:hover,.mark{background:#edf8f5;color:#016455}tr.mark{font-weight:bold}
.bars{padding:18px;background:#f5f8f8;margin-top:15px}.bars div{display:grid;grid-template-columns:60px 1fr 65px;gap:14px;align-items:center;margin-top:8px}.bars i{background:#dbe8e8}.bars u{display:block;height:12px;background:#168875}.bars strong{text-align:right}
input,button,select{font:inherit;color:inherit;border:1px solid #c3d5d9;background:#fff;padding:6px 11px;border-radius:6px;max-width:100%;margin:4px}button{cursor:pointer}#cases .scroll{max-height:650px}#cases th{position:sticky;top:0}#cases td{font-size:13px}#cases td:first-child{white-space:normal;min-width:175px}#cases tr.diff{background:#fff4de}
@media(max-width:950px){main{display:block}nav{position:static;height:auto;padding-bottom:0}nav a:not(.quick),nav h4{display:none}nav a.quick{display:inline-block}section{gap:9px}section strong{font-size:22px}section div{font-size:12px}}
@media print{nav,button,input,select{display:none}main{display:block;width:100%}header,body{background:white;color:#102c39}header p,header small,section strong,section div,section div:last-child strong{color:#102c39}article{break-inside:avoid;padding:10px}#cases .scroll,.scroll{max-height:none;overflow:visible}th,td,#cases td{white-space:normal;font-size:9pt;padding:4px}tr[hidden]{display:table-row}#cases tr{break-inside:avoid}#cases th{position:static}#cases{break-inside:auto}}
</style>
<header id="top"><small>AGENT ROUTER　 /　研究记录　　 2026.12.13 — 12.14</small><h1>减少执行开销，怎样选思考档位？</h1>
<p>执行器优化在新题上的节省缩小，附加提示词也没有带来稳定收益。独立测试中，RouteFM 对 50 题全部选择 High。按本批数据，保留 P2 官方模板和固定 Medium 作为后续对照更合适。</p>
<section><div>固定 Medium 通过<strong>37 / 50</strong>总成本 $0.230917</div><div>RouteFM 100 通过<strong>37 / 50</strong>总成本 $0.352573</div><div>相对 Medium 的成本变化<strong>+52.68%</strong>两种方法各独赢 1 题</div></section></header>
<main><nav><a class="quick" href="#top">↑ 概览</a><a class="quick" href="#e13">画像扩样</a><a class="quick" href="#e14">独立对比</a><a class="quick" href="#cases">逐题明细</a>"""+toc+"""</nav><div>
<article style="margin-top:30px"><small>阅读说明　 /　15 项实验与复核</small><p>仅汇总本轮负责的 Step06 与 RouteFM 工作。其他团队的训练、路由策略和缓存研究未纳入。历史固定档轨迹只作为回放和画像来源。</p>
<p>金额为美元估价，含未解出题目的已知模型费用。每解一题成本按总费用除以通过数计算。历史回放展示所选轨迹费用，未重复调用主模型。不同批次题目、计价和执行配置存在差异，请在同一表内比较，不要跨表累加。</p>
<p>正式扩样使用 SWE-bench Verified、mini-SWE-agent 2.4.6、官方 P2、gpt-6-luna 和官方判分。每题上限 30 次请求、1,800 秒、预算 $0.10，单次最多输出 16,384 Token。100 题画像与 50 题测试按题号隔离，仓库有重叠。每题每档一次，结果不能证明档位等效。</p>
<button onclick="window.print()">打印 / 存为 PDF</button></article>"""+body+"""
<article id="cases"><small>附录　 /　配对轨迹</small><h3>50 道独立测试题</h3><p>浅黄色表示 Medium 和 High 的解题结果不同。费用精确到小数点后六位。</p>
<input id="query" aria-label="搜索题号" placeholder="输入仓库名或题号"><select aria-label="筛选结果" id="filter"><option>全部</option><option>Medium 与 High 不同</option><option>三档结果有差异</option><option>拒绝或空补丁</option></select> <span id="num">50 题</span>"""+table(detail)+"""
<footer>计价依据　原网关每百万 Token 的普通输入、读取、短写、长写和输出依次为 $0.10、$0.01、$0.125、$0.25、$0.50。原网关本轮队列已知用量约 $1.436525，含中断和排除尝试。计入正式结果的新增轨迹约 $1.379319。未知费用未估补。<br>复核文件　research/routefm-150/original/verify.py　·　实验记录提交 364bfa5</footer></article>
</div></main>
<script>
const get=id=>document.getElementById(id), q=get('query'), f=get('filter');
function refresh(){let n=0;for(const row of document.querySelectorAll('#cases tbody tr')){
const t=Array.from(row.cells,c=>c.textContent),[l,m,h]=t.slice(1,4).map(x=>x.startsWith('通过'));
row.classList.toggle('diff',m!==h);row.hidden=!(t[0].toLowerCase().includes(q.value.toLowerCase().trim())&&[true,m!==h,l!==m||m!==h,/拒绝|空补丁/.test(t.join(''))][f.selectedIndex]);if(!row.hidden)n++}
get('num').textContent=n+' 题'}
q.oninput=f.onchange=refresh;refresh();
if('IntersectionObserver' in window){const obs=new IntersectionObserver(entries=>entries.forEach(e=>{if(e.isIntersecting){document.querySelectorAll('nav a').forEach(a=>a.classList.toggle('active',a.hash==='#'+e.target.id))}}),{rootMargin:'-5% 0px -65% 0px'});document.querySelectorAll('article[id]').forEach(a=>obs.observe(a))}
</script></html>"""
(here/'experiments.html').write_text(html,encoding='utf8')
print(len(parts),len(html),html.count('<table>'),probes)
