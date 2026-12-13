"""Isolated fixed-effort tasks, native mini 2.4.6 and SWE-bench harness."""
from pathlib import Path
import sys, os, json, hashlib, subprocess, importlib.metadata, shutil, time, threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

home=Path.cwd()
sys.path[:0]=[str(home/'code'),str(home)]
os.umask(0o077)
original=home.name=='routefm150-original'
port=28553 if original else 28475
arms=['low','medium','high']
def read(p):return json.loads(Path(p).read_bytes())
cases=read('cases.json')
host,phase=sys.argv[1:3]
assert len({x['issue'] for x in cases})==len(cases)==150
assert not os.environ.get('OPENAI_API_KEY') and (original or home.name=='routefm150-v1')
os.environ.update(HF_DATASETS_CACHE=str(home/'runtime/datasets'),HF_HUB_OFFLINE='1',
    HF_DATASETS_OFFLINE='1',PYTHON_DOTENV_DISABLED='1',MSWEA_SILENT_STARTUP='1',
    LITELLM_LOCAL_MODEL_COST_MAP='True',MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT='1',
    MSWEA_GLOBAL_CONFIG_DIR=str(home/'.mini'),NO_PROXY='127.0.0.1,localhost',no_proxy='127.0.0.1,localhost')
from live.design import SOURCE
assert hashlib.sha256(Path('source.txt').read_bytes()).hexdigest()==SOURCE
from scripts.run_calibration import plan_for
from native import executor as ex
from scripts.effort_plan import session_for,worker_profile
from holdout.worker import prepare,check_workspace,score
from live.experiment import verify_image
if original:
    from live.resume import fresh_connections
    fresh_connections(port)

versions=[importlib.metadata.version(p) for p in ['mini-swe-agent','swebench','litellm','datasets']]
assert versions==['2.4.6','5.0.2','1.113.2','5.2.0'],versions
plan,config=plan_for(home.name,mode='effort',strategies=arms,cases={c['issue']:'unused.py' for c in cases})
assert plan['groups']==arms and plan['model']=='gpt-6-luna' and plan['output_limit']==16384
assert all(plan['limits'][k]==v for k,v in [('step_limit',30),('cost_limit',0.1),('wall_time_limit_seconds',1800)])
assert not config['progress_routing'] and not config['progress_shadow']
manifest=Path('manifest-'+hashlib.sha256(Path('cases.json').read_bytes()).hexdigest()[:12]+'.json' if original else 'manifest.json')
if not manifest.exists():
    manifest.write_text(json.dumps(plan,indent=2))
assert read(manifest)==plan
def fixed_model(plan,directory,port):
    a=directory.parent.name
    cfg=ex.official()['model']
    cfg['model_name']=a
    cfg['model_kwargs'].update(api_base=f'http://127.0.0.1:{port}/v1',api_key='router-local' if original else Path('.persistent').read_text().strip(),
                    custom_llm_provider='openai',max_completion_tokens=16384,timeout=430,num_retries=0)
    # The relay omits cache billing details. Compare all arms at the same flat reference price.
    profile=worker_profile(plan,a)
    if not original:profile=profile.model_copy(update=dict(cache_write_per_1m=None,
                                          cache_write_12h_per_1m=None,cache_discount=1.0))
    return ex.RoutedModel(profile=profile,output_dir=directory,protocol='native',
                   session=session_for(dict(plan,run_id=home.name),a,directory.name),targets_declared=None,**cfg)
ex.model_for=fixed_model
ex.GUIDES.update({a:None for a in arms})
assert all(ex.settings(plan,a)==ex.settings(plan,'P2') for a in arms)
batch=[dict(c,order=arms) for c in cases if c['host']==host]
if phase in ('score','score_available'):
    selected=[c for c in batch if c['issue'] in sys.argv[3:]]
    assert selected
    if phase=='score_available':
        for c in selected:
            c['order']=[a for a in arms if (home/'runs'/a/c['issue']/'result.json').is_file()]
            assert c['order']
    score(selected,SimpleNamespace(repair=False,jobs=1))
    sys.exit()
instances=ex.agent.select(plan)
ex.agent.check_environment=lambda env,instance:check_workspace(ex.agent,env,instance)
assert all(instances[c['issue']]['base_commit']==c['base_commit'] for c in batch)
if phase=='check':
    print('READY',len(batch),versions)
    sys.exit()
assert phase in ('profile','test')
batch=[c for c in batch if c['split']==phase and (len(sys.argv)==3 or c['issue'] in sys.argv[3:])]
def run_case(c):
    iid=c['issue']
    if all((home/'scores'/a/(iid+'.json')).exists() for a in arms):return
    assert shutil.disk_usage(home).free>1.5e9
    pin=prepare(ex.agent,c,instances[iid])
    assert not c['image'] or c['image']==pin['environment']['image']
    verify_image(pin)
    def run(a):
        path=home/'runs'/a/iid
        if not (path/'result.json').exists():
            if path.exists():
                attempts=path/'attempts.jsonl'
                if attempts.exists() and any(json.loads(x).get("error_class") in ("ContentPolicyViolationError","BadRequestError")
                                              for x in attempts.read_bytes().splitlines()):
                    raise RuntimeError("Quarantined upstream refusal")
                prev=home/'interrupted'/a/(iid+'-'+str(time.time_ns()))
                prev.parent.mkdir(parents=True,exist_ok=True)
                path.rename(prev)
            ex.episode(home,plan,instances[iid],pin,a,port)
        result=read(path/'result.json')
        assert result['model_calls'] and result['status'] in ('Submitted','LimitsExceeded','TimeExceeded','RepeatedFormatError'),result
    with ThreadPoolExecutor(3 if original else 2) as pool:
        list(pool.map(run,arms))
    print('GENERATED',iid,flush=True)

with ThreadPoolExecutor(2 if original else 1) as pool:
    jobs=[pool.submit(run_case,c) for c in batch]
    for c,j in zip(batch,jobs):
        try:j.result()
        except Exception as e:print('CHECK',c['issue'],type(e).__name__,str(e)[:190],flush=True)
