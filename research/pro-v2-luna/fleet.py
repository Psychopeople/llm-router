"""Deploy to private copies of the previous pinned Step06 runtime."""
from pathlib import Path
import sys,time,subprocess as sp,io,tarfile,concurrent.futures as cf,os
compare=os.getenv('LUNA_COMPARE')=='1'
stage=sys.argv[1]
base='/root/workspace/pro-v2-luna50-r1'
def job(i):
    h='llm-router-'+i if i!='0' else 'deepswe'
    ssh=['ssh','-o','BatchMode=yes','-o','ServerAliveInterval=12','-o','ServerAliveCountMax=3','-o','ConnectTimeout=25']
    if i!='0':ssh+=['-J','deepswe']
    if stage=='tunnel':
        flag=['-R','127.0.0.1:28677:127.0.0.1:28676'] if i!='0' else ['-L','127.0.0.1:28676:127.0.0.1:28676']
        if compare:flag[1]=flag[1].replace('2867','2868')
        stop=Path('local/stop-compare' if compare else 'local/stop')
        while not stop.exists():
            p=sp.Popen(ssh+['-o','ExitOnForwardFailure=yes','-N']+flag+[h],stdin=sp.DEVNULL)
            while p.poll() is None:
                if stop.exists():p.terminate();return
                time.sleep(3)
            time.sleep(5)
        return
    pre=f'set -e; umask 077;mkdir -p {base};cd {base};'
    data=b''
    if stage in ('batch','handover','balance'):
        b=io.BytesIO()
        with tarfile.open(fileobj=b,mode='w:gz') as tar:
            tar.add('worker.py',arcname='worker_compare.py')
            tar.add('batch.py')
            tar.add('pins.json')
        data=b.getvalue()
        py='/root/swe-venv/bin/python' if i=='0' else 'runtime/swe/bin/python'
        port='28686' if i=='0' else '28687'
        cmd=f'tar xzf -;mkdir -p comparison;flock -n comparison/batch.lock true;curl -fsS --max-time 15 http://127.0.0.1:{port}/health;LUNA_PORT={port} LUNA_ARM=none {py} -Bu worker_compare.py check;nohup {py} -Bu batch.py {i} </dev/null >>comparison/run.log 2>&1 & echo $!'
        if stage in ('handover','balance'):
            cmd=f'tar xzf -;mkdir comparison/{stage};nohup {py} -Bu batch.py {i} --handover </dev/null >>comparison/run.log 2>&1 & echo $!'
    elif stage=='batchstatus':
        cmd='df -h /|tail -1;flock -n comparison/batch.lock echo idle||true;tail -6 comparison/run.log|cut -c1-95;find comparison -name done.json|wc -l;grep ERROR comparison/run.log|tail -5 ||true'
    elif stage=='deploy':
        b=io.BytesIO()
        with tarfile.open(fileobj=b,mode='w:gz') as tar:
            for name in ['cases.json','worker.py','local/tasks.tgz','pins.json']:
                tar.add(name,arcname=Path(name).name)
            queues={'0':[], '1':[1,5,16,24,37,42,46,15,35,44,49,7,17,28],
                    '2':[3,6,14,23,26,31,8,9,22,10,20,38,39,48],
                    '4':[4,13,29,41,45,36,43,21,33,40,47],
                    '3':[0,2,18,11,12,19,27,30,32,34,25]}
            assert sorted(sum(queues.values(),[]))==list(range(50))
            q=queues[i]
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
    elif stage=='receipts':
        assert i=='0'
        cmd='cat comparison-gateway/routing.jsonl'
    elif stage in ('tests','snapshot'):
        assert stage=='snapshot' or i!='0'
        cmd="""python3 - <<'PY'
import json,re,pathlib
out={}
lines=open("records.jsonl").readlines()
for line in lines:
    t=json.loads(line)["id"]
    data=(pathlib.Path("runs")/t/"verification.log").read_text(errors="replace")
    def read(pattern):
        v=re.findall("^"+pattern+"$",data,re.M)
        assert len(v)==1,(t,pattern)
        return v[0]
    out[t]=dict(required=int(read("Required tests: ([0-9]+)")),passed=int(read("Required tests that passed: ([0-9]+)")),result=read("RESULT: (PASSED|FAILED)"))
print(json.dumps([out,lines]))
PY"""
        if stage=='snapshot':
            cmd=cmd.replace('lines=open("records.jsonl").readlines()', 'lines=[p.read_text()+chr(10) for p in pathlib.Path("comparison").glob("*/*/done.json")]').replace('pathlib.Path("runs")','pathlib.Path("comparison")/json.loads(line)["arm"]').replace('out[t]=','out.setdefault(json.loads(line)["arm"],{})[t]=')
    elif stage=='export':
        cmd='cat fleet/routing.jsonl' if i=='0' else 'cat records.jsonl'
    elif stage=='stop':
        assert i=='0'
        cmd='touch fleet/finished'
    elif stage=='run':
        assert i!='0'
        cmd='flock -n worker.lock true;curl -fsS --max-time 15 http://127.0.0.1:28677/health;if test -f pause;then mv pause resumed;fi;nohup runtime/swe/bin/python -Bu worker.py run </dev/null >>worker.log 2>&1 & echo $!'
    else:
        assert stage=='status'
        cmd='wc -l fleet/routing.jsonl || true' if i=='0' else 'df -h /|tail -1;flock -n worker.lock echo idle || true;grep -E "BLOCK|GRADED|PULL|READY|Error:" worker.log|tail -4|cut -c1-120;wc -l records.jsonl||true;tail -1 pull.log|cut -c1-85'
    for _ in range(4):
        p=sp.run(ssh+[h,pre+cmd],input=data,capture_output=True)
        if p.returncode!=255:break
        time.sleep(3)
    if stage=='receipts' and not p.returncode:
        Path('local/compare/gateway.jsonl').write_bytes(p.stdout)
    elif stage in ('tests','snapshot') and not p.returncode:
        import json
        logs,lines=json.loads(p.stdout)
        dest=Path('local/compare' if stage=='snapshot' else 'local')
        dest.mkdir(exist_ok=True)
        (dest/(i+'-tests.json')).write_text(json.dumps(logs))
        (dest/(i+'.jsonl')).write_bytes(''.join(lines).encode())
    elif stage=='export' and not p.returncode:Path('local/'+i+'.jsonl').write_bytes(p.stdout)
    else:print(i,p.returncode,(p.stdout+p.stderr).decode(errors='replace')[-560:],flush=True)
with cf.ThreadPoolExecutor(5) as pool:list(pool.map(job,sys.argv[2:]))

