"""Release only this experiment's new, pinned and fully graded worker images."""
from pathlib import Path
import subprocess as sp
import json,sys,shutil
assert Path.cwd().name=="routefm150-original"
cases={c['issue']:c for c in json.loads(Path('cases.json').read_bytes())}
pins=json.loads(Path('pins.json').read_bytes())
def docker(*args):
    return sp.check_output(['docker',*args],text=True).strip()
for line in Path('logs/staged.jsonl').read_text().splitlines():
    t,ident,ref,name=json.loads(line)
    if t not in pins or cases[t]['image'] or ident!='sha256:'+pins[t]:continue
    repo="swebench/sweb.eval.x86_64."+t.replace("__","_1776_")
    if name!=repo+':latest' or ref!='docker.1ms.run/'+repo+'@'+ident:continue
    if not all((Path('scores')/a/(t+'.json')).is_file() for a in ('low','medium','high')):continue
    info=sp.run(['docker','image','inspect',name],capture_output=True)
    if info.returncode:continue
    image=json.loads(info.stdout)[0]
    tags=set(image['RepoTags'] or [])
    if image['Id']!=ident or name not in tags or tags-{name,ref}:continue
    if docker('ps','-aq','--filter','ancestor='+ident):continue
    print(t,ident,flush=True)
    if sys.argv[1:]==['--apply']:
        docker('image','rm','--no-prune',name)
        if ref in tags and not docker('ps','-aq','--filter','ancestor='+ident):
            if sp.run(['docker','image','inspect',ref],capture_output=True).returncode==0:
                docker('image','rm','--no-prune',ref)
        with open('logs/released.jsonl','a') as f:print(line,file=f)
print('free MB',shutil.disk_usage('.').free//1024**2)
