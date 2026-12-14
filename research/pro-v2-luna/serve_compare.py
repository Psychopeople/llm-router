"""Use only the original deepswe configuration, never a worker credential."""
from pathlib import Path
import sys,os,time,json
from types import SimpleNamespace
import yaml
home=Path.cwd()
assert home.name=='pro-v2-luna50-r1'
os.umask(0o077)
sys.path[:0]=[str(home/'code'),str(home)]
from native.gateway import prepare
prepare(home)
for line in Path("/root/llm-router/.env").read_text().splitlines():
    if line.startswith(("OPENAI_API_KEY=","OPENAI_BASE_URL=")):
        name,value=line.split('=',1)
        os.environ[name]=value.strip().strip('"')
assert os.environ['OPENAI_BASE_URL'].rstrip('/')=='https://api.openai.com/v1'
from scripts.run_calibration import plan_for
from scripts.run_swebench_suite import gateway
cases=json.loads(Path("cases.json").read_bytes())
arms=['low','medium','high']
plan,cfg=plan_for(home.name,mode='effort',strategies=arms,cases={c['id']+'-1':'unused.py' for c in cases})
assert plan['model']=='gpt-6-luna' and not cfg['progress_routing'] and not cfg['progress_shadow']
assert all(p['extra_body']['reasoning_effort']==p['id'] for p in cfg['profiles'])
p=next(p for p in cfg['profiles'] if p['id']=='low')
cfg['profiles']=[*cfg['profiles'],dict(p,id='none',extra_body={'reasoning_effort':'none'})]
log=home/'comparison-gateway'
log.mkdir(exist_ok=True)
settings=log/'settings.yaml'
settings.write_text(yaml.safe_dump(cfg))
with gateway(SimpleNamespace(manage_gateway=True,port=28686),log,config_path=settings):
    print('READY',flush=True)
    end=time.monotonic()+259200
    while not (log/'finished').exists() and time.monotonic()<end:time.sleep(3)
