"""SSH transport for the original Step06 deployment."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import subprocess,sys,json,tarfile,io,time
root=Path(__file__).resolve().parent
local=root/'local'
local.mkdir(exist_ok=True)
base='/root/workspace/routefm150-original'
ssh=['ssh','-o','BatchMode=yes','-o','ConnectTimeout=15','-o','ServerAliveInterval=15','-o','ServerAliveCountMax=4']
stage=sys.argv[1]
nodes=sys.argv[2:] or ['0','2','3','4']
def job(n):
    host='llm-router-'+n if n!='0' else 'deepswe'
    data=None
    pre=''
    if stage=='install':
        buf=io.BytesIO()
        prior=sorted(r['issue'] for count in (9,30) for r in json.loads((root.parents[1]/f'fixed-effort-{count}/cases.json').read_bytes()))
        with tarfile.open(fileobj=buf,mode='w:gz') as tar:
            if (local/'pins.json').exists():
                tar.add(local/'pins.json',arcname='pins.json')
            for f in [root/'serve.py',root.parent/'worker.py',root.parent/'queue_runs.py',root/'cases.json',root.parent/'export.py']:
                tar.add(f,arcname=f.name)
            entry=tarfile.TarInfo('prior.json')
            raw=json.dumps(prior).encode()
            entry.size=len(raw)
            tar.addfile(entry,io.BytesIO(raw))
        data=buf.getvalue()
        old='/root/workspace/'+('routefm150-v1' if n!='0' else 'fixed-effort-30-20261213-r1')
        pre=f"mkdir -p {base};cd {base};mkdir -p logs; if ! test -e source.txt; then cp -a {old}/{{code,native,holdout,live,source.txt}} .; fi; "
        if n!='0':pre+='test -e runtime || ln -s /root/workspace/step06-wide-20261213T1143Z/runtime runtime; '
        cmd='tar xzf -; '+(f'runtime/swe/bin/python -Bu worker.py {host} check >logs/check 2>&1;tail -1 logs/check' if n!='0' else 'test -f native/progress.patch;echo installed')
    elif stage in ('forward','model'):
        while not (local/'stop').exists():
            flags=['-N','-o','ExitOnForwardFailure=yes']
            if stage=='model':
                assert n!='0'
                flags+=['-R','127.0.0.1:28553:127.0.0.1:28551']
            elif n=='0':flags+=['-L','127.0.0.1:28551:127.0.0.1:28551']
            else:flags+=['-R','127.0.0.1:28551:127.0.0.1:28551','-R','127.0.0.1:28476:127.0.0.1:28472']
            proc=subprocess.Popen(ssh+flags+[host],stdin=subprocess.DEVNULL)
            while proc.poll() is None:
                if (local/'stop').exists():proc.terminate();return
                time.sleep(3)
            time.sleep(8)
        return
    elif stage=='serve':
        assert n=='0'
        cmd="test ! -f logs/gateway.pid;nohup /root/llm-router/.venv/bin/python -Bu serve.py </dev/null >logs/gateway 2>&1 & echo $! >logs/gateway.pid"
    elif stage in ('profile','test'):
        assert n!='0'
        cmd=f"""curl -fsS --max-time 12 http://127.0.0.1:28553/health >/dev/null
if test -f pause; then flock -n logs/queue.lock mv pause logs/resumed; fi
nohup python3 -Bu queue_runs.py {host} {stage} </dev/null >>logs/queue 2>&1 &
echo $!"""
    elif stage=='export':
        cmd='cat fleet/routing.jsonl' if n=='0' else 'python3 export.py'
    elif stage=='stop':
        assert n=='0'
        cmd='touch fleet/finished'
    else:
        assert stage=='status'
        cmd='tail -6 logs/gateway;wc -l fleet/routing.jsonl' if n=='0' else """df -h / |tail -1
for f in logs/check logs/queue logs/profile.log logs/score.log logs/test.log; do if [ -s $f ];then tail -2 $f|cut -c1-120;fi;done
find runs -name result.json 2>/dev/null |wc -l;find scores -name '*.json' 2>/dev/null|wc -l"""
    for i in range(4):
        p=subprocess.run(ssh+[host,'set -e;umask 077;'+pre+'cd '+base+';'+cmd],input=data,capture_output=True,timeout=120)
        if p.returncode!=255:break
        time.sleep(4)
    if stage=='export' and p.returncode==0:
        (local/(host+'.json')).write_bytes(p.stdout)
    else:print(host,p.returncode,(p.stdout+p.stderr).decode(errors='replace')[-440:],flush=True)
    p.check_returncode()
with ThreadPoolExecutor(len(nodes)) as pool:list(pool.map(job,nodes))
