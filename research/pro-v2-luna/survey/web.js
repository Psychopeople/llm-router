"use strict";
const $=id=>document.getElementById(id);
const {top:result,spending_note,time_note,alignment,service_note,utility_note,utility_rows,overlap_note,stage_note,deadline_note,cache_note,match_note,impact,groups,armlist:methods,history:prior,names,info,stats,comparisons,seq,traces,cases,pairs}=JSON.parse($("data").textContent);
const fx=(n,d=1)=>n==null?"—":Number(n).toLocaleString("zh-CN",{minimumFractionDigits:d,maximumFractionDigits:d});
const currency=(n,d=6)=>n==null?"—":"$"+fx(n/1e9,d);
const mark=r=>r?.unpriced?"†":"";
const cost=(r,d=6)=>currency(r?.nano,d)+mark(r);
const ln=n=>fx(n,0);
const plus=(x,d=1)=>(x>0?"+":"")+fx(x,d);
const link=(id,method=true)=>'<button type="button" class="linkbtn" data-arm="'+id+'">'+(method?'<span class="project">'+info[id].project+'</span>':"")+names[id]+'</button>';
const opts=list=>list.map(([v,s])=>'<option value="'+v+'">'+s+'</option>').join("");
const nr=i=>String(i+1).padStart(2,"0");
const tiny=t=>t.replace(/^instance_/,"").replace(/-[0-9a-f]{35,}.*$/,"").replace("__","/");
const pct=(a,b)=>b?fx(a/b*100)+"%":"—";
const cell=(s,c="")=>'<td class="'+c+'">'+s+'</td>';
const row=(s,c="")=>'<tr class="'+c+'">'+s+'</tr>';
const compare=(id,ref)=>comparisons.find(r=>r.arm===id&&r.baseline===ref);
const relations={both:"都通过",won:"本组独解",lost:"对照独解",neither:"都未通过",timeout:"判分超时，无官方分数",unavailable:"等待判分"};
const directions={up:"升档",down:"降档",stay:"保持"};
const level={low:"Low",medium:"Medium",high:"High"};
const signed=x=>x>0?"good":x<0?"bad":"";
let method=result.arm;
let chosenCase=(Object.keys(pairs[method]||{}).map(Number).find(i=>pairs[method][i].solved!==pairs.medium[i].solved)??0);
let chosenStep=0;
let mode="usd";
let shown=methods.filter(a=>groups[a]);
$("base").innerHTML=opts(["medium","session","low","high"].map(a=>[a,names[a]]));
$("method").innerHTML=opts(shown.map(a=>[a,info[a].project+" / "+names[a]]));
$("task").innerHTML=opts(cases.map((id,i)=>[i,nr(i)+"  "+tiny(id)]));
for(const phrase of result.title.split(/(?<=，)/)){
 const part=document.createElement("span");
 part.textContent=phrase;
 $("title").append(part);
}
$("conclusion").textContent=result.text;
$("economy").textContent=result.economy;
$("utility").hidden=!utility_rows.length;
$("utility-note").textContent=utility_note;
$("utility-rows").innerHTML=utility_rows.map(([label,...x])=>row('<th scope="row">'+label+'</th>'+x.map(n=>cell(n)).join(""))).join("");
$("alignment").hidden=!alignment.length;
$("service-note").textContent=service_note;
$("service-note").hidden=!service_note;
$("alignment-rows").innerHTML=alignment.map(v=>row('<th scope="row">'+link(v.arm)+'</th>'+
 cell(v.aspect)+cell(v.finding)+cell('<a href="'+v.file+'" aria-label="'+v.name+'逐条记录">CSV</a>'))).join("");
