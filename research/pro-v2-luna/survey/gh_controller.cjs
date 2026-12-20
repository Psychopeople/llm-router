'use strict';

// Stdio host only. Selection, validation, guard ordering, history and feedback
// are handled entirely by the original AWF controller and gh-aw JS modules.
const assert = require('node:assert/strict');
const path = require('node:path');
const readline = require('node:readline');
const {createHash} = require('node:crypto');
const [proxy,primary,mode] = process.argv.slice(2);
const {createRoutingController} = require(path.join(proxy,'routing-controller'));
const {normalizeModel} = require(path.join(proxy,'routing-catalogue'));
const {createRoutingError} = require(path.join(proxy,'routing-errors'));
const {PRICE} = require(path.join(proxy,'adaptive-select'));
const {buildSummary} = require(path.join(primary,'prepare_routing_history.cjs'));
const gh = require(path.join(primary,'routing_history.cjs'));

const levels = ['low','medium','high'];
const workflow = 'swe-bench-pro-v2';
const generation = 'survey05';
const scope = 'luna-repair';
const level = 'balanced';
const price = {low:214441810, medium:467278500, high:665986855};
const units = PRICE[level] / 0.005;
const sha = x => createHash('sha256').update(x).digest('hex');
const aliased = mode.startsWith('aliases_');
const fixed = mode.endsWith('_fixed');
const empty = mode.endsWith('_cold');
assert(['aliases_fixed','aliases_ranked','aliases_cold','model_fixed','model_ranked','model_cold'].includes(mode));
const name = tier => aliased ? 'luna-'+tier : 'gpt-6-luna';
const pair = tier => 'openai/'+name(tier)+'@'+tier;
const contextWindow = normalizeModel('gpt-6-luna',null,'openai').contextWindow;
assert(Number.isInteger(contextWindow) && contextWindow>0);
const offer = (id,efforts) => normalizeModel(id,{
    capabilities:{limits:{max_context_window_tokens:contextWindow}},
    supportedEndpoints:['/responses'],supportedReasoningEfforts:efforts,
},'openai');
const models = aliased ? levels.map(t=>offer(name(t),[t])) : [offer(name(),levels)];
const choices = items => items.map(({id,model,effort})=>({id,model,effort}));
const tier = value => {
    if (value===null) return null;
    const key = levels.find(t=>pair(t)===value);
    assert(key,'unknown pair');
    return key;
};
let state = gh.emptyState(workflow);
if (!empty) state.scopes[scope] = {incumbent:pair('medium'),seq:0,pairs:{}};
let awaiting = null;
let tests = 0;
const lines = [];
const seen = new Set();

