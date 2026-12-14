"""Deploy to private copies of the previous pinned Step06 runtime."""
from pathlib import Path
import sys,time,subprocess as sp,io,tarfile,concurrent.futures as cf
stage=sys.argv[1]
base='/root/workspace/pro-v2-luna50-r1'
def job(i):
    h='llm-router-'+i if i!='0' else 'deepswe'
    ssh=['ssh','-o','BatchMode=yes','-o','ServerAliveInterval=12','-o','ServerAliveCountMax=3','-o','ConnectTimeout=25']
    if i!='0':ssh+=['-J','deepswe']
    if stage=='tunnel':
        flag=['-R','127.0.0.1:28677:127.0.0.1:28676'] if i!='0' else ['-L','127.0.0.1:28676:127.0.0.1:28676']
        while not Path('local/stop').exists():
            p=sp.Popen(ssh+['-o','ExitOnForwardFailure=yes','-N']+flag+[h],stdin=sp.DEVNULL)
            while p.poll() is None:
                if Path('local/stop').exists():p.terminate();return
                time.sleep(3)
            time.sleep(5)
        return
    pre=f'set -e; umask 077;mkdir -p {base};cd {base};'
    data=b''
    if stage=='deploy':
        b=io.BytesIO()
        with tarfile.open(fileobj=b,mode='w:gz') as tar:
            for name in ['cases.json','worker.py','local/tasks.tgz','pins.json']:
                tar.add(name,arcname=Path(name).name)
            q={'0':[], '1':[1,5,16,24,37,42,46], '2':[3,6,14,23,26,31], '4':[4,13,29,41,45], '3':[0]}[i]
            entry=tarfile.TarInfo('queue.json')
            raw=str(q).encode()
            entry.size=len(raw)
            tar.addfile(entry,io.BytesIO(raw))
            s=Path('../routefm-150/original/serve.py').read_text().replace('routefm150-original',Path(base).name).replace('28551','28676').replace("c['issue']","c['id']+'-1'").replace('43200','86400').encode()
            f=tarfile.TarInfo('serve.py');f.size=len(s);tar.addfile(f,io.BytesIO(s))
        data=b.getvalue()
        src='../routefm150-original' if i!='1' else '../routefm150-v1'
        cmd=f'tar xzf -;tar xzf tasks.tgz;test -f source.txt || cp -a {src}/{{code,source.txt,live,native}} .;'
        if i!='0':cmd+='test -e runtime || ln -s ../step06-wide-20261213T1143Z/runtime runtime;runtime/swe/bin/python -Bu worker.py check'
    elif stage=='serve':
        assert i=='0'
        cmd='nohup /root/llm-router/.venv/bin/python -Bu serve.py </dev/null >gateway.log 2>&1 & echo $!'
    elif stage=='export':
        cmd='cat fleet/routing.jsonl' if i=='0' else 'cat records.jsonl'
    elif stage=='stop':
        assert i=='0'
        cmd='touch fleet/finished'
    elif stage=='run':
        assert i!='0'
        cmd='curl -fsS --max-time 15 http://127.0.0.1:28677/health;nohup runtime/swe/bin/python -Bu worker.py run </dev/null >>worker.log 2>&1 & echo $!'
    else:
        assert stage=='status'
        cmd='tail -3 gateway.log;wc -l fleet/routing.jsonl || true' if i=='0' else 'df -h /|tail -1;tail -4 worker.log|cut -c1-140; wc -l records.jsonl;tail -2 pull.log'
    for _ in range(4):
        p=sp.run(ssh+[h,pre+cmd],input=data,capture_output=True)
        if p.returncode!=255:break
        time.sleep(3)
    if stage=='export' and not p.returncode:Path('local/'+i+'.jsonl').write_bytes(p.stdout)
    else:print(i,p.returncode,(p.stdout+p.stderr).decode(errors='replace')[-560:],flush=True)
with cf.ThreadPoolExecutor(5) as pool:list(pool.map(job,sys.argv[2:]))

