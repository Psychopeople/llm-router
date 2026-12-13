"""Offline report showing the separate development and holdout cohorts."""
import json
from pathlib import Path
import sys

from ..live.recheck import read_csv, decode
from ..live.audit import read, require
from ..live.design import ARMS
from ..live.compare import compare
from .reparse import confirmed

HERE = Path(__file__).parent
NAME = {"base":"原始基线", "review":"只改预览", "tools":"只加提示", "both":"两项同时开"}
REPO = {"django":"Django","sympy":"SymPy","matplotlib":"Matplotlib","psf":"Requests"}


def fmt(value):
    return f"{value:+.2f}"


def comparisons(current, before, stability):
    def td(values):
        return "<tr>"+"".join(f"<td>{v}</td>" for v in values)+"</tr>"

    shifts, data = [], []
    for arm in ARMS[1:]:
        old, new = (x["complete"]["differences"][arm] for x in (before,current))
        change = new["saving_pct"]-old["saving_pct"]
        low, high = stability["shift_interval"][arm]["saving_pp"]
        shifts.append(td([NAME[arm], fmt(old["saving_pct"])+"%",fmt(new["saving_pct"])+"%",fmt(change),
                          f"{fmt(low)} 至 {fmt(high)}",fmt(old["pass_pp"]),fmt(new["pass_pp"])]))
    for repo, block in stability["holdout"].items():
        base = block["base"]
        cells = [REPO[repo], base["n"], f'{base["pass_count"]}/{base["n"]}']
        for arm in ARMS[1:]:
            value = block[arm]
            cells.append(f'{fmt(value["saving_pct"])}%　·　{value["pass_count"]}/{base["n"]}')
        data.append(td(cells))
    return f"""<section id="repeat">
<div class="eyebrow">REPLICATION　/　两轮独立基线</div>
<h2>换题后，节省幅度和通过率变化是否接近？</h2>
<p class="meta">此表固定展示两轮完整样本，保留官方判分。各组均与本轮原始基线比较。节省为正表示费用降低，变化与区间单位为百分点。</p>
<div class="wrap"><table><thead><tr><th>设置</th><th>上轮节省</th><th>本轮节省</th><th>节省率变化</th><th>变化的 95% 区间</th><th>上轮通过率差</th><th>本轮通过率差</th></tr></thead><tbody>{''.join(shifts)}</tbody></table></div>
<p class="foot note">上轮 18 题来自 Astropy 和 Sphinx。本轮四个仓库均为新题。两轮分别按仓库分层配对抽样后再相减，区间反映题目差异。每组只跑一次，无法分离任务构成、时间或模型随机性的影响。</p>
<h3 style="margin-top:24px">新题分仓库结果</h3><p class="note">每格为相对本仓库基线的节省率及通过数。</p>
<div class="wrap"><table><thead><tr><th>项目</th><th>题数</th><th>基线通过</th><th>只改预览</th><th>只加提示</th><th>两项同时开</th></tr></thead><tbody>{''.join(data)}</tbody></table></div>
</section>"""


def render(folder, output, verified):
    data = read(folder/"final_info.json")
    previous = read(HERE.parent/"live/evidence/final_info.json")
    stability = read(folder/"stability.json")
    rows = list(map(decode,read_csv(folder/"episodes.csv")))
    tests = read_csv(folder/"checks.csv")
    require(verified == sum(x["submitted"] for x in rows), "Unverified judgments")
    clean = [x for x in rows if not x["transport"] and not x["issue"].startswith("psf__")]
    data["no_requests"] = compare(clean)
    payload = dict(summary=data, episodes=rows, tests=tests, verified=verified, model="gpt-6-luna")
    text = (HERE.parent/"live/report.html").read_text(encoding="utf8")
    text = text.replace("补丁预览与搜索提示","新题复验")
    text = text.replace("新题复验，能省多少？","36 道新题的成本与通过率")
    text = text.replace("18 题来自已有的开发样本","36 题来自新题集").replace("llm-router-3 已从","独立进程已从")
    text = text.replace("原始日志独立复核","原始日志复核")
    text = text.replace(".replace('astropy','Astropy')", ".replace('django','Django').replace('sympy','SymPy').replace('matplotlib','Matplotlib').replace('psf','Requests')")
    text = text.replace('<section id="pairview">',comparisons(data,previous,stability)+'<section id="pairview">')
    # The full population always remains the primary result. In the absence of
    # interruptions the legacy three tabs are identical, so show only one of them.
    complete = '<button data-mode="complete">补齐后</button>'
    sensitivity = '<button data-mode="no_requests">去掉 Requests</button>'
    if data["ledger"]["missing"] == 0:
        start = text.index(complete)
        end = text.index("</nav>", start)
        text = text[:start] + '<button data-mode="complete">全部 36 题</button>' + sensitivity + text[end:]
        text = text.replace('complete:"补齐后"', 'complete:"全部 36 题"')
        text = text.replace("只补齐传输中断。到限、空提交和测试失败均保留。", "所有组均无传输中断，保留官方判分。")
        text = text.replace("带 * 的结果来自中断后的独立补跑。", "")
        begin = text.index("$('account').textContent=")
        end = text.index("\n", begin)
        account = """$('account').textContent='当前范围内，组合组平均每次请求的费用从 '+usd(b.nano/b.calls,7)+' 变为 '+usd(t.nano/t.calls,7)+'。全部 '+S.ledger.episodes+' 次运行共 '+S.ledger.calls+' 次请求，按实测用量折算 '+usd(S.ledger.known_nano,9)+'。'"""
        text = text[:begin] + account + text[end:]
    else:
        text = text.replace(complete, complete+sensitivity)
    text = text.replace("const modes={", 'const modes={no_requests:"去掉 Requests",')
    text = text.replace(".filter(r=>mode==='first'?", ".filter(r=>mode==='no_requests'?!r.transport&&!r.issue.startsWith('psf__'):mode==='first'?")
    text = text.replace("$('limits').textContent=mode==='first'?", "$('limits').textContent=mode==='no_requests'?'敏感性分析剔除 Requests 的全部四题，其余 32 题完全配对。下方跨轮比较固定使用完整样本。':mode==='first'?")
    note = "部分 Requests 官方回归测试出现证书校验错误。主结果保留原判分，可切换至去掉该项目后的 32 题检查结论。"
    text = text.replace('<div class="metrics"', f'<p class="note">{note}</p><div class="metrics"')
    text = text.replace("__DATA__",json.dumps(payload,ensure_ascii=False,separators=(",",":")).replace("<","\\u003c"))
    output.write_text(text, encoding="utf8")


if __name__ == "__main__":
    source, parsed, folder = map(Path,sys.argv[1:])
    render(folder, folder/"index.html", confirmed(source, parsed))
