from pathlib import Path
import sys,os,subprocess as sp,json,yaml,time,hashlib,shutil,fcntl
home=Path.cwd()
assert home.name=='pro-v2-luna50-r1'
sys.path[:0]=[str(home/'code'),str(home)]
os.environ.update(MSWEA_SILENT_STARTUP='1',MSWEA_GLOBAL_CONFIG_DIR=str(home/'.mini'),LITELLM_LOCAL_MODEL_COST_MAP='True',PYTHON_DOTENV_DISABLED='1',MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT='1',NO_PROXY='127.0.0.1,localhost')
from native.executor import RoutedModel, DefaultAgent
from minisweagent.environments.docker import DockerEnvironment
from scripts.run_calibration import plan_for
from scripts.effort_plan import worker_profile
from live.resume import fresh_connections
arm=os.getenv('LUNA_ARM','high')
assert arm in ('none','low','medium','high')
port=int(os.getenv('LUNA_PORT','28677'))
fresh_connections(port)
cases=json.loads(Path('cases.json').read_bytes())
plan,_=plan_for(home.name,mode='effort',strategies=['low','medium','high'],cases={c['id']+'-1':'unused.py' for c in cases})
profile=worker_profile(plan,arm if arm!='none' else 'low')
if arm=='none':profile=profile.model_copy(update=dict(id=arm,extra_body={'reasoning_effort':arm}))
def setup():
    c=yaml.safe_load(Path('mini.yaml').read_bytes())
    c['agent'].pop('mode',None)
    c['agent']['wall_time_limit_seconds']=2940
    c['model'].pop('model_class',None)
    c['model']['model_kwargs'].update(api_base='http://127.0.0.1:28677/v1',api_key='router-local',custom_llm_provider='openai',timeout=240,num_retries=0,max_completion_tokens=16384)
    if arm!='high':
        kw=c['model']['model_kwargs']
        kw.pop('reasoning_effort',None)
        assert 'reasoning' not in kw
        kw['api_base']=f'http://127.0.0.1:{port}/v1'
    return c
def model(t,d,c):
    name=home.name if arm=='high' else home.name+'-'+arm
    return RoutedModel(profile=profile,output_dir=d,protocol='native',session=hashlib.sha256((name+t).encode()).hexdigest()[:32],model_name=arm,**c['model'])
if sys.argv[1]=='check':
    c=setup()
    a=DefaultAgent(model('check',home,c),None,**c['agent'])
    print('READY',profile.upstream_model,c['agent']['step_limit'],profile.cost_in_per_1m)
    sys.exit()
def docker(*args,data=None,timeout=300):
    return sp.run(['docker',*args],input=data,stdout=sp.PIPE,timeout=timeout,check=True).stdout
def run(t,image,d):
    c=setup()
    env=DockerEnvironment(image=image,cwd='/',run_args=['--rm','--network=none','--pull=never','--cpus=1','--memory=4g'],container_timeout='60m',**c['environment'])
    try:
        cid=env.container_id
        wd=docker('exec',cid,'bash','-c','cd /app 2>/dev/null || cd /testbed; git rev-parse --show-toplevel').decode().strip()
        assert wd in ['/app','/testbed']
        env.config.cwd=wd
        m=model(t,d,c)
        a=DefaultAgent(m,env,output_path=d/'traj.json',**c['agent'])
        start=time.monotonic()
        info=a.run((home/'tasks'/t/'instruction.md').read_text())
        status=info['exit_status']
        assert status in ('Submitted','LimitsExceeded','TimeExceeded','RepeatedFormatError'),status
        # The submission tool can leave .git/index.lock when its command times out.
        # Rebuild the staged diff against HEAD in a separate temporary index.
        patch=docker('exec','-w',wd,cid,'bash','-c','if test -e .git/index.lock; then export GIT_INDEX_FILE=/tmp/luna-final-index; git read-tree HEAD || exit 1; fi; git add -A && git diff --cached')
        (d/'model.patch').write_bytes(patch)
        row=dict(id=t,session=m.session,status=status,seconds=round(time.monotonic()-start,2),image=image,patch_bytes=len(patch),sha256=hashlib.sha256(patch).hexdigest())
        (d/'generated.json').write_text(json.dumps(row))
    finally:env.cleanup()

def verify(t,image,d):
    cid=docker('run','--rm','-d','--pull=never','--memory=4g','--cpus=1','--ulimit','nofile=65536:65536',image,'sleep','3600').decode().strip()
    try:
        docker('cp',str(d/'model.patch'),cid+':/tmp/replay.patch')
        if (d/'model.patch').stat().st_size:
            docker('exec',cid,'bash','-c','cd /app 2>/dev/null || cd /testbed;git apply --verbose /tmp/replay.patch || git apply --3way /tmp/replay.patch || patch --fuzz=3 -p1 -i /tmp/replay.patch')
        docker('cp',str(home/'tasks'/t/'tests'),cid+':/tests')
        with (d/'verification.log').open('wb') as f:
            r=sp.run(['docker','exec',cid,'bash','/tests/test.sh'],stdout=f,stderr=sp.STDOUT,timeout=3000)
        docker('cp',cid+':/logs/verifier',str(d/'verifier'))
        reward=int(docker('exec',cid,'cat','/logs/verifier/reward.txt'))
        assert reward in (0,1) and (r.returncode==0)==bool(reward)
        if not reward and b'RESULT: FAILED' not in (d/'verification.log').read_bytes():raise ValueError('manual verifier review')
        return reward
    finally:sp.run(['docker','rm','-f',cid],stdout=sp.DEVNULL)