$("overlap").hidden=!overlap_note;
$("overlap-note").textContent=overlap_note;
for(const v of stats.overlap.uncovered||[]){
 const btn=document.createElement("button");
 const arm=v.passed.find(a=>methods.includes(a))||methods[0];
 btn.className="linkbtn";btn.type="button";btn.dataset.method=arm;btn.dataset.case=String(v.index);
 btn.textContent=nr(v.index)+"  "+tiny(cases[v.index])+" ↗";
 btn.title="查看"+names[arm]+"的请求轨迹";
 $("overlap-actions").appendChild(btn);
}
$("scale").innerHTML='<div class="scalebar">'+[0,10,20,30,40].map(n=>'<span>'+nr(n)+' – '+nr(n+9)+'</span>').join("")+'</div>';
function relation(a,b,i){
 const x=pairs[a][i], y=pairs[b][i];
 if(!x||!y)return "unavailable";
 if(x.verification==="verifier_timeout")return "timeout";
 return x.solved?(y.solved?"both":"won"):(y.solved?"lost":"neither");
}
function grid(){
 const ref=$("base").value, order=$("sort").value;
 const list=shown.slice();
 if(order==="solved")list.sort((a,b)=>groups[b].solved-groups[a].solved||groups[a].nano-groups[b].nano);
 if(order==="nano")list.sort((a,b)=>groups[a].nano-groups[b].nano);
 $("grid").innerHTML=list.map(a=>{
  const m=groups[a],c=compare(a,ref);
  const tape=[0,10,20,30,40].map(start=>{
   let bar="";
   for(let i=start;i<start+10;i++){
    const type=relation(a,ref,i);
    const paired=type==="timeout"?(pairs[ref][i].solved?"，计入本组漏解":"，对照也未解决"):"";
    const label=names[a]+" / "+nr(i)+" "+tiny(cases[i])+" / "+relations[type]+paired+(pairs[a][i]?" / "+cost(pairs[a][i]):"");
    bar+='<button class="spot '+type+'" type="button" data-case="'+i+'" data-method="'+a+'" title="'+label+'" aria-label="'+label+'" '+(type==="unavailable"?"disabled":"")+'></button>';
   }
   return "<span>"+bar+"</span>";
  }).join("");
  return row('<th scope="row">'+link(a)+'</th>'+cell(m.solved+"/"+m.n)+cell('<div class="tape">'+tape+'</div>')+
    cell('<span class="good">'+c.wins+'</span> / <span class="bad">'+c.losses+'</span>')+cell(cost(m,4))+
    cell(plus(c.saved_pct)+"%"+mark(c),signed(c.saved_pct))+cell(m.changed),a===method?"current":"");
 }).join("");
 const b=groups[ref];
 $("grid-note").textContent="对照为"+names[ref]+"，通过 "+b.solved+"/"+b.n+"，总费用 "+currency(b.nano)+"。正节省率代表成本更低。† 表示有未计价请求，金额为已知小计，节省率为上限。换档题数只统计同一题里实际变过档的任务。题号按题单顺序从 01 开始，CSV 从 0 开始。";
}
function article(){
 const a=method, d=info[a],r=groups[a],b=$("base").value,c=compare(a,b),o=stats.behavior[a];
 $("method").value=a;
 const change=plus(c.pp)+" 个百分点";
 const hit=x=>x&&x.calls?fx(x.rate)+"%（"+x.calls+" 次）":"无观测";
 const limited=c.unpriced?(c.missing_to_parity_usd?" 未知费用合计达到 $"+c.missing_to_parity_usd+" 时持平。":" 已知部分已达到或超过对照费用。"):"";
 const test=c.baseline==="medium"?d.conclusion:"与"+names[b]+"同题对照，通过率相差 "+change+"，"+(c.unpriced?"按已知金额计算的节省率上限为 ":"费用节省 ")+plus(c.saved_pct)+"%。"+limited;
 $("article").innerHTML='<div><div class="sub">'+d.project+' / '+d.original+'</div><h3>'+d.question+'</h3>'+
  '<p>'+d.method+'</p><p>'+d.adapter+'</p><div class="links"><a href="'+d.url+'">上游项目</a><a href="'+d.link+'">适配细节</a>'+
  (a==="saving"?'<a href="GATE.md">75% 门槛验证</a>':'')+'<a href="#cases">查看请求轨迹</a></div></div>'+
  '<div class="callout"><div class="mini"><strong>通过 '+r.solved+'/'+r.n+'</strong><strong>'+cost(r)+'</strong><strong>升档 '+r.up+' 次，降档 '+r.down+' 次</strong></div>'+
  '<p>'+d.observed+'</p><p>'+test+'</p><p>相对'+names[b]+'的配对 95% 区间<br>通过差 '+plus(c.pp_low)+' 至 '+plus(c.pp_high)+' 个百分点，'+(c.unpriced?'已知部分的节省率 ':'节省率 ')+plus(c.saved_low)+'% 至 '+plus(c.saved_high)+'%</p>'+
  '<p>工具轮缓存读占比　换档 '+hit(o.switch)+'　保持 '+hit(o.stay)+'</p></div>';
 $("print-methods").innerHTML=shown.map(k=>'<article><h3>'+info[k].project+' / '+names[k]+'</h3><p>'+info[k].question+' '+info[k].method+'</p><p>'+info[k].adapter+'</p><p>'+info[k].observed+info[k].conclusion+'</p></article>').join("");
}
function selectMethod(id,nav){
 method=id;chosenStep=0;
 $("grid").querySelectorAll("tr").forEach(tr=>tr.classList.toggle("current",tr.querySelector("[data-arm]").dataset.arm===id));
 article();
 historyLine();
 sequence();
 if(nav)$(nav).scrollIntoView({block:"start"});
}
function historyLine(){
 $("timeline").innerHTML=seq.map(u=>{
  const msg="第 "+u.sequence+" 次，题 "+nr(u.index)+"，"+level[u.effort]+"，"+(u.role==="test"?"探索":"常用")+"，"+(!u.feedback_received?"无判分反馈":u.solved?"通过":"未通过");
  return '<button type="button" class="'+u.effort+'" data-method="adaptive" data-case="'+u.index+'" title="'+msg+'" aria-label="'+msg+'">'+u.sequence+'<br>'+(!u.feedback_received?"—":u.solved?"✓":"×")+'</button>';
 }).join("");
 const trials=seq.filter(x=>x.role==="test").length;
 $("tip").textContent="已选档 "+seq.length+" 次，其中探索 "+trials+" 次，收到 "+seq.filter(x=>x.feedback_received).length+" 次判分反馈。绿色为 Low，蓝色为 Medium，紫色为 High。勾表示通过，叉表示未通过，横线表示无判分反馈。";
}
function inspect(){
 const v=pairs[method][chosenCase], entries=traces[method]?.[chosenCase]||[];
 if(!v||!entries.length){$("inspect").textContent="本题仍在运行。";return;}
 const [step,attempt,lv,why,nano,p,h,o,r,n,us,idle,extra,http,turn,lastInput,gap]=entries[chosenStep];
 const continued=chosenCase===27&&((method==="task"&&step===15)||(method==="complexity"&&step===1))&&attempt===1;
 const verdict=v.verification==="verifier_timeout"?'判分超时，未在限时内解决，无官方分数或反馈。<a href="timeout20.json">核对超时凭据</a>':
  "本题最终"+(v.solved?"通过":"未通过")+"，必测 "+v.passed+" / "+v.required;
 $("inspect").innerHTML='<strong>'+names[method]+'　请求 '+(chosenStep+1)+' / '+entries.length+'　'+level[lv]+'</strong>'+
 '<div><span>步骤 '+step+'，第 '+attempt+' 次尝试</span><span>路由依据 '+why+'</span><span>前一批工具 '+n+' 个</span><span>'+(method==="adaptive"?"执行机取值与取证 ":"路由 ") +fx(us/1000,2)+' 毫秒</span><span>含分类费 '+currency(nano,8)+'</span></div>'+
 '<div><span>输入 '+ln(p)+'</span><span>其中缓存读 '+ln(h)+'</span><span>输出 '+ln(o)+'</span><span>其中推理 '+ln(r)+'</span><span>'+verdict+'</span></div>'+
 (nano==null?"<div>主请求 HTTP "+http+"，未返回用量。"+(extra?"仅能核对本步分类费 "+currency(extra,9)+"。":"中断前仅执行了只读操作，空补丁送交官方判分。")+"</div>":"")+
 (gap!=null?'<div>'+directions[turn]+'　上次输入 '+ln(lastInput)+'，减去本次缓存读取，差值 '+ln(gap)+' Token。</div>':"")+
 (continued?'<div>本地断连后沿用原请求 ID，网关收件一次。<a href="continuation27.json">核对接续记录</a></div>':"")+
 (v.status==="TimeExceeded"?"<div>执行超时，工作区补丁按官方测试判分。</div>":"")+
 (idle!=null?"<div>空闲 "+fx(idle,3)+" 秒，网关会话过期，此次未换档。</div>":"");
}
function sequence(){
 $("task").value=String(chosenCase);
 $("case-id").textContent=cases[chosenCase];
 $("back").disabled=chosenCase<=0;$("next").disabled=chosenCase>=49;
 const max=Math.max(18,...shown.map(a=>traces[a]?.[chosenCase]?.length||0));
 $("sequences").innerHTML=shown.map(a=>{
  const v=pairs[a][chosenCase];
  const steps=traces[a]?.[chosenCase]||[];
  const lane=steps.map(([s,t,l,why,amount],n)=>{
   const label=names[a]+" / 请求 "+(n+1)+" / "+level[l]+" / "+why+" / "+currency(amount);
   return '<button class="turn '+l+(t>1?" retry":"")+(method===a&&n===chosenStep?" selected":"")+'" type="button" data-step="'+n+'" data-method="'+a+'" title="'+label+'" aria-label="'+label+'"></button>';
  }).join("");
  return row('<th scope="row">'+link(a)+'</th>'+cell(!v?"—":v.verification==="verifier_timeout"?"判分超时":v.solved?"通过":"未通过",!v?"":v.solved?"good":"bad")+
   cell('<div class="lane" style="grid-template-columns:repeat('+max+',minmax(0,1fr))">'+lane+'</div>')+
   cell(steps.length||"—")+cell(cost(v)),a===method?"current":"");
 }).join("");
 inspect();
}

