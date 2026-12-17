"use strict";
const $=id=>document.getElementById(id);
const {cases,stats,history:archive}=JSON.parse($('evidence').textContent);
const names={low:'固定 Low',ladder:'Effort Ladder',session:'Session Policy',none:'固定 None',medium:'固定 Medium',high:'固定 High'};
const keys=Object.keys(names), dyn=['ladder','session'], fixed=['none','low','medium','high'];
const color={session:'#2049ce',ladder:'#00786d',medium:'#365780',high:'#536987',low:'#526887',none:'#526887'};
const num=x=>x.toLocaleString('en-US'),usd=(n,k=6)=>'$'+(n/1e9).toFixed(k),pct=(n,k=2)=>n.toFixed(k)+'%';
const esc=v=>String(v).replace(/[&<>"']/g,s=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[s]));
const total=(a,subset=cases)=>subset.reduce((t,c)=>{for(const [k,v] of Object.entries(c.arms[a])) t[k]=(t[k]||0)+v;return t},{});
const totals=Object.fromEntries(keys.map(k=>[k,total(k)]));
const passed=(c,a)=>c.arms[a].solved,rate=(a,set=cases)=>pct(total(a,set).solved/set.length*100,0);
const pairs=(a,b,set=cases)=>{
 const score=(x,y)=>set.filter(c=>passed(c,a)===x&&passed(c,b)===y);
 return {win:score(1,0),loss:score(0,1),fail:score(0,0),pass:score(1,1)}
};
const shift=(c,a)=>c.steps[a].some(s=>s[4]!==0);
function change(value,suffix,cheaper=false,decimals=0){
 const n=Number(value.toFixed(decimals));
 if(!n)return '<span>持平</span>';
 const good=cheaper?n<0:n>0;
 return `<span class="change ${good?'gain':'loss'}">${n>0?'+':'−'}${Math.abs(n).toFixed(decimals)}${suffix}</span>`
}
const costDelta=(a,b)=>change(100*(totals[a].nano/totals[b].nano-1),'%',true,2);
function table(head,rows,classes=[],label='数据表'){
 return `<div class="scroll" tabindex="0" role="region" aria-label="${esc(label)}"><table><thead><tr>${head.map(x=>`<th scope="col">${x}</th>`).join('')}</tr></thead><tbody>${rows.map((r,i)=>`<tr class="${classes[i]||''}">${r.map(x=>`<td>${x}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`
}
const armLabel=a=>`<button data-pick="${a}" class="arm" title="选择${names[a]}作为研究方案"><i class="${dyn.includes(a)?'diamond':'dot'}" style="--c:${color[a]}"></i>${names[a]}</button>`;
let method='session',base='medium',view='score',page=0,printing=false;
for (let id of ['method','base','ca','cb']){
 const entry=$(id),isMethod=id==='method'||id==='ca';
 const list=['session','ladder','low','medium','high','none'];
 entry.innerHTML=list.map(a=>`<option value="${a}">${names[a]}</option>`).join('');
 entry.onchange=()=>choose(entry.value,isMethod);
}
function choose(value,isMethod=true){
 if(value===(isMethod?base:method)) [method,base]=[base,method];
 else if(isMethod)method=value;
 else base=value;
 synchronize()
}
function synchronize(){
 $('method').value=$('ca').value=method;
 $('base').value=$('cb').value=base;
 draw();compare();tables();matrix(true)
}
$('swap').onclick=()=>choose(base);
$('reset').onclick=()=>{method='session';base='medium';synchronize()};
$('caseLink').onclick=()=>{$('filter').value='diff';$('find').value='';matrix(true)};
function draw(){
 const w=Math.floor($('plot').getBoundingClientRect().width);
 if(!w)return;
 const small=w<490,h=small?254:Math.max(274,Math.min(w*.415,328));
 const x0=small?38:48,x1=w-12,y0=26,y1=h-39;
 const x=n=>x0+(n/1e9-.1)/.65*(x1-x0),y=r=>y1-(r-78)/18*(y1-y0);
 let g=`<svg viewBox="0 0 ${w} ${h}" xmlns="http://www.w3.org/2000/svg" style="font-size:${small?10.5:12}px" aria-label="横轴为每组五十题估算美元费用，纵轴为通过率">`;
 const tx=(x,y,s,align='start',fill='#5c708a',weight=450,size=0)=>`<text x="${x}" y="${y}" text-anchor="${align}" fill="${fill}" font-weight="${weight}" ${size?'font-size="'+size+'"':''}>${s}</text>`;
 const line=(x,y,u,v,stroke='#dce4ef',dash='')=>`<path d="M${x} ${y}L${u} ${v}" fill="none" stroke="${stroke}" stroke-dasharray="${dash}"/>`;
 for(const value of [80,84,88,92,96])g+=line(x0,y(value),x1,y(value))+tx(x0-10,y(value)+4,value+'%','end');
 for(const value of [1,2,3,4,5,6,7]){
  let u=x(value*1e8);g+=line(u,y0,u,y1,'#e2e9f3','3 4')+tx(u,y1+19,'$0.'+value,'middle')
 }
 g+=tx(x1,h-1,'50 题总费用（美元）','end');
 for(const a of [...keys.filter(a=>a!==method&&a!==base),base,method]){
  const t=totals[a],X=x(t.nano),Y=y(t.solved*2),sel=a===method,ref=a===base;
  const c=sel?color[a]:ref?'#284e72':color[a],d=dyn.includes(a);
  const atTop=['medium','high'].includes(a);
  const label=d?names[a]:names[a].slice(3);
  const anchor=atTop?(a==='high'?'end':'middle'):'start';
  const dx=atTop?(a==='high'?2:0):13;
  const dy=atTop?-13:4;
  const size=small?11:13;
  const name=label+' '+t.solved*2+'%';
  const estimated=size*(name.length*.55);
  const hitStart=anchor==='end'?-estimated:anchor==='middle'?-estimated/2:-11;
  g+=`<g class="point" role="button" aria-pressed="${sel}" aria-label="${names[a]}，通过率 ${t.solved*2}%，费用 ${usd(t.nano)}" tabindex="0" data-pick="${a}"><title>${names[a]}　${t.solved}/50　${usd(t.nano)}</title>`;
  if(sel||ref)g+=`<circle cx="${X}" cy="${Y}" r="11" fill="${c}" opacity=".12"/><circle cx="${X}" cy="${Y}" r="10" fill="none" stroke="${c}" opacity=".32"/>`;
  g+=`<circle class="ring" cx="${X}" cy="${Y}" r="12" stroke="${c}" fill="none"/>`;
  g+=d?`<rect x="${X-5.8}" y="${Y-5.8}" width="11.6" height="11.6" rx="2" fill="${c}" transform="rotate(45 ${X} ${Y})"/>`:`<circle cx="${X}" cy="${Y}" r="5.5" fill="${c}" stroke="white" stroke-width="1.5"/>`;
  g+=tx(X+dx,Y+dy,name,anchor,c,sel||d?700:600,size);
  g+=`<rect x="${X+hitStart}" y="${Y+(atTop?-26:-11)}" width="${estimated+25}" height="${atTop?35:22}" fill="transparent"/></g>`
 }
 $('plot').innerHTML=g+'</svg>';
}
function compare(){
 const t=totals[method],b=totals[base],p=pairs(method,base);
 const matched=[p.pass.length,p.win.length,p.loss.length,p.fail.length],labels=['均通过','仅方案','仅对照','均未过'];
 $('verdict').innerHTML=`<div class="metric"><div><span>通过率 · ${t.solved}/50</span><strong>${2*t.solved}%</strong>${change((t.solved-b.solved)*2,' 个百分点')}</div><div><span>50 题总费用</span><strong title="${usd(t.nano)}">${usd(t.nano,4)}</strong>${costDelta(method,base)}</div></div>
 <div class="balance" aria-hidden="true">${matched.map(n=>`<i style="flex:${n};${n?'':'display:none'}"></i>`).join('')}</div><div class="match-labels">${matched.map((n,i)=>`<span>${labels[i]} <b>${n}</b></span>`).join('')}</div>`;
 $('caseLink').innerHTML=`查看 ${p.win.length+p.loss.length} 道结果不同的题 <span>↓</span>`
}
function tables(){
 const rowStyle=keys.map(a=>a===method?'pick':a===base?'reference':'');
 const report={
 score:[['策略','通过题数','通过率','模型请求','总 Token','总费用','均费 / 题','相对 '+names[base]+' 费用'],keys.map(a=>{
  const t=totals[a];return [armLabel(a),t.solved+'/50',rate(a),num(t.calls),num(t.prompt+t.output),usd(t.nano),usd(t.nano/50),a===base?'对照组':costDelta(a,base)]
 })],
 tokens:[['策略','输入 Token','缓存读','缓存写','缓存读占输入','输出 Token','其中推理','总 Token'],keys.map(a=>{
  const t=totals[a];return [armLabel(a),num(t.prompt),num(t.hit),num(t.write),pct(t.hit/t.prompt*100),num(t.output),num(t.reasoning),num(t.output+t.prompt)]
 })],
 pairs:[['策略','对照组','独赢','独输','均通过','均未通过','通过率差','费用变化'],keys.map(a=>{
  const p=pairs(a,base);return [armLabel(a),names[base],p.win.length,p.loss.length,p.pass.length,p.fail.length,change((p.win.length-p.loss.length)*2,' 个百分点'),a===base?'对照组':costDelta(a,base)]
 })]
 };
 $('tables').innerHTML=(printing?Object.keys(report):[view]).map(k=>table(...report[k],rowStyle,'六组对比')).join('');
 document.querySelectorAll('[data-view]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.view===view)));
}
$('views').onclick=e=>{if(e.target.dataset.view){view=e.target.dataset.view;tables()}};
const scale=()=>'<div class="scale">'+['low','medium','high'].map(a=>`<span><i class="${a}"></i>${names[a].slice(3)}</span>`).join('')+'</div>';
function trace(c,a,detail=false){
 const ss=c.steps[a],t=c.arms[a];
 const reasons={failed_test:'测试失败',format_retry:'格式重试',hold:'保持',opening:'开局',repeated_errors:'多次错误',unattributed_or_environment:'环境或无法归因',utility_effort_up:'效用升档',utility_keep:'效用保持'};
 const issues={normal:'正常',error:'出错',unknown:'未知',search:'搜索为空',missing:'缺少工具'};
 const status=s=>s[5]?s[5].split(',').map(x=>issues[x]).join('、'):'—';
 return `<div class="trace"><div class="trace-head"><b>${names[a]}</b><span>${t.calls} 次请求　${usd(t.nano)}　${t.solved?'通过':'未通过'}</span></div>
 <div class="track">${ss.map(s=>`<span title="第 ${s[0]} 步，第 ${s[1]} 次尝试 · ${s[2]} · ${reasons[s[3]]} · ${usd(s[7])}" class="${s[2]} ${s[1]>1?'retry':''}">${s[0]}${s[1]>1?'*':''}</span>`).join('')}</div>
 ${detail?`<details class="case-data"><summary>每次请求的换档原因与费用</summary>${table(['步骤','尝试','档位','是否换档','工具结果','决策依据','结束标记','费用'],ss.map(s=>[s[0],s[1],s[2],s[4]>0?'升级':s[4]<0?'降级':'—',status(s),reasons[s[3]],s[8],usd(s[7],9)]))}</details>`:''}</div>`
}
function chapters(){
 const t=totals.high;
 $('highTable').innerHTML=table(['方案','通过率','请求','总 Token','缓存读占比','总费用'],[['固定 High','47/50（94%）',num(t.calls),num(t.prompt+t.output),pct(t.hit/t.prompt*100),usd(t.nano)]]);
 $('fixedTable').innerHTML=table(['固定档位','通过率','请求','推理 Token','总费用','相对 High 费用'],fixed.map(a=>[names[a].slice(3),rate(a),num(totals[a].calls),num(totals[a].reasoning),usd(totals[a].nano),a==='high'?'对照组':costDelta(a,'high')]));
 $('replayTable').innerHTML=table(['回放策略','匹配路径','题内换档','历史通过率','历史请求','历史费用'],[...dyn,'mom'].map((a,i)=>{const k=i===2?'high':'low';return [names[a]||'MoM V1 Balance',names[k],0,rate(k),num(totals[k].calls),usd(totals[k].nano)]}));
 $('moves').innerHTML=table(['策略','通过率','费用','换档题数','升 / 降','到达 High','重试','决策中位 / P95'],dyn.map(a=>{const d=stats[a];return [names[a],rate(a),usd(totals[a].nano),d.changed+'/50',d.up+' / '+d.down,d.high+' 题',d.retry,d.median+' / '+d.p95.toFixed(3)+' ms']}));
 $('allocation').innerHTML=`<div class="allocation"><h4>不同档位的请求分布</h4>${scale()}${dyn.map(a=>`<div class="trace-head"><b>${names[a]}</b><span>共 ${totals[a].calls} 次</span></div><div class="stripe">${['low','medium','high'].map(k=>stats[a].levels[k]?`<span class="${k}" style="flex:${stats[a].levels[k]}">${stats[a].levels[k]}</span>`:'').join('')}</div>`).join('')}</div>`;
 $('example').innerHTML=scale()+dyn.map(a=>trace(cases[46],a)).join('')+'<p class="caption">格内数字是执行步骤，星号表示同一步格式重试。</p>';
 const groups=[];
 for (const a of dyn)for(const changed of [true,false]){
  const part=cases.filter(c=>shift(c,a)===changed),r=total(a,part),b=total('low',part),p=pairs(a,'low',part);
  groups.push([names[a],changed?'换过档':'全程 Low',r.solved+'/'+part.length,b.solved+'/'+part.length,p.win.length+' / '+p.loss.length,usd(r.nano),usd(b.nano)])
 }
 $('subgroups').innerHTML=table(['策略','分组','动态通过','同题 Low','独赢 / 独输','动态费用','Low 费用'],groups);
 const sub=cases.filter(c=>![26,36].includes(c.i));
 $('sensitivity').innerHTML='<b>同时剔除第 26、36 题的复核</b>'+table(['方案','通过题数','通过率','48 题费用'],keys.map(a=>{const r=total(a,sub);return [names[a],r.solved+'/48',pct(r.solved/48*100),usd(r.nano)]}));
}
function selection(){
 const q=$('find').value.toLowerCase().trim(),filter=$('filter').value;
 return cases.filter(c=>{
  const x=passed(c,method),y=passed(c,base);
  const match=!q||(/^\d+$/.test(q)?c.i===Number(q):(c.repo+' '+c.id).toLowerCase().includes(q));
  return match&&({all:true,diff:x!==y,win:x>y,loss:x<y,fail:!(x||y),pass:x&&y})[filter]
 })
}
function matrix(reset=false){
 if(reset)page=0;
 const subset=selection(),max=Math.max(Math.ceil(subset.length/10),1);
 page=Math.min(page,max-1);
 const visible=printing?subset:subset.slice(page*10,page*10+10);
 const pass=x=>x?'<strong class="gain">通过</strong>':'<strong class="loss">未通过</strong>';
 const rows=visible.map(c=>{
  const a=c.arms[method],b=c.arms[base];
  return [`<button class="case-title" data-case="${c.i}" aria-expanded="false"><span>＋</span>${String(c.i).padStart(2,'0')}</button>`,esc(c.repo),pass(a.solved),pass(b.solved),usd(a.nano),usd(b.nano),change(100*(a.nano/b.nano-1),'%',true,1)]
 });
 $('matrix').innerHTML=rows.length?table(['题号','仓库',names[method],names[base],'研究方案费用','对照组费用','费用差'],rows,[],'逐题结果')+'<div id="focus"></div>':'<p>没有符合条件的题目。可更换筛选条件或清空搜索。</p>';
 $('page').textContent=(page+1)+' / '+max;
 $('back').disabled=!page;$('next').disabled=page>=max-1;
 $('csv').disabled=!rows.length;
 $('count').textContent=`共 ${subset.length} 题　${names[method]} 通过 ${total(method,subset).solved||0} 题，${names[base]} 通过 ${total(base,subset).solved||0} 题`;
}
$('matrix').onclick=e=>{
 const btn=e.target.closest('button[data-case]');if(!btn)return;
 const prior=$('matrix').querySelector('[aria-expanded="true"]');
 if(prior){prior.setAttribute('aria-expanded','false');prior.querySelector('span').textContent='＋';prior.closest('tr').classList.remove('open-row');$('focus').innerHTML='';if(prior===btn)return}
 btn.setAttribute('aria-expanded','true');btn.querySelector('span').textContent='−';btn.closest('tr').classList.add('open-row');
 const c=cases[Number(btn.dataset.case)];
 $('focus').innerHTML=`<div class="detail"><div class="bar"><h4>第 ${c.i} 题 · ${esc(c.repo)}</h4><button id="close" class="link">收起明细</button></div>
 <p class="caption" style="overflow-wrap:anywhere">${esc(c.id)}</p>
 ${table(['方案','判分','请求','输入','输出','推理','缓存读','费用'],keys.map(a=>{
   const t=c.arms[a];return [names[a],t.solved?'通过':'未通过',t.calls,num(t.prompt),num(t.output),num(t.reasoning),num(t.hit),usd(t.nano)]}))}
 ${scale()}${dyn.map(a=>trace(c,a,true)).join('')}<p class="caption">星号表示该步的格式重试。工具结果来自本次请求之前已执行的调用。</p></div>`;
 $('close').onclick=()=>{btn.click();btn.focus()};
 $('focus').scrollIntoView({block:'start'});
};
$('back').onclick=()=>{page--;matrix()};$('next').onclick=()=>{page++;matrix()};
$('filter').onchange=()=>matrix(true);$('find').oninput=()=>matrix(true);
$('csv').onclick=()=>{
 const data=[['题号','实例','方案','通过','请求','输入Token','输出Token','推理Token','缓存读取','缓存写入','估算美元','换档步骤']];
 for(const c of selection())for(const a of [method,base]){
  const t=c.arms[a];
  data.push([c.i,c.id,names[a],t.solved,t.calls,t.prompt,t.output,t.reasoning,t.hit,t.write,(t.nano/1e9).toFixed(9),
   (c.steps[a]||[]).filter(s=>s[4]).map(s=>s[0]+'.'+s[1]+' '+s[2]).join(' / ')])
 }
 const raw=data.map(row=>row.map(x=>'"'+String(x).replaceAll('"','""')+'"').join(',')).join('\r\n');
 const link=document.createElement('a');link.download=`Luna-${method}-${base}.csv`;
 link.href=URL.createObjectURL(new Blob(['\ufeff',raw],{type:'text/csv;charset=utf-8'}));link.click();
 setTimeout(()=>URL.revokeObjectURL(link.href),3000)
};
const topics=[...new Set(archive.map(r=>r.topic))];
topics.forEach(t=>$('topic').add(new Option(t,t)));
function renderHistory(){
 const term=$('search').value.toLowerCase().trim(),topic=$('topic').value;
 const list=archive.filter(r=>(!topic||r.topic===topic)&&[r.topic,r.id,r.title,r.scope,r.why,r.how,r.result].join(' ').toLowerCase().includes(term));
 $('matches').textContent=list.length?`找到 ${list.length} 项记录，展开标题查看实验方法、结果表格和结论。`:'没有符合条件的记录。请尝试其他关键词。';
 $('records').innerHTML=topics.map(t=>{
  const members=list.filter(r=>r.topic===t);if(!members.length)return '';
  return `<h3 class="old-topic">${esc(t)}</h3>`+members.map(r=>`<details class="old" id="archive-${r.id}" ${list.length===1?'open':''}><summary>${esc(r.title)}<small>${esc(r.scope)}</small></summary>
  <div class="old-body"><p class="finding"><b>结论</b>${esc(r.result)}</p><p><b>目的</b>${esc(r.why)}</p><p><b>方法</b>${esc(r.how)}</p>
  ${r.body.map(([type,v])=>type==='table'?table(v[0].map(esc),v.slice(1).map(row=>row.map(esc)),[],r.title):type==='summary'?`<h4>${esc(v)}</h4>`:`<p>${esc(v)}</p>`).join('')}
  <p class="info">${esc(r.source)}</p><a class="source" href="../routefm-150/experiments.html#${r.id}">早期原记录 ↗</a></div></details>`).join('');
 }).join('')
}
$('topic').onchange=renderHistory;$('search').oninput=renderHistory;
$('clear').onclick=()=>{$('topic').value=$('search').value='';renderHistory()};
function jumpToItem(){
 const target=location.hash.slice(1);
 if(!target)return;
 const record=archive.find(x=>x.id===target||'archive-'+x.id===target);
 if(record){$('clear').click();const el=$('archive-'+record.id);el.open=true;el.scrollIntoView()}
}
window.addEventListener('hashchange',jumpToItem);
function choosePoint(e){
 const el=e.target.closest('[data-pick]');if(!el)return;
 choose(el.dataset.pick);
 if(e.type==='keydown')$('plot').querySelector('[data-pick="'+method+'"]').focus({preventScroll:true})
}
$('overview').addEventListener('click',choosePoint);
$('plot').addEventListener('keydown',e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();choosePoint(e)}});
function active(){
 for(const nav of document.querySelectorAll('nav')){
  const links=Array.from(nav.children);
  const current=links.filter(link=>$(link.hash.slice(1)).getBoundingClientRect().top<150).pop()||links[0];
  links.forEach(link=>link.classList.toggle('active',link===current))
 }
}
window.addEventListener('scroll',active,{passive:true});
$('print').onclick=()=>window.print();
let closed=[];
window.addEventListener('beforeprint',()=>{printing=true;tables();matrix();closed=[...document.querySelectorAll('details:not([open])')];closed.forEach(x=>x.open=true);draw()});
window.addEventListener('afterprint',()=>{closed.forEach(x=>x.open=false);printing=false;tables();matrix();draw()});
synchronize();chapters();renderHistory();jumpToItem();active();
let previousWidth=0;
new ResizeObserver(entries=>{const w=entries[0].contentRect.width;if(w!==previousWidth){previousWidth=w;draw()}}).observe($('plot'));