def measure(t,d):
    rows=[json.loads(x) for x in (d/'attempts.jsonl').read_bytes().splitlines()]
    summary=json.loads((d/'generated.json').read_bytes())
    ids=[]
    for q in rows:
        assert q['session']==summary['session'] and q['model']=='gpt-6-luna'
        ids.append(q['calibration_id'])
    summary.update(ids=ids,estimated_nano=sum(round(q['estimate']*1e9) for q in rows))
    return summary

def prefetch(i):
    # Only overlap known small images with the current solve.
    if i is None or shutil.disk_usage('.').free<12_000_000_000:return
    key=cases[i]['id']
    if not key.startswith(('instance_ansible__','instance_navidrome__','instance_qutebrowser__')):return
    ref='ghcr.1ms.run/scaleapi/swe-bench_pro-v2@'+pins[key]
    with open('prefetch.log','ab') as log:
        return sp.Popen(['timeout','1800','docker','pull',ref],stdout=log,stderr=sp.STDOUT)

def process(i,following):
    t,image=cases[i]['id'],cases[i]['image']
    d=home/'runs'/t
    if (d/'done.json').exists():return
    if d.exists() and (d/'attempts.jsonl').exists() and not (d/'generated.json').exists():raise ValueError('incomplete generation')
    d.mkdir(exist_ok=True,parents=True)
    digest=pins[image.split(':')[1]]
    ref=image.split(':')[0]+'@'+digest
    mirror=ref.replace('ghcr.io','ghcr.1ms.run')
    print('PULL',i,t[:24],flush=True)
    def exists(x):return sp.call(['docker','image','inspect',x],stdout=sp.DEVNULL,stderr=sp.DEVNULL)==0
    with open('pull.log','ab') as log:
        if not exists(ref) and not exists(mirror):
            for k in [mirror,mirror,ref]:
                if sp.call(['timeout','2700','docker','pull',k],stdout=log,stderr=sp.STDOUT)==0:break
    use=ref if exists(ref) else mirror
    assert exists(use) and shutil.disk_usage('.').free>850000000
    print('READY',i,flush=True)
    loader=prefetch(following)
    if not (d/'generated.json').exists():
        sp.run(['curl','-fsS','--retry','6','--retry-all-errors','--max-time','20','http://127.0.0.1:28677/health'],check=True)
        run(t,use,d)
    row=measure(t,d)
    row.update(resolved=verify(t,use,d),index=i)
    (d/'done.json').write_text(json.dumps(row))
    with open('records.jsonl','a') as f:print(json.dumps(row),file=f)
    print('GRADED',i,row['resolved'],flush=True)
    if loader:loader.wait()

def release(i):
    case=cases[i]
    done=home/'runs'/case['id']/'done.json'
    if not done.exists():return
    row=json.loads(done.read_bytes())
    assert row['index']==i and row['id']==case['id'] and row['resolved'] in (0,1)
    tag=case['image']
    repo,key=tag.split(':')
    assert repo=='ghcr.io/scaleapi/swe-bench_pro-v2' and key==case['id']
    ref=repo+'@'+pins[key]
    assert row['image'] in [ref,ref.replace('ghcr.io','ghcr.1ms.run')]
    for x in [row['image'],tag]:
        p=sp.run(['docker','image','inspect',x],capture_output=True)
        if p.returncode:continue
        obj=json.loads(p.stdout)[0]
        if row['image'] not in obj['RepoDigests']:continue
        if docker('ps','-aq','--filter','ancestor='+obj['Id']).strip():continue
        sp.run(['docker','image','rm','--no-prune',x],stdout=sp.DEVNULL)

if __name__ == '__main__':
    if sys.argv[1]=='arm':
        assert arm!='high'
        i=int(sys.argv[2])
        t=cases[i]['id']
        image=sys.argv[3]
        assert image.endswith('@'+json.loads(Path('pins.json').read_bytes())[t])
        d=home/'comparison'/arm/t
        d.mkdir(parents=True,exist_ok=True)
        if (d/'done.json').exists():sys.exit()
        if not (d/'generated.json').exists():
            assert not (d/'attempts.jsonl').exists(),'partial generation'
            sp.run(['curl','-fsS','--retry','6','--retry-all-errors','--max-time','20',f'http://127.0.0.1:{port}/health'],check=True)
            run(t,image,d)
        row=measure(t,d)
        with open('comparison/verify.lock','a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            row.update(resolved=verify(t,image,d),index=i,arm=arm)
            (d/'completed.tmp').write_text(json.dumps(row))
            (d/'completed.tmp').replace(d/'done.json')
        print('GRADED',i,arm,row['resolved'])
        sys.exit()
    lock=open('worker.lock','a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    pins=json.loads(Path('pins.json').read_text())
    if sys.argv[1]=='review':
        i=int(sys.argv[2])
        t=cases[i]['id']
        original=home/'runs'/t
        row=json.loads((original/'done.json').read_bytes())
        image=row['image']
        assert row['resolved']==0 and image.endswith('@'+pins[t])
        assert hashlib.sha256((original/'model.patch').read_bytes()).hexdigest()==row['sha256']
        dest=home/'reviews'/t
        dest.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(original/'model.patch',dest/'model.patch')
        docker('pull',image,timeout=2700)
        print('REVIEW',i,verify(t,image,dest))
        release(i)
        sys.exit()
    queue=json.loads(Path('queue.json').read_text())
    for i,following in zip(queue,queue[1:]+[None]):
        if Path('pause').exists():break
        try:
            process(i,following)
            release(i)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print('BLOCK',i,type(e).__name__,flush=True)
            break