async function decide(x) {
    assert(!awaiting && x.sequence===lines.length+1 && !seen.has(x.index),'out of order');
    assert.deepEqual(Object.keys(x).sort(),['block','index','issue','issueHash','label','op','rank','sequence']);
    assert(x.issueHash===sha(x.issue) && x.issue.length>0);
    assert.deepEqual(x.rank.slice().sort(),levels.slice().sort());
    assert(x.block===null || levels.includes(x.block));
    const number = x.sequence;
    const id = String(number);
    const at = new Date(Date.UTC(2026,11,19) + (number-1)*60000).toISOString();
    const task = {workflow,run:{number,id,attempt:1},scope,generation,at};
    const summary = buildSummary({state,run:task,level,explore:{allowed:tests<20}});
    // Keep the study's cost units unchanged. Never send this quote to the solver.
    for (const p of summary.pairs) {
        p.tokens = {input:0,cache_read:0,cache_write:0,output:1,reasoning:null};
    }
    const [task_type,scopeLabel,task_complexity] = x.label.split('/');
    const classification = {labels:{task_type,scope:scopeLabel,task_complexity},mode:level};
    const conversation = [{role:'user',parts:[{text:x.issue}]}];
    const rank = fixed ? ['medium','low','high'] : x.rank;
    const guards = [];
    const persisted = [];
    let classifyCount = 0;
    let routeCount = 0;
    let checksAtPersist = -1;
    const controller = createRoutingController({
        config:{provider:'openai',objective:{goal:'cost',mode:level},task:{conversationFile:'in-memory'},
                allowNoEffort:false,supportedEfforts:levels},
        catalogue:{getSnapshot:async()=>({provider:'openai',configured:true,discovery:'complete',models})},
        loadConversation:async()=>conversation,
        planner:{
            health:async()=>204,
            capabilities:async()=>({name:'gh-aw-router',version:'0.6.1',
                routing_profiles:[{goal:'cost',mode:level}],execution_catalogue:{models:[]}}),
            classify:async req=>({system_prompt:'Replay verified classification',prompt:x.issue,
                                  ranked_choices:choices(req.models)}),
            route:async req=>{
                routeCount++;
                assert.deepEqual(req.conversation,conversation);
                assert.deepEqual(req.classification,classification);
                assert.deepEqual(req.models.map(m=>m.model+'@'+m.effort).sort(),levels.map(pair).sort());
                const pool = choices(req.models);
                return {ranked_choices:rank.map(e=>pool.find(c=>c.effort===e))};
            },
        },
        executor:{
            // The classifier is a replay of the upstream Go labels and frozen
            // difficulty. No network, executor, completion or payment here.
            execute:async()=>{
                classifyCount++;
                return {statusCode:200,body:Buffer.from(JSON.stringify({output_text:JSON.stringify(classification)}))};
            },
            checkBeforePrimary:async ({selection})=>{
                guards.push(selection.choice.effort);
                if (x.block===selection.choice.effort)
                    throw createRoutingError('model_policy_violation','Offline guard test');
            },
        },
        adaptive:{summary,job:{workflow,run_id:id,attempt:1}},
        priceRoute:(mapping,volume)=>price[mapping.effort]*volume.output,
        writeAdaptiveReceipt:r=>{
            persisted.push(r);
            checksAtPersist = guards.length;
        },
        observer:{record:()=>{}},
    });
    const once = controller.run();
    assert.equal(once,controller.run(),'duplicate selection');
    const out = await once;
    assert(out.ok, out.failure?.code || 'no result');
    assert(!out.degradedClassification && !out.degradedReason);
    assert.equal(out.selection.selection_source,'router');
    assert.equal(out.selection.endpoint,'/responses');
    assert.equal(classifyCount,1);
    assert.equal(routeCount,1);
    assert.deepEqual(guards,rank);
    assert.equal(checksAtPersist,3);
    assert.deepEqual(persisted,[out.adaptiveReceipt]);
    const receipt = persisted[0];
    const effort = out.selection.choice.effort;
    assert(['serve','test'].includes(receipt.role));
    assert.equal(receipt.ordinary,pair(rank.find(e=>e!==x.block)));
    assert.equal(receipt.selected,pair(effort));
    assert.notEqual(effort,x.block);
    assert(gh.receiptBound(receipt,{...task,pair:receipt.selected}));
    awaiting = {task,receipt,index:x.index};
    seen.add(x.index);
    return {sequence:number,index:x.index,effort,role:receipt.role,reason:receipt.reason,
            before:tier(receipt.incumbent.before),after:tier(receipt.incumbent.after),
            ordinary:tier(receipt.ordinary),guard_order:guards.join('|'),tests,
            receipt_sha256:sha(JSON.stringify(receipt))};
}

function feedback(x) {
    assert(awaiting && x.index===awaiting.index && x.sequence===lines.length+1);
    const {task,receipt} = awaiting;
    assert(x.effort===tier(receipt.selected) && [0,1].includes(x.solved));
    assert(Number.isSafeInteger(x.nano) && x.nano>0);
    const credits = x.nano/1e9*units;
    const result = gh.applyRun(state,lines,{
        ...task,pair:receipt.selected,receipt,
        observation:{outcome:x.solved?'success':'failure'},
        cost:{credits,model_credits:credits},prepare:{explore_allowed:receipt.explore_allowed},
    });
    assert(result.lines.length===1 && result.lines[0].counted && result.state.scopes[scope].seq===x.sequence);
    state=result.state;
    lines.push(result.lines[0]);
    if (receipt.role==='test') ++tests;
    awaiting=null;
    return {confirmed:x.sequence};
}

async function main() {
    for await (const line of readline.createInterface({input:process.stdin,crlfDelay:Infinity})) {
        const payload=JSON.parse(line);
        assert(['decide','feedback'].includes(payload.op));
        const answer = payload.op==='decide' ? await decide(payload) : feedback(payload);
        process.stdout.write(JSON.stringify(answer)+'\n');
    }
}
main().catch(e=>{
    // The received message can contain the original issue, never echo its text.
    const location=e.stack?.split('\n').find(s=>s.includes('gh_controller.cjs:')) || '';
    process.stderr.write((e.code||'invalid')+' '+location+'\n');
    process.stdout.write('{"error":"rejected decision or feedback"}\n');
    process.exitCode=1;
    process.stdin.destroy();
});
