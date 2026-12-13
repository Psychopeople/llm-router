"""Recompute all published paired metrics with the Python standard library."""
import csv,json,hashlib,math,statistics
from pathlib import Path
root=Path(__file__).resolve().parent
out=root/'results'
alt=out/'timeout'
cases=json.loads((root/'cases.json').read_bytes())
files=[out/'profiles.npz',out/'frozen.json',root/'cases.json',alt/'profiles.npz',alt/'frozen.json']
assert hashlib.sha256(b''.join(p.read_bytes() for p in files)).hexdigest()==(out/'freeze.sha256').read_text()
arms=['low','medium','high']
tasks=[c['issue'] for c in cases if c['split']=='test']
assert len(tasks)==50 and len(set(c['issue'] for c in cases))==len(cases)==150
r=list(csv.DictReader((root/'episodes.csv').open()))
table={(v['task'],v['arm']):v for v in r}
assert len(table)==len(r)==450
for c in cases:
    for a in arms:
        v=table[c['issue'],a]
        assert v['split']==c['split'] and v['solved'] in ('0','1') and int(v['cost_nano'])>0
def paired(idx):
    assert len(idx)==50 and set(idx)<=set(range(3))
    rows=[table[t,arms[i]] for t,i in zip(tasks,idx)]
    return [int(v['solved']) for v in rows],sum(int(v['cost_nano']) for v in rows)
base=paired([1]*50)[0]
for dest in [out,alt]:
    frozen=json.loads((dest/'frozen.json').read_bytes())
    assert frozen['tasks']==tasks
    plan=frozen['choices']
    policies={a:[i]*50 for i,a in enumerate(arms)}
    policies.update({k:plan[k] for k in ('mean','knn5')})
    for size in (8,16,30,64,100):
        records=plan[str(size)]
        assert len(records)==(1 if size==100 else 20)
        for seed,item in enumerate(records):
            assert len(set(item['support']))==size and set(item['support'])<=set(range(100))
            assert item['choice']==[max(range(3),key=x.__getitem__) for x in item['scores']]
            policies[f'RouteFM-{size}-{seed}']=item['choice']
    metrics=list(csv.DictReader((dest/'metrics.csv').open()))
    assert len(metrics)==len(policies)==86
    for m,k in zip(metrics,policies):
        idx=policies[k]
        y,nano=paired(idx)
        assert m['method']==k and [int(m[a]) for a in arms]==[idx.count(i) for i in range(3)]
        assert int(m['solved'])==sum(y) and float(m['rate'])==sum(y)/50
        assert round(float(m['usd_est'])*1e9)==nano
        assert int(m['wins_vs_medium'])==sum(a>b for a,b in zip(y,base))
        assert int(m['losses_vs_medium'])==sum(a<b for a,b in zip(y,base))
    print(dest.name,'verified',len(metrics))
    complete=[i for i,t in enumerate(tasks) if all(table[t,a]['source']!='blocked_no_submission' for a in arms)]
    assert len(complete)==49
    formal=[i for i in complete if all(table[tasks[i],a]['outcome'] in ('passed','failed') for a in arms)]
    assert len(formal)==48
    for name in ['low','medium','high','RouteFM-100-0']:
        idx=policies[name]
        subset=[table[tasks[i],arms[idx[i]]] for i in complete]
        print('paired only',name,sum(int(r['solved']) for r in subset),sum(int(r['cost_nano']) for r in subset)/1e9)
        reports=[table[tasks[i],arms[idx[i]]] for i in formal]
        print('formal only',name,sum(int(r['solved']) for r in reports),sum(int(r['cost_nano']) for r in reports)/1e9)
    for size in (8,16,30,64,100):
        rows=[m for m in metrics if m['method'].startswith(f'RouteFM-{size}-')]
        print(size,[round(statistics.mean(float(m[k]) for m in rows),7) for k in arms+['solved','usd_est']],
              'all high',sum(m['high']=='50' for m in rows))
    y,nano=paired(policies['RouteFM-100-0'])
    for a in arms:
        z,c=paired(policies[a])
        w=sum(u>v for u,v in zip(y,z))
        l=sum(u<v for u,v in zip(y,z))
        p=min(1,2*sum(math.comb(w+l,k) for k in range(min(w,l)+1))/2**(w+l))
        print('vs',a,w,l,'exact two-sided p',round(p,4),'cost delta %',round((nano/c-1)*100,2))
