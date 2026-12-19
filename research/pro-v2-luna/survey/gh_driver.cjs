'use strict';

// All policy choices and feedback aggregation are made by the pinned modules.
const path = require('node:path');
const readline = require('node:readline');
const root = path.resolve(process.argv[2]);
const awf = require(path.join(root, 'adaptive-select.js'));
const gh = require(path.join(root, 'routing_history.cjs'));
const {buildSummary} = require(path.join(root, 'prepare_routing_history.cjs'));
if (typeof structuredClone !== 'function') throw Error('Need Node 18 or newer');

const workflow = 'swe-bench-pro-v2';
const scope = 'luna-repair';
const generation = 'survey05';
const level = 'balanced';
const unitsPerDollar = awf.PRICE[level] / 0.005;
const tiers = ['medium', 'low', 'high'];
const profile = {low:214441810, medium:467278500, high:665986855};
const alias = t => 'openai/luna-' + t + '@' + t;
const rank = tiers.map(alias);
function tier(pair) {
    if (!rank.includes(pair)) throw Error('Unregistered effort alias');
    return tiers[rank.indexOf(pair)];
}

function summarize(summary, receipt, tests) {
    const evidence = {};
    for (const effort of tiers) {
        const key = alias(effort);
        const seen = summary.pairs.find(p => p.pair === key);
        const {wins=0, losses=0, last_ok=null} = seen || {};
        const p = awf.rate(wins, losses, false);
        const hopeful = awf.rate(wins, losses, true);
        const measured = seen ? seen.credits / unitsPerDollar : null;
        evidence[effort] = {wins, losses, last_ok, measured, p, hopeful};
        const c = receipt.costs[key]?.credits ?? seen?.credits;
        if (c != null) {
            evidence[effort].usd = c / unitsPerDollar;
            evidence[effort].p_score = awf.score(c, p, awf.PRICE[level]) / unitsPerDollar;
            evidence[effort].hopeful_score = awf.score(c, hopeful, awf.PRICE[level]) / unitsPerDollar;
        }
    }
    return {
        effort: tier(receipt.selected), reason: receipt.reason, role: receipt.role,
        incumbent: tier(receipt.incumbent.after), incumbent_before: tier(receipt.incumbent.before),
        tests_used: tests, evidence, awf_receipt: receipt,
    };
}

function run(history) {
    if (!Array.isArray(history)) throw Error('Expected serial observations');
    let state = gh.emptyState(workflow);
    state.scopes[scope] = {incumbent:alias('medium'), seq:0, pairs:{}};
    const lines = [];
    let tests = 0;
    for (let i=0; i<=history.length; ++i) {
        const number = i+1;
        const id = String(number);
        // Logical time only. All 50 episodes are within the 60-day retention horizon.
        const at = new Date(Date.UTC(2026,11,19) + i * 60_000).toISOString();
        const task = {workflow, run:{number, id, attempt:1}, scope, generation, at};
        const summary = buildSummary({state, run:task, level, explore:{allowed:tests < 20}});
        // The unmeasured-effort proxy uses relative cost per *one workflow*.
        // The unit below is transient; applyRun never records artificial token usage.
        for (const p of summary.pairs) {
            p.tokens = {input:0, cache_read:0, cache_write:0, output:1, reasoning:null};
        }
        const receipt = awf.selectAdaptive({
            summary, rank, job:{workflow, run_id:id, attempt:1},
            price:(key, volume) => profile[tier(key)] * volume.output,
        });
        if (!['serve', 'test'].includes(receipt.role) || !gh.receiptBound(receipt, {...task, pair:receipt.selected})) {
            throw Error('Missing or unbound selection receipt');
        }
        if (i === history.length) return summarize(summary, receipt, tests);
        const record = history[i];
        if (receipt.selected !== alias(record.effort)) throw Error('Effort conflict at history position ' + i);
        if (![true,false,1,0].includes(record.solved) || !Number.isFinite(record.usd) || record.usd < 0) {
            throw Error('Invalid verdict or cost');
        }
        const credits = record.usd * unitsPerDollar;
        const out = gh.applyRun(state, lines, {
            ...task, pair:receipt.selected, receipt,
            observation:{outcome:record.solved ? 'success' : 'failure'},
            cost:{credits, model_credits:credits}, prepare:{explore_allowed:receipt.explore_allowed},
        });
        if (out.lines.length !== 1 || !out.lines[0].counted || out.state.scopes[scope].seq !== number) {
            throw Error('Upstream reducer did not count exactly one observation');
        }
        lines.push(out.lines[0]);
        state = out.state;
        if (receipt.role === 'test') ++tests;
    }
}

const input = readline.createInterface({input:process.stdin, crlfDelay:Infinity});
input.on('line', line => process.stdout.write(JSON.stringify(run(JSON.parse(line))) + '\n'));
