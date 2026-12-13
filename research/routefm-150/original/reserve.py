"""Pre-evaluation replacement for missing paired labels in support only."""
import hashlib,json,csv
from pathlib import Path
root=Path(__file__).resolve().parent
cases=json.loads((root.parent/'cases.json').read_bytes())
reserved={c['issue'] for c in cases}
with (root.parents[2]/'studies/step06/holdout/population.csv').open(encoding="utf-8-sig") as f:
    pool=list(csv.DictReader(f))
blocked={"sympy__sympy-13615":"2469cf0b9c904c07988e5e5756e7f6f3"}
blocked["sympy__sympy-13877"]="official timeout s6-low-473c53d14134"
for task in blocked:
    c=next(c for c in cases if c['issue']==task)
    assert c["split"]=="profile"
    candidates=[x for x in pool if x['issue'] not in reserved and x['issue'].split('__')[0]==c['issue'].split('__')[0]]
    next_task=min(candidates,key=lambda x:hashlib.sha256(('routefm-luna-150-v1/'+x['issue']).encode()).digest())
    print(c['issue'],blocked[c['issue']],next_task['issue'])
    reserved.add(next_task['issue'])
    c.update(next_task,image=None)
(root/'cases.json').write_text(json.dumps(cases,indent=2)+'\n')
