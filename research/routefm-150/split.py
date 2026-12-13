"""Freeze issue ids before seeing any new rollout outcomes."""
import csv, hashlib, json
from pathlib import Path
from collections import Counter

root = Path(__file__).resolve().parent
pool = json.loads((root / 'inventory.json').read_bytes())
with (root.parents[1]/'studies/step06/holdout/population.csv').open(encoding='utf-8-sig') as f:
    rows = {r['issue']:r for r in csv.DictReader(f)}
hosts = ['llm-router-'+str(i) for i in range(1,5)]
def rank(i):
    return hashlib.sha256(('routefm-luna-150-v1/'+i).encode()).digest()
chosen = {t:h for h in hosts for t in pool[h]}
assert len(chosen) == 51
for repo, h, n in [('sympy',2,30),('sphinx-doc',4,15),('django',3,54)]:
    hist = Counter(rows[t]['version'] for t in pool[hosts[h-1]] if t.startswith(repo+'__'))
    extra = [t for t in rows if t.startswith(repo+'__') and t not in chosen]
    count = Counter(rows[t]['version'] for t in extra)
    for t in sorted(extra, key=lambda t:(rows[t]['version'] not in hist,-count[rows[t]['version']],rank(t)))[:n]:
        chosen[t] = hosts[h-1]
assert len(chosen)==150
past = set()
for n in (9,30):
    past.update(c['issue'] for c in json.loads((root.parent/f'fixed-effort-{n}/cases.json').read_bytes()))
# Preserve previously inspected issues for context only.
test = set()
for repo, n in [('sympy',16),('django',19),('sphinx-doc',13),('astropy',2)]:
    available = sorted((i for i in chosen if i.startswith(repo+'__') and i not in past),key=rank)
    test.update(available[:n])
assert len(test)==50 and test.isdisjoint(past)
cases = [dict(rows[t], host=chosen[t], image=pool[chosen[t]].get(t),
              split='test' if t in test else 'profile') for t in sorted(chosen,key=lambda s:rank('order/'+s))]
(root/'cases.json').write_text(json.dumps(cases,indent=2)+'\n',encoding='utf8')
print(Counter((c['host'],c['split']) for c in cases))
