"""Optional offline export from the four sibling research archives, never needed to build the HTML."""
import csv
import json
import os
import sys
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = HERE.parents[3]
S1 = WORK / 'system1-effort/reports'
JEV = WORK / 'jev-stage'
LEVELS = ('low', 'medium', 'high')


def read(path):
    return json.loads(path.read_bytes())


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def early():
    data = read(WORK / 'jev-effort/run_1/final_info.json')['groups']
    assert [(data[k]['tasks'], data[k]['states'], data[k]['rounds']) for k in ('train', 'test')] == [
        (18, 44, 56), (4, 7, 10)]
    first = {k: [r['choices'], r['quality'], r['usd']] for k, r in data['test']['metrics'].items()}
    shift = read(WORK / 'jev-effort/run_1/states.json')['G301B']
    assert [shift['observed'][a]['quality'] for a in LEVELS] == [0, 0, 1] and shift['selected']['tuned'] == 'medium'
    names = ['medium', 'Semantic', 'Complexity', 'Quality', 'Switchyard', 'Adaptive', 'Complexity-v2', 'Jev']
    lite = {}
    for r in rows(WORK / 'router-five/summary.csv'):
        if r['group'] == 'all' and r['policy'] in names:
            assert [int(r[k]) for k in ('tasks','states','rounds')] == [27,49,73]
            lite[r['policy']] = [float(r['solve_pct']) / 100, float(r['usd'])]
    assert sorted(lite) == sorted(names)
    history = read(JEV / 'replay/validation.json')['metrics']
    validation = {}
    for name in ('medium', 'plain', 'original_staged', 'staged', 'brief', 'no_cost'):
        r = history[name]
        assert r['n'] == 12 and sum(r['counts']) == 22
        validation[name] = [r['counts'], r['rate'], r['usd']]
    return dict(head=first, lite=lite, validation=validation)


def summarize(tasks, arms):
    groups = defaultdict(list)
    for r in tasks:
        groups[r['arm']].append(r)
    ids = {r['task'] for r in tasks}
    out = {}
    for arm in arms:
        subset = groups[arm]
        assert len(subset) == len(ids) == len({r['task'] for r in subset})
        out[arm] = dict(n=len(ids), solved=sum(int(r['solved']) for r in subset),
                        nano=sum(round(float(r['usd'])*1e9) for r in subset),
                        mix=[sum(int(r[k]) for r in subset) for k in LEVELS])
    return out, ids


def jev():
    # The old CSV stops after nine tasks. Use the actual ordered trial archive and
    # the original in-memory verifier. Its replay does not start the model or write a posterior.
    sys.path.insert(0, str(JEV))
    os.chdir(JEV)
    import online_trial as online
    import analyze_online as audit
    online.replay()
    paths, pending, failed = online.status()
    assert len(paths) == 12 and not pending and not failed
    tasks, steps, ids = [], [], set()
    for i, path in enumerate(paths):
        records, calls = audit.one(path, policies=audit.LADDER, protocol=online.PROOF, check=audit.checked)
        for r in records:
            r['slot'] = i + 1
        tasks.extend(records)
        steps.extend(calls)
        ids.update(c['id'] for c in calls)
    feedback, follow_ids = summarize(tasks, audit.LADDER)
    nine, _ = summarize([r for r in tasks if r['slot'] <= 9], audit.LADDER)
    for k, r in read(JEV / 'follow/summary.json')['metrics'].items():
        assert nine[k]['nano'] == round(r['total']*1e9) and nine[k]['solved'] == r['solved']
    changes = {v: audit.contrast(tasks, steps, v)['changed'] for v in audit.VIEWS}
    frozen, frozen_ids = summarize(rows(JEV / 'live/tasks.csv'), ['medium','staged','brief'])
    assert len(frozen_ids) == 36 and len(follow_ids) == 12 and not frozen_ids & follow_ids
    for k, r in read(JEV / 'live/summary.json')['metrics'].items():
        assert frozen[k]['nano'] == round(r['total']*1e9) and frozen[k]['solved'] == r['solved']
    paid = sum(read(JEV / 'live/ledger' / (cid+'.json'))['nano'] for cid in ids)
    return dict(frozen=frozen, online=feedback, first_nine=nine['staged'], changed=changes,
                follow_paid_nano=paid, follow_receipts=len(ids)), frozen_ids | follow_ids


