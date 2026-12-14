"""Recover the sole successful edit after the container's git index lock prevented export."""
import sys
from pathlib import Path
import subprocess as sp, json,hashlib
sys.argv=['worker_compare.py','recovery']
# Import the pinned environment and helper definitions without starting a worker.
from worker_compare import cases,home,verify,docker,measure,json,hashlib,sp,fcntl,arm
i=47
t=cases[i]['id']
d=home/'runs'/t
assert not (d/'done.json').exists()
msgs=json.loads((d/'traj.json').read_bytes())['messages']
assert json.loads(msgs[16]['content'])['returncode']==0
cmd=json.loads(msgs[15]['tool_calls'][0]['function']['arguments'])['command']
assert cmd.startswith('cd /app && mkdir -p applications/mail/src/app/metrics') and len(cmd)==2448
image='ghcr.1ms.run/scaleapi/swe-bench_pro-v2@'+json.loads(Path('pins.json').read_bytes())[t]
cid=docker('run','--rm','-d','--pull=never','--network=none','--cpus=1','--memory=4g',image,'sleep','1800').decode().strip()
try:
    docker('exec','-w','/app',cid,'bash','-c',cmd)
    patch=docker('exec','-w','/app',cid,'bash','-c','git add -A && git diff --cached')
    assert patch
    (d/'model.patch').write_bytes(patch)
finally:docker('rm','-f',cid)
row=dict(id=t,session=hashlib.sha256((home.name+t).encode()).hexdigest()[:32],status='Submitted (edit replay)',image=image,patch_bytes=len(patch),sha256=hashlib.sha256(patch).hexdigest())
row['seconds']=round((d/'traj.json').stat().st_mtime-float(sp.check_output(['stat','-c','%W',str(d/'attempts.jsonl')])),2)
(d/'generated.json').write_text(json.dumps(row))
row=measure(t,d)
row.update(resolved=verify(t,image,d),index=i)
(d/'done.json').write_text(json.dumps(row))
with open('records.jsonl','a') as f:print(json.dumps(row),file=f)
print('GRADED',i,row['resolved'])
if not docker('ps','-aq','--filter','ancestor='+image).strip():docker('image','rm','--no-prune',image)