const components=["ordinary","cache_read","cache_write","other_output","reasoning"];
const componentNames=["普通输入","缓存读","缓存写","其他输出","推理输出"];
const maxFee=Math.max(1,...Object.values(groups).map(r=>r.nano));
function costCells(r){
 const amounts=components.map(k=>stats.components[r.arm][k]);
 const graph=amounts.map((v,i)=>'<i class="segment c'+i+'" title="'+componentNames[i]+' '+currency(v,9)+'" style="width:'+v/maxFee*100+'%"></i>').join("");
 return ['<div class="spend" aria-hidden="true">'+graph+'</div>',cost(r),...amounts.map((n,i)=>
  '<span class="mob-label"><i class="fee-key c'+i+'" aria-hidden="true"></i>'+componentNames[i]+'</span>'+currency(n))];
}
const tables={
 usd:{cols:["通过率","总费用","执行费用","分类 API","平均每题","每解决一题","主请求","分类请求"],
  fmt:r=>[fx(r.rate,0)+"%",cost(r),currency(r.main_nano),currency(r.router_nano),
   currency(r.nano/r.n),r.solved?currency(r.nano/r.solved):"—",ln(r.main_calls),ln(r.router_calls)],
  note:"每解决一题的成本包含所有未解出任务的消耗。清单的分类请求费用已并入总价。本地判别器不产生 API 账单。"},
 components:{cols:["按总费用等比例", "总费用",...componentNames.map((v,i)=>'<i class="fee-key c'+i+'" aria-hidden="true"></i>'+v)],
  fmt:costCells, note:spending_note+" 分项均含付费分类，缓存读写从普通输入中扣除，其他输出包含工具调用。各项独立四舍五入。"},
 tokens:{cols:["输入","缓存读","缓存写","全部 API 读占比","主请求读占比","输出","其中推理","Open-Jev 处理量"],
  fmt:r=>[ln(r.prompt),ln(r.hit),ln(r.write),fx(r.hit_pct,2)+"%",fx(r.main_hit_pct,2)+"%",ln(r.output),ln(r.reasoning),r.jev_tokens?ln(r.jev_tokens):"—"],
  note:"模型输入含缓存读、写。输出含推理。清单组含独立分类用量。Open-Jev 单列为本地处理 Token，未重复计入 API。"},
 route:{cols:["Low","Medium","High","升档","降档","Jev 次数","P50 毫秒","P95 毫秒","Jev 计算 P50 毫秒"],
  fmt:r=>[ln(r.low),ln(r.medium),ln(r.high),ln(r.up),ln(r.down),ln(r.judge_calls),fx(r.p50_ms,2),fx(r.p95_ms,2),fx(r.jev_p50_ms,2)],
  note:"档位按执行请求计。路由耗时含取证、通信与等待，不含整题固定后的保持和格式重试。Jev 计算时间单列。Vela 复用开局信号。任务分流的耗时分位数包含通道结果的题内复用。历史自适应在启动执行器前已选档，在线分位数留空。原版 JS 离线计时见该组详情。"}
};
function ledger(view){
 const t=tables[view];
 return "<thead><tr><th>方法</th>"+t.cols.map(h=>"<th>"+h+"</th>").join("")+"</tr></thead><tbody>"+
 [...prior,...shown].map(a=>row("<th>"+names[a]+mark(groups[a])+"</th>"+t.fmt(groups[a]).map(s=>cell(s)).join(""),a===shown[0]?"newrow":"")).join("")+"</tbody>";
}
function reprice(){
 $("ledger").classList.toggle("split-bill",mode==="components");
 $("ledger").innerHTML=ledger(mode);
 $("ledger-note").textContent=tables[mode].note+" † 表示缺少请求用量。费用与 Token 仅计可核对部分。";
 document.querySelectorAll("[data-view]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.view===mode)));
}
function jumpCase(i){
 chosenCase=i;chosenStep=0;sequence();
}
$("base").addEventListener("change",()=>{grid();article()});
$("sort").addEventListener("change",grid);
$("method").addEventListener("change",e=>selectMethod(e.target.value));
$("task").addEventListener("change",e=>jumpCase(Number(e.target.value)));
$("back").addEventListener("click",()=>jumpCase(Math.max(0,chosenCase-1)));
$("next").addEventListener("click",()=>jumpCase(Math.min(49,chosenCase+1)));
$("print").addEventListener("click",()=>window.print());
document.addEventListener("click",e=>{
 const btn=e.target.closest("button");
 if(!btn)return;
 const d=btn.dataset;
 if(d.view){mode=d.view;reprice()}
 else if(d.arm)selectMethod(d.arm,"approach");
 else if(d.case!==undefined){chosenCase=Number(d.case);selectMethod(d.method,"cases")}
 else if(d.step!==undefined){
  method=d.method;chosenStep=Number(d.step);article();
  for(const tr of document.querySelectorAll("#grid tr,#sequences tr")){
   tr.classList.toggle("current",tr.querySelector("[data-arm]").dataset.arm===method);
  }
  document.querySelectorAll(".turn.selected").forEach(b=>b.classList.remove("selected"));
  btn.classList.add("selected");inspect();
 }
});
$("awf-compare").hidden=!Object.keys(stats.awf_controller).length;
$("awf-rows").innerHTML=Object.entries(stats.awf_controller).map(([k,r])=>row(
 '<th scope="row">'+(k.startsWith("aliases")?"三个逻辑名":"同一个 Luna")+'</th>'+
 cell(k.endsWith("fixed")?"固定":"查表")+cell(k.endsWith("cold")?"空":"Medium")+
 cell(r.low)+cell(r.medium)+cell(r.high)+cell(r.tests)+cell(r.solved+"/"+r.n)+cell(currency(r.nano)))).join("");
$("prices").innerHTML=Object.entries(stats.price_levels).map(([k,s])=>row('<th scope="row">'+k+'</th>'+
 cell("$"+fx(s.price_usd,3))+cell(s.solved.median+"/50")+cell(s.solved.p05+"–"+s.solved.p95)+
 cell(currency(s.nano.median))+cell(ln(s.all_after_first_low)+" / "+ln(s.samples))+
 cell(ln(s.medium_meets)+" / "+ln(s.samples)),k==="balanced"?"current":"")).join("");
$("stream-rows").innerHTML=stats.streams.map(r=>row('<th scope="row">'+names[r.arm]+'</th>'+
 cell(ln(r.n))+cell(r.invoked?ln(r.invoked):"原样复测")+cell(fx(r.fresh_p50_ms,3))+cell(fx(r.reused_p50_ms,3))+
 cell(fx(r.fresh_p95_ms,3))+cell(fx(r.reused_p95_ms,3))+cell(ln(r.faster)))).join("");
$("stage-session").textContent=stage_note;
$("streams").hidden=!stats.streams.length;
$("time").hidden=!time_note;
$("time-note").textContent=time_note;
$("time-rows").innerHTML=[...shown,"all"].filter(a=>stats.judge_time[a]).map(a=>{
 const t=stats.judge_time[a];
 return row('<th scope="row">'+(a==="all"?"合计":names[a])+"</th>"+[t.opening,t.hold,t.switch].map(n=>cell(ln(n))).join("")+
  [t.compute_us,t.queue_us,t.other_us,t.tool_compute_us].map(n=>cell(fx(n/1e6,1))).join(""),a==="all"?"newrow":"");
}).join("");
$("cache-note").textContent=cache_note;
$("cache-rows").innerHTML=stats.cache.directions.map(r=>row('<th scope="row">'+directions[r.turn]+'</th>'+
 cell(ln(r.n))+cell(ln(r.positive))+cell(ln(r.previous_prompt))+cell(ln(r.prompt))+cell(ln(r.hit))+
 cell(fx(r.hit_pct,2)+"%")+cell(r.gap_min===r.gap_max?ln(r.gap_min):ln(r.gap_min)+" – "+ln(r.gap_max)))).join("");
$("match-note").textContent=match_note;
$("subset-note").textContent=stats.adaptive_subsets;
$("subset-note").hidden=!stats.adaptive_subsets;
$("matches").innerHTML=stats.matched.filter(r=>r.scope==="primary").map(r=>{
 const all=stats.matched.find(v=>v.scope==="all"&&v.arm===r.arm);
 return row('<th scope="row">'+names[r.arm]+'</th>'+cell(r.solved+"/"+r.n)+cell(cost(r))+
  cell(plus(r.medium_saved_pct)+"%")+cell(plus(r.session_saved_pct)+"%")+cell(all.solved+"/"+all.n)+cell(cost(all)));
}).join("");
$("impact").textContent=impact;
function leaveOne(r,b){
 const lo=r[b+"_count_at_least_as_many_and_cheaper"],hi=r[b+"_possible_count"];
 return (lo===hi?lo:lo+"–"+hi)+"/50";
}
$("omit").innerHTML=stats.sensitivity.map(r=>row('<th scope="row">'+names[r.arm]+'</th>'+
 cell(r.clean_solved+"/"+r.clean_n)+cell(currency(r.clean_nano))+cell(r.common_solved+"/"+r.common_n)+cell(currency(r.common_nano))+cell(r.graded_solved+"/"+r.graded_n)+cell(currency(r.graded_nano))+cell(plus(r.medium_clean_saved_pct)+"%")+cell(plus(r.session_clean_saved_pct)+"%")+
 cell(leaveOne(r,"medium"))+cell(leaveOne(r,"session")))).join("");
$("deadline").hidden=$("timeout-key").hidden=!deadline_note;
$("deadline").textContent=deadline_note;
$("total").textContent="新增 "+stats.task_count+" 条轨迹，取得 "+stats.graded+" 份官方判分，已知 API 费用 "+currency(stats.total_nano,9)+"，另有 "+stats.unpriced+" 次请求用量未知。另有 4 份接入试跑，合计 $0.028161555，已排除。";
$("print-ledger").innerHTML=Object.keys(tables).map(k=>"<table class='account'>"+ledger(k)+"</table><p class='hint'>"+tables[k].note+"</p>").join("");
grid();article();historyLine();sequence();reprice();
