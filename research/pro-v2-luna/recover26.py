"""Grade the empty patch after an upstream refusal before any edit; never retry it."""
import os,sys
from pathlib import Path
os.environ.update(LUNA_ARM='low',LUNA_PORT='28687')
sys.argv=['worker_compare.py','recovery']
from worker_compare import cases,home,verify,docker,measure,json,hashlib,sp,fcntl,arm
i=26
t=cases[i]['id']
d=home/'comparison'/arm/t
assert not (d/'done.json').exists()
rows=[json.loads(l) for l in (d/'attempts.jsonl').read_bytes().splitlines()]
assert len(rows)==9 and rows[-1]['outcome']=='error' and rows[-1].get('estimate') is None
assert rows[-1]['calibration_id'].startswith('aad96d4c19')
assert all(q['outcome']=='action' for q in rows[:-1])
image=json.loads((home/'comparison'/'medium'/t/'done.json').read_bytes())['image']
assert image.endswith('@'+json.loads(Path('pins.json').read_bytes())[t])
patch=b''
(d/'model.patch').write_bytes(patch)
row=dict(id=t,session=rows[0]['session'],status='HTTP 400 before edit',image=image,patch_bytes=0,sha256=hashlib.sha256(patch).hexdigest(),index=i,arm=arm,ids=[q['calibration_id'] for q in rows[:-1]],estimated_nano=sum(round(q['estimate']*1e9) for q in rows[:-1]),unpriced_id=rows[-1]['calibration_id'])
with open('comparison/verify.lock','a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX)
    row.update(resolved=verify(t,image,d))
    (d/'completed.tmp').write_text(json.dumps(row))
    (d/'completed.tmp').replace(d/'done.json')
print('GRADED',i,row['resolved'])
if not docker('ps','-aq','--filter','ancestor='+image).strip():docker('image','rm','--no-prune',image)