def system_inputs():
    ds = rows(S1 / 'decisions.csv')
    by = defaultdict(list)
    for r in rows(S1 / 'inputs.csv'):
        by[r['variant']].append(r)
    signature = lambda r: (r['issue'],r['request_number'])
    assert len(ds) == 339 and len({r['issue'] for r in ds}) == 29 and len(by) == 5
    assert all(list(map(signature, rr)) == list(map(signature, ds)) for rr in by.values())
    wire = read(S1 / 'bridge_wire_4474124.json')
    assert wire['audited_requests'] == wire['simulated_requests'] == 2034 and wire['audited_episodes'] == 174
    assert set(wire['ledgers']) == {'receipts','routing'}
    def dist(rr, field):
        n = Counter(r[field] for r in rr)
        switches = sum(a['issue']==b['issue'] and a[field]!=b[field] for a,b in zip(rr,rr[1:]))
        return [n[e] for e in LEVELS] + [switches]
    inputs = {v: dist(rr, 'effort') for v,rr in by.items()}
    freq = {k: dist(ds, k) for k in ['task','stage','step','recorded']}
    assert freq['step'] == inputs['v1']
    for k, item in inputs.items():
        assert item == [wire['efforts'][k].get(e,0) for e in LEVELS]+[wire['switches'][k]]
    first = [s for s in (S1/'inputs_checks.md').read_text(encoding='utf8').splitlines()
             if s.startswith('| 首次触及提交文件 |')]
    cells = [s.strip() for s in first[0].strip('|').split('|')]
    low = [int(s.split('/')[0]) for s in cells[2:]]
    assert len(first)==1 and int(cells[1])==29 and low==[0,3,1,20,0]
    return dict(frequency=freq, inputs=inputs, first_file_low=low), {r['issue'] for r in ds}


def trial(prefix, n, last):
    summary = read(S1 / (prefix+'.json'))
    arms = ['fixed_medium','s1_v3',last]
    eps = rows(S1 / (prefix+'_episodes.csv'))
    requests = rows(S1 / (prefix+'_requests.csv'))
    tasks = sorted({e['issue'] for e in eps})
    assert len(tasks) == n and len(eps) == 3*n
    records = []
    for iid in tasks:
        record = dict(issue=iid, arms=[])
        for arm in arms:
            e, = [r for r in eps if r['issue']==iid and r['group']==arm]
            reqs = [r for r in requests if r['issue']==iid and r['group']==arm]
            mix = [int(e[k]) for k in LEVELS]
            assert e['status']=='Submitted' and int(e['solved']) == (e['outcome']=='passed')
            assert len(reqs) == int(e['calls']) == sum(mix)
            assert sum(int(r['nano']) for r in reqs)==int(e['nano'])
            assert [sum(r['wire']==k for r in reqs) for k in LEVELS] == mix
            record['arms'].append(dict(passed=int(e['solved']), nano=int(e['nano']), mix=mix,
                                       first=e['first_change_effort']))
        records.append(record)
    for i, key in enumerate(arms):
        group = summary['groups'][key]
        assert sum(r['arms'][i]['nano'] for r in records) == group['nano']
        assert sum(r['arms'][i]['passed'] for r in records) == group['solved']
    extra = sum(t['nano'] for t in summary['interrupted'])
    assert summary['billed_nano'] == extra + sum(int(r['nano']) for r in eps)
    return dict(tasks=records, extra=extra, charge=summary['billed_nano'],
                requests=len(requests), omitted=sorted({t['issue'] for t in summary['interrupted']} - set(tasks)))


def export():
    data = early()
    data['jev'], jev_ids = jev()
    data['router'], seen = system_inputs()
    data['pilot'] = trial('pilot9',9,'s1_v4')
    data['repeat'] = trial('expand18',17,'s1_v4p')
    pilot, repeat = [{t['issue'] for t in data[key]['tasks']} for key in ('pilot','repeat')]
    assert not pilot & repeat and not seen & (pilot | repeat)
    assert data['repeat']['omitted']==['sphinx-doc__sphinx-10673']
    replay = read(S1 / 'expand18_replay.json')
    data['replay'] = {k: [[replay['fixed_medium/'+k][v].get(e,0) for e in LEVELS]
                           for v in ('original','enriched')] for k in ['pre_edit','first_change']}
    sensitivity = read(S1 / 'expand18_sensitivity.json')['all_17']
    data['after'] = {k: v['relative_to_change']['after_nano'] for k,v in sensitivity.items()}
    data['overlap'] = dict(jev_system=len(jev_ids & (pilot | repeat)))
    for split in ('profile','test'):
        ids = {r['task'] for r in rows(HERE.parent/'original/episodes.csv') if r['split']==split}
        data['overlap'][split] = len(ids & (pilot | repeat))
    return data


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Run with assertions enabled')
    result = export()
    text = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if sys.argv[1:]==['--write']:
        (HERE / 'evidence.json').write_text(text, encoding='utf8')
    elif sys.argv[1:]:
        raise SystemExit('Use --write to update the snapshot or no arguments to verify it.')
    else:
        assert read(HERE / 'evidence.json') == result
    print(result['overlap'], result['jev']['online'], result['jev']['changed'])
