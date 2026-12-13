"""Assemble the original gateway cohort only, never relay pilot records."""
import csv,hashlib,json,sys
from collections import Counter
from pathlib import Path
root=Path(__file__).resolve().parent
local=root/'local'
arms=['low','medium','high']
cases={r['issue']:r for r in json.loads((root/'cases.json').read_bytes())}
def nano(p,h,w,l,o):
    assert 0<=l<=w and 0<=h<=p-w and p>0 and o>=0
    return 100*(p-h-w)+10*h+125*(w-l)+250*l+500*o

def collect():
    table={}
    for size in (9,30):
        path=root.parents[1]/f'fixed-effort-{size}'
        saved=json.loads((path/'cases.json').read_bytes())
        assert len(saved)==size
        for item in saved:
            c=cases[item['issue']]
            assert c['split']=='profile' and c['base_commit']==item['base_commit']
        with (path/'episodes.csv').open(encoding='utf-8-sig') as f:
            for row in csv.DictReader(f):
                t,a=row['task'],row['arm']
                assert cases[t]['split']=='profile' and a in arms and (t,a) not in table
                cost=nano(*(int(row[k]) for k in ('prompt','cached','write','long_write','output')))
                assert cost==int(row['cost_nano']) and row['solved'] in ('0','1')
                table[t,a]=dict(task=t,arm=a,resolved=bool(int(row['solved'])),estimated_nano=cost,
                                source=path.name,requests=int(row['requests']))
    assert len(table)==117
    ledger={}
    file=local/'deepswe.json'
    if file.exists():
        for line in file.read_bytes().splitlines():
            q=json.loads(line)
            rid=q['calibration_id']
            assert rid and rid not in ledger
            ledger[rid]=q
    seen=set()
    for path in sorted(local.glob('llm-router-*.json')):
        for row in json.loads(path.read_bytes()):
            t,a=row['task'],row['arm']
            if t=='sympy__sympy-13877' and t not in cases:continue
            assert (t,a) not in table and a in arms and cases[t]['host']==path.stem
            assert row['resolved']==(row['outcome']=='passed') and row['ids']
            session=hashlib.sha256(f'routefm150-original/{a}/{t}'.encode()).hexdigest()[:32]
            assert session==row['session']
            cost=0
            for rid in row['ids']:
                assert rid not in seen
                seen.add(rid)
                q=ledger[rid]
                assert q['session_id']==session and q['target_effort']==q['profile']==a
                assert q['status_code']==200 and q['upstream_model']=='gpt-6-luna'
                assert not (q['handoff_triggered'] or q['masking_triggered'] or q['switch_triggered'])
                bill=nano(q['prompt_tokens'],q['cached_tokens'],q['cache_write_tokens'],
                          q['cache_write_12h_tokens'] or 0,q['completion_tokens'])
                assert bill==round(q['estimated_cost_usd']*1e9)
                cost+=bill
            assert cost==row['estimated_nano']
            table[t,a]=dict(row,source='routefm150-original',requests=len(row['ids']))
    # Preserve the frozen holdout. This branch has no patch or official report.
    rid='054c3c36b7504e5b91d3e40a4b98f013'
    t='sympy__sympy-13974'
    if rid in ledger and (t,'medium') in table and (t,'high') in table:
        session=hashlib.sha256(f'routefm150-original/low/{t}'.encode()).hexdigest()[:32]
        rows=[q for q in ledger.values() if q['session_id']==session]
        assert [q['status_code'] for q in rows]==[200]*5+[400]
        assert rows[-1]['calibration_id']==rid and rows[-1]['estimated_cost_usd'] is None
        assert (t,'low') not in table and cases[t]['split']=='test'
        bill=0
        for q in rows:
            assert q['target_effort']==q['profile']=='low' and q['upstream_model']=='gpt-6-luna'
            assert q['calibration_id'] not in seen
            if q['status_code']==200:
                n=nano(q['prompt_tokens'],q['cached_tokens'],q['cache_write_tokens'],
                       q['cache_write_12h_tokens'] or 0,q['completion_tokens'])
                assert n==round(q['estimated_cost_usd']*1e9)
                bill+=n
        table[t,'low']=dict(task=t,arm='low',resolved=False,estimated_nano=bill,
                            source='blocked_no_submission',requests=len(rows))
    counts=Counter()
    for t,c in cases.items():
        if all((t,a) in table for a in arms):
            counts[c['split']]+=1
            dest=local/'records'/t
            dest.mkdir(parents=True,exist_ok=True)
            for a in arms:(dest/(a+'.json')).write_text(json.dumps(table[t,a]))
    print('Complete',dict(counts),'branches',len(table),'matched scored calls',len(seen))
    return counts,table

if __name__=='__main__':
    counts,table=collect()
    if '--save' in sys.argv:
        with (root/'episodes.csv').open('w',newline='') as f:
            writer=csv.writer(f)
            writer.writerow(['split','task','arm','source','solved','cost_nano','requests','outcome'])
            for (t,a),r in sorted(table.items()):
                writer.writerow([cases[t]['split'],t,a,r['source'],int(r['resolved']),r['estimated_nano'],r['requests'],
                                 r.get('outcome','blocked' if r['source']=='blocked_no_submission' else 'archived')])
