// Headless checks on the locally generated, network-independent report.
const {chromium}=require("playwright");
const {pathToFileURL}=require("node:url");
const path=require("node:path");
const fs=require("node:fs");
const assert=require("node:assert/strict");
const home=path.resolve(__dirname,"../local/survey05n/preview");
const final=process.argv.includes("--final");
const folder=final?__dirname:home;
async function run(){
 fs.mkdirSync(home,{recursive:true});
 const browser=await chromium.launch({headless:true,executablePath:process.env.REPORT_CHROME||undefined});
 try{
  for(const [width,height] of [[1440,970],[390,860]]){
   const page=await browser.newPage({viewport:{width,height},locale:"zh-CN",offline:true});
   const errors=[];
   page.on("pageerror",e=>errors.push(e.message));
   page.on("request",r=>{if(!r.url().startsWith("file:"))errors.push("external resource")});
   await page.goto(pathToFileURL(path.join(folder,"experiments.html")).href);
   assert.deepEqual(errors,[]);
   const checkWidth=async()=>assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1));
   await checkWidth();
   const count=await page.locator("#grid tr").count();
   assert(count>0);
   if(final)assert.equal(count,11);
   assert.equal(await page.locator(".spot").count(),count*50);
   assert.equal(await page.locator("#ledger tbody tr").count(),count+6);
   assert(await page.locator("#grid tr").evaluateAll(rows=>{
    const {groups}=JSON.parse(document.getElementById("data").textContent);
    return rows.every(r=>{
     const group=groups[r.querySelector("[data-arm]").dataset.arm];
     return [4,5].every(i=>r.children[i].innerText.includes("†")===Boolean(group.unpriced));
    });
   }));
   await page.screenshot({path:path.join(home,"screen-"+width+".png")});
   if(await page.locator("#overlap").isVisible()){
    await page.locator("#overlap summary").click();
    assert((await page.locator("#overlap-note").innerText()).includes("31 题每组都通过"));
    assert((await page.locator("#overlap-note").innerText()).includes("第 40 题没有通过记录"));
    assert.equal(await page.locator("#overlap-actions button").count(),3);
    await page.locator('#overlap [data-case="21"]').click();
    assert.equal(await page.inputValue("#task"),"21");
    assert.equal(await page.inputValue("#method"),"alias");
    await checkWidth();
   }else assert(!final);
   if(await page.locator("#alignment").isVisible()){
    await page.locator("#alignment summary").click();
    assert.equal(await page.locator("#alignment-rows tr").count(),11);
    assert.deepEqual(await page.locator("#alignment-rows button").evaluateAll(xs=>xs.map(x=>x.dataset.arm)),
                     await page.locator("#method option").evaluateAll(xs=>xs.map(x=>x.value)));
    assert.equal(await page.locator("#alignment-rows a").count(),11);
    assert((await page.locator("#alignment-rows").innerText()).includes("默认回退造成 613 次差异"));
    if(final){
     assert((await page.locator("#service-note").innerText()).includes("2,931 次回放"));
     assert((await page.locator("#service-note").innerText()).includes("284 次原生输入，103 次选档"));
     assert((await page.locator("#alignment").innerText()).includes("开局选出 50 次 High"));
     assert(!(await page.locator("#alignment").innerText()).includes("仍在进行"));
     assert((await page.locator("#alignment").innerText()).includes("134/636"));
     assert((await page.locator("#alignment").innerText()).includes("从 767 次降为 50 次"));
     assert((await page.locator("#alignment").innerText()).includes("最终采纳 14 份"));
     assert.equal(await page.locator('#alignment a[href="lite_sessions.csv"]').count(),1);
     assert.equal(await page.locator('#alignment a[href="native_http.csv"]').count(),1);
    }
    await page.locator("#alignment").evaluate(el=>el.scrollIntoView({block:"start"}));
    await checkWidth();
    await page.screenshot({path:path.join(home,"alignment-"+width+".png")});
    await page.locator('#alignment-rows [data-arm="stage"]').click();
    assert.equal(await page.inputValue("#method"),"stage");
    await page.locator("#alignment summary").click();
   }else assert(!final);
   for(const b of ["session","low","medium","high"])await page.selectOption("#base",b);
   for(const s of ["solved","nano","project"])await page.selectOption("#sort",s);
   const ids=await page.locator("#method option").evaluateAll(xs=>xs.map(x=>x.value));
   for(const id of ids){
    await page.selectOption("#method",id);
    assert.equal(await page.locator("#grid .current [data-arm]").getAttribute("data-arm"),id);
    assert((await page.locator("#article").innerText()).length>100);
   }
   await page.locator("#grid .spot:enabled").first().click();
   assert((await page.locator("#inspect").innerText()).includes("输入"));
   await page.locator(".turn").last().click();
   assert.equal(await page.locator(".turn.selected").count(),1);
   await page.selectOption("#task","49");
   assert(await page.locator("#next").isDisabled());
   await page.locator("#back").click();
   assert.equal(await page.inputValue("#task"),"48");
   if(final){
    await page.locator("#utility summary").click();
    assert.equal(await page.locator("#utility-rows tr").count(),5);
    assert((await page.locator("#utility-note").innerText()).includes("1,395 条工具返回"));
    const totals=await page.locator("#utility-rows tr").first().locator("td").allTextContents();
    assert.deepEqual(totals,["299","0","50","326","0","50"]);
    await checkWidth();
   }
   await page.locator("#work summary").click();
   await page.locator("#timeline button").first().click();
   assert.equal(await page.inputValue("#method"),"adaptive");
   assert((await page.locator("#inspect").innerText()).includes("执行机取值"));
   if(final)assert((await page.locator("#article").innerText()).includes("原版 JS 并取中位数"));
   for(const id of ["route","tokens","components","usd"]){
    await page.locator('[data-view="'+id+'"]').click();
    assert.equal(await page.locator('[data-view="'+id+'"]').getAttribute("aria-pressed"),"true");
    if(id==="components"){
     assert.equal(await page.locator(".switch [aria-pressed=true]").count(),1);
     assert.equal(await page.locator("#ledger .spend").count(),count+6);
     const values=await page.locator("#ledger tbody tr").evaluateAll(rs=>rs.map(tr=>
       [...tr.querySelectorAll("td")].slice(1).map(td=>Number(td.innerText.replace(/[^.0-9]/g,"")))));
     for(const [sum,...cells] of values){
      assert.equal(cells.length,5);
      assert(Math.abs(sum-cells.reduce((x,y)=>x+y,0))<=.0000031);
     }
     if(final)assert((await page.locator("#ledger-note").innerText()).includes("54.1%"));
     await page.locator("#costs").evaluate(el=>el.scrollIntoView({block:"start"}));
     await page.screenshot({path:path.join(home,"components-"+width+".png")});
    }
    if(id==="route"){
     const times=await page.locator("#ledger tbody tr").filter({hasText:"历史自适应"}).locator("td").allTextContents();
     assert.deepEqual(times.slice(-3),["—","—","—"]);
    }
    await checkWidth();
   }
   if(final){
    await page.locator("#time summary").click();
    assert.equal(await page.locator("#time-rows tr").count(),5);
    assert((await page.locator("#time-note").innerText()).includes("44.6%"));
    assert.deepEqual((await page.locator("#time-rows tr").last().locator("td").allTextContents()).slice(0,3),
                     ["200","2,298","433"]);
    await checkWidth();
   }
   await page.evaluate(()=>document.querySelector("#cases").scrollIntoView());
   await page.screenshot({path:path.join(home,"case-"+width+".png")});
   for(const [a,i,n,term] of [["catalog",17,30,"HTTP 500"],["adaptive",32,5,"HTTP 504"],["saving",32,3,"HTTP 500"],["classifier",18,13,"网关会话过期"]]){
    const spot=page.locator('#grid .spot[data-case="'+i+'"][data-method="'+a+'"]');
    if(!final&&(!await spot.count()||await spot.isDisabled()))continue;
    await spot.click();
    const calls=page.locator('.turn[data-method="'+a+'"]');
    assert.equal(await calls.count(),n);
    if(term.startsWith("HTTP"))assert((await spot.getAttribute("title")).includes("†"));
    await calls.last().click();
    assert((await page.locator("#inspect").innerText()).includes(term));
   }
   for(const [a,step,n] of [["task",15,38],["complexity",1,11]]){
    const spot=page.locator('#grid .spot[data-case="27"][data-method="'+a+'"]');
    if(!final&&(!await spot.count()||await spot.isDisabled()))continue;
    await spot.click();
    const calls=page.locator('.turn[data-method="'+a+'"]');
    assert.equal(await calls.count(),n);
    await calls.nth(step-1).click();
    assert((await page.locator("#inspect").innerText()).includes("网关收件一次"));
    assert.equal(await page.locator("#inspect a").getAttribute("href"),"continuation27.json");
    await calls.nth(step).click();
    assert(!(await page.locator("#inspect").innerText()).includes("网关收件一次"));
   }
   await page.locator("#cache summary").click();
   assert.equal(await page.locator("#cache-rows tr").count(),3);
   assert((await page.locator("#cache-note").innerText()).includes("差值"));
   const example=await page.evaluate(()=>{
    const {traces}=JSON.parse(document.getElementById("data").textContent);
    for(const [i,steps] of Object.entries(traces.stage)){
     const index=steps.findIndex(x=>x[14]==="down");
     if(index>=0)return [i,index,steps[index][16]];
    }
   });
   assert(example);
   await page.selectOption("#task",example[0]);
   await page.locator('.turn[data-method="stage"]').nth(example[1]).click();
   assert((await page.locator("#inspect").innerText()).includes("差值 "+example[2]+" Token"));
   await page.locator("#robust summary").click();
   assert((await page.locator("#impact").innerText()).length>0);
   await checkWidth();
   if(final){
    assert.equal(await page.locator("#omit tr").count(),17);
    assert(await page.locator("#omit tr").evaluateAll(rows=>{
     const stats=JSON.parse(document.getElementById("data").textContent).stats.sensitivity;
     return rows.length===stats.length&&rows.every((r,i)=>{
      const p=stats[i];
      return p.clean_n===46&&p.common_n===45&&r.children[1].innerText===p.clean_solved+"/46"&&
             r.children[3].innerText===p.common_solved+"/45"&&r.children[5].innerText===p.graded_solved+"/"+p.graded_n;
     });
    }));
    await page.locator("#streams summary").click();
    assert.equal(await page.locator("#stream-rows tr").count(),11);
    assert((await page.locator("#stage-session").innerText()).includes("515 次请求"));
    assert((await page.locator("#stage-session").innerText()).includes("510 次"));
    assert.equal(await page.locator("#stream-rows tr").filter({hasText:"原样复测"}).count(),2);
    await checkWidth();
    await page.locator("#exact summary").click();
    assert((await page.locator("#match-note").innerText()).includes("Linux"));
    const subset=await page.locator("#subset-note").innerText();
    for(const term of ["16.21%","第 34 题","第 32 题","第 2、43、46 题"])assert(subset.includes(term),term);
    assert.equal(await page.locator("#matches tr").count(),13);
    assert(await page.locator("#matches tr").evaluateAll(rows=>{
     const {stats}=JSON.parse(document.getElementById("data").textContent);
     const p=stats.matched.filter(v=>v.scope==="primary");
     return rows.every((r,i)=>{
      const a=stats.matched.find(v=>v.scope==="all"&&v.arm===p[i].arm);
      return r.children[1].innerText===p[i].solved+"/"+stats.openings.primary.n&&
             r.children[5].innerText===a.solved+"/"+stats.openings.all.n;
     });
    }));
    await checkWidth();
    assert.equal(await page.locator("#timeline button").count(),50);
    const reported=await page.evaluate(()=>JSON.parse(document.getElementById("data").textContent).stats.verifier_timeouts);
    assert.equal(await page.locator("#grid button.timeout").count(),reported);
    if(reported){
     assert.equal(reported,1);
     await page.selectOption("#base","high");
     assert((await page.locator("#grid button.timeout").getAttribute("aria-label")).includes("计入本组漏解"));
     assert((await page.locator("#deadline").innerText()).includes("549 份官方判分"));
     assert((await page.locator("#tip").innerText()).includes("49 次判分反馈"));
     const last=page.locator("#timeline button").last();
     assert.equal(await last.getAttribute("data-case"),"20");
     assert((await last.innerText()).includes("—"));
     await last.click();
     const text=await page.locator("#inspect").innerText();
     assert(text.includes("判分超时")&&!text.includes("必测")&&!text.includes("null"));
     assert.equal(await page.locator("#inspect a").getAttribute("href"),"timeout20.json");
     await page.locator("#grid button.timeout").click();
     assert.equal(await page.inputValue("#task"),"20");
     await checkWidth();
    }
    assert.equal(await page.locator("#awf-rows tr").count(),6);
    assert(await page.locator("#awf-rows tr").evaluateAll(rows=>rows.every(r=>
      [3,4,5].reduce((s,i)=>s+Number(r.children[i].innerText),0)===50)));
    assert.equal(await page.locator("#prices tr").count(),3);
    assert.equal(await page.locator("#grid .spot:disabled").count(),0);
    const paths=await page.locator("a[href]").evaluateAll(xs=>xs.map(x=>x.getAttribute("href")).filter(h=>!h.startsWith("#")&&!h.startsWith("https:")));
    for(const ref of paths)assert(fs.existsSync(path.resolve(folder,ref)),ref);
    if(width>1000)await page.pdf({path:path.join(home,"print.pdf"),preferCSSPageSize:true,printBackground:true});
   }
   assert.deepEqual(errors,[]);
   console.log(width,count,"strategies, paired grid and all controls OK");
   await page.close();
  }
 } finally {await browser.close()}
}
run().catch(e=>{console.error(e);process.exitCode=1});
