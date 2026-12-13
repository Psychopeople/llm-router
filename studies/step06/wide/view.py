"""Generate a self-contained paired cost explorer from the audited CSVs."""
import argparse
import csv
import json
from pathlib import Path

from .cohort import allocation
from .compare import load_pairs


def render(folder):
    pairs = load_pairs(folder / "episodes.csv")
    if [p.issue for p in pairs] != [c["issue"] for c in allocation()]:
        raise ValueError("Unverified cohort or row order")
    with (folder / "interrupted.csv").open(encoding="utf8") as f:
        failures = list(csv.DictReader(f))
    affected = {r["issue"] for r in failures}
    overhead = sum(int(r["nano"] or 0) for r in failures)
    data = [dict(repo=p.repo.split("__")[1], id=p.issue.rsplit("-", 1)[1],
                 first=p.first, retry=p.issue in affected, a=p.cost2, b=p.cost3,
                 x=p.pass2, y=p.pass3) for p in pairs]
    return PAGE.replace("@DATA@", json.dumps(data, separators=(",", ":")).replace("<", r"\u003c")).replace(
        "@LOSS@", f"{overhead / 1e9:.6f}")


PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
<title>DevSkills · 逐题成本与通过结果</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f5f7f6;color:#172f36;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1100px;margin:0 auto;padding:36px 4%}
h1{font-size:clamp(24px,4vw,36px);margin:5px 0}p{margin:6px 0 13px}small,footer,.dim{color:#50666e}
header{border-top:5px solid #176d66;padding:20px 0 0}header small{letter-spacing:.12em;font-weight:bold}
#metrics{display:grid;grid-template-columns:repeat(4,1fr);margin:18px 0;gap:1px;background:#d8e3e1;border:1px solid #d8e3e1}
#metrics div{background:white;padding:12px 16px}strong{display:block;font-size:24px;font-weight:650}
nav{display:flex;align-items:center;flex-wrap:wrap;gap:10px;margin:14px 0}
select,button{font:inherit;color:inherit;background:white;border:1px solid #b7c9c9;border-radius:5px;padding:6px 9px;cursor:pointer}button:hover{background:#e6f3ef}
.sheet{background:white;overflow:auto;border:1px solid #d8e3e1}
table{border-collapse:collapse;width:100%;white-space:nowrap;text-align:right}
td,th{padding:9px 10px;border-bottom:1px solid #e2e8e6}
td:first-child,th:first-child{text-align:left}th{background:#eaf0ee;color:#41585d;font-size:13px}tbody tr:hover{background:#f3f8f7}
.ok{color:#08685f}.miss{color:#a14324}.bar{width:24%;min-width:160px}
.track{display:block;position:relative;height:13px;background:linear-gradient(to right,transparent 49.7%,#94a4a5 49.7%,#94a4a5 50.3%,transparent 50.3%)}
i{position:absolute;height:100%;border-radius:2px}footer{font-size:13px;margin-top:18px}
@media(max-width:720px){main{padding:18px 12px}#metrics{grid-template-columns:repeat(2,1fr)}td,th{padding:7px}}
</style></head><body><main>
<header><small>STEP 06　 /　 SWE-BENCH VERIFIED　 /　 24 题配对复测</small>
<h1>加入 DevSkills 后，哪些题更省钱？</h1>
<p>P2 使用 mini-SWE-agent 官方模板。P3 额外加入 DevSkills 适配文本。每题每组各取一次完整运行。</p></header>
<nav>
<select id="repo" aria-label="仓库"><option value="">全部仓库</option></select>
<select id="first" aria-label="执行顺序"><option value="">两种顺序</option><option value="P2">P2 先跑</option><option value="P3">P3 先跑</option></select>
<select id="retry" aria-label="中断记录"><option value="">全部题目</option><option value="0">无中断</option><option value="1">有补跑</option></select>
<select id="order" aria-label="排序"><option value="saving">按节省金额排序</option><option value="bill">按两组总成本排序</option><option value="result">通过结果不同的题优先</option></select>
<button id="reset">重置</button></nav>
<section id="metrics" aria-live="polite"></section>
<p id="summary"></p>
<div class="sheet"><table><thead><tr><th>题目</th><th>先跑</th><th>P2 费用与结果</th><th>P3 费用与结果</th><th style="text-align:center">← 多花　｜　节省 →</th><th>P3 节省额</th></tr></thead><tbody id="body"></tbody></table></div>
<footer>✓ 通过　× 未通过　* 曾补跑。金额以美元计，柱长按全表最大绝对差统一缩放。计算使用未舍入金额。节省率以 P2 总费用为分母。<br>
本页按网关回执和统一单价估算完整运行的费用。另有全批次中断费用 $@LOSS@，不随筛选变化。每题仅配对一次，小分组用于查找差异，不能据此判断总体稳定性。</footer>
</main><script>
const data=@DATA@, by=id=>document.getElementById(id);
for(const repo of [...new Set(data.map(d=>d.repo))].sort())by('repo').add(new Option(repo,repo));
const maxDiff=Math.max(1,...data.map(d=>Math.abs(d.a-d.b)));
const money=x=>'$'+(x/1e9).toFixed(6), signed=x=>(x>0?'+':'')+x.toFixed(1);
const verdict=x=>x?'<b class="ok">✓</b>':'<b class="miss">×</b>';
const metric=(label,value,sub)=>'<div><small>'+label+'</small><strong>'+value+'</strong>'+sub+'</div>';
function draw(){
 let rows=data.filter(d=>['repo','first','retry'].every(k=>!by(k).value||by(k).value===String(k==='retry'?+d[k]:d[k])));
 const sort={saving:d=>d.a-d.b,bill:d=>d.a+d.b,result:d=>Math.abs(d.x-d.y)}[by('order').value];
 rows.sort((x,y)=>sort(y)-sort(x));const n=rows.length;
 const sum=k=>rows.reduce((s,d)=>s+d[k],0),a=sum('a'),b=sum('b'),x=sum('x'),y=sum('y');
 const count=f=>rows.filter(f).length;
 by('metrics').innerHTML=n?metric('P2 官方模板',money(a),x+' / '+n+' 通过')+metric('P3 加入 DevSkills',money(b),y+' / '+n+' 通过')+
 metric('P3 节省率',signed(100*(a-b)/a)+'%',count(d=>d.b<d.a)+' / '+n+' 题更便宜')+
 metric('通过率变化',signed(100*(y-x)/n)+' 个百分点','通过题数变化 '+(y-x)):'';
 by('summary').textContent=n?'两组都过 '+count(d=>d.x&&d.y)+' 题　·　只有 P2 过 '+count(d=>d.x&&!d.y)+' 题　·　只有 P3 过 '+count(d=>d.y&&!d.x)+' 题　·　两组都没过 '+count(d=>!d.x&&!d.y)+' 题':'当前筛选没有题目。';
 by('body').innerHTML=rows.map(d=>{
  const z=d.a-d.b,w=50*Math.abs(z)/maxDiff;
  return '<tr><td>'+d.repo+' #'+d.id+(d.retry?' *':'')+'</td><td class="dim">'+d.first+'</td><td>'+money(d.a)+' '+verdict(d.x)+'</td><td>'+money(d.b)+' '+verdict(d.y)+'</td>'+
  '<td class="bar"><span class="track"><i style="width:'+w+'%;left:'+(z<0?50-w:50)+'%;background:'+(z>=0?'#10766b':'#c3643a')+'"></i></span></td>'+
  '<td class="'+(z>=0?'ok':'miss')+'">'+(z<0?'−':z>0?'+':'')+money(Math.abs(z))+'</td></tr>';
 }).join('');
}
document.querySelectorAll('select').forEach(s=>s.onchange=draw);
by('reset').onclick=()=>{document.querySelectorAll('select').forEach(s=>s.selectedIndex=0);draw()};
draw();
</script></body></html>
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    (args.folder / "comparison.html").write_text(render(args.folder), encoding="utf8", newline="\n")
