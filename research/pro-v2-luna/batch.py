"""One image per task, isolated processes for each fixed effort."""
import concurrent.futures as cf
from pathlib import Path
import fcntl,json,os,shutil,subprocess as sp,sys,time
node=int(sys.argv[1])
queues=[[4,13,29,41,45,1,5,16,24,37,42,46,40],
        [15,35,44,49,8,9,22,10,20,38,39,36,47],
        [3,6,14,23,26,31,0,7,17,28,43,48,25,34,32,30],
        [11,12,19,27],
        [2,18,21,33]]
assert sorted(sum(queues,[]))==list(range(50))
cases=json.loads(Path('cases.json').read_bytes())
pins=json.loads(Path('pins.json').read_bytes())
root=Path('comparison')
root.mkdir(exist_ok=True)
lock=open(root/'batch.lock','a')
handover='--handover' in sys.argv
fcntl.flock(lock,fcntl.LOCK_EX if handover else fcntl.LOCK_EX|fcntl.LOCK_NB)
if handover:
    if (root/'pause').exists():(root/'pause').rename(root/'continued')
    if node<3:queues[node]=queues[node][-1:]
arms=['none','low','medium']
port='28687' if node else '28686'
def pull(i):
    key=cases[i]['id']
    refs=[h+'/scaleapi/swe-bench_pro-v2@'+pins[key] for h in ('ghcr.1ms.run','ghcr.io')]
    if node in (0,3,4):refs.reverse()
    def exists(x):return sp.run(['docker','image','inspect',x],capture_output=True).returncode==0
    for x in refs:
        if exists(x):return x
    print('PULL',i,flush=True)
    with open(root/f'{i}.pull','ab') as f:
        for x in refs*2:
            if sp.call(['timeout','2100','docker','pull',x],stdout=f,stderr=sp.STDOUT)==0 and exists(x):return x
    raise RuntimeError(i)
def free(image):
    if not sp.check_output(['docker','ps','-aq','--filter','ancestor='+image]).strip():
        sp.call(['docker','image','rm','--no-prune',image],stdout=sp.DEVNULL)
def solved(i,a):return (root/a/cases[i]['id']/'done.json').exists()
def execute(i,a,image):
    if solved(i,a):return True
    env=dict(os.environ,LUNA_PORT=port,LUNA_ARM=a)
    d=root/a/cases[i]['id']
    if (d/'attempts.jsonl').exists() and not (d/'generated.json').exists():
        rows=[json.loads(x) for x in (d/'attempts.jsonl').read_bytes().splitlines()]
        if len(rows)==1 and rows[0]['outcome']=='error' and not rows[0].get('usage') and rows[0].get('error_class')=='InternalServerError':
            dest=root/'interrupted'/rows[0]['calibration_id']
            dest.parent.mkdir(exist_ok=True)
            d.rename(dest)
    while sp.call(['curl','-fsS','--max-time','8',f'http://127.0.0.1:{port}/health'],stdout=sp.DEVNULL,stderr=sp.DEVNULL):
        time.sleep(15)
    with open(root/f'{i}-{a}.log','ab') as f:
        rc=sp.call([sys.executable,'-Bu','worker_compare.py','arm',str(i),image],env=env,stdout=f,stderr=sp.STDOUT)
    print('DONE' if not rc else 'ERROR',i,a,flush=True)
    return rc==0
queue=[i for i in queues[node] if not all(solved(i,a) for a in arms)]
with cf.ThreadPoolExecutor(max_workers=4) as pool:
    future=None
    for k,i in enumerate(queue):
        if (root/'pause').exists():break
        if node in (3,4) and not k:
            for name in ['worker.lock']:
                with open(name,'a') as old:fcntl.flock(old,fcntl.LOCK_EX)
            if node==4:
                while not Path('review21.log').read_text().strip():time.sleep(3)
                with open('worker.lock','a') as old:fcntl.flock(old,fcntl.LOCK_EX)
        image=future.result() if future else pull(i)
        print('READY',i,flush=True)
        future=None
        if shutil.disk_usage('.').free<1_300_000_000:raise RuntimeError('disk')
        if k+1<len(queue) and node in (0,1,2) and queue[k+1] not in (34,40,47) and shutil.disk_usage('.').free>12_000_000_000:
            future=pool.submit(pull,queue[k+1])
        if node==0:
            results=[execute(i,a,image) for a in arms]
        else:
            jobs=[pool.submit(execute,i,a,image) for a in arms]
            results=[j.result() for j in jobs]
        if all(results):free(image)
        elif not any(results):raise RuntimeError('all arms blocked')
print('QUEUE END')
