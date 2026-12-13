"""Only operates on our private experiment directory. Idempotent launch via flock."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json, subprocess, sys, time, io, tarfile

root=Path(__file__).resolve().parent
base="/root/workspace/routefm150-v1"
stage=sys.argv[1]
def remote(i):
    host="llm-router-"+str(i)
    data=None
    if stage=="update":
        stream=io.BytesIO()
        with tarfile.open(fileobj=stream,mode='w:gz') as tar:
            for name in ('worker.py','queue_runs.py','export.py'):
                tar.add(root/name,arcname=name)
        data=stream.getvalue()
        command="tar xzf - && sha256sum worker.py queue_runs.py"
    elif stage in ('profile','test'):
        command=f"""set -e
test -s .persistent
test -s queue_runs.py
if test -e pause; then mv pause logs/pause-$(date +%s); fi
nohup python3 -Bu queue_runs.py {host} {stage} </dev/null >>logs/queue_run 2>&1 &
echo STARTED $!"""
    elif stage=="export":
        command="python3 export.py"
    else:
        assert stage=="status"
        command="""df -BM / | tail -1
printf 'results/scores ';find runs -name result.json 2>/dev/null|wc -l; find scores -name '*.json' 2>/dev/null |wc -l
for p in logs/queue_run logs/profile.log logs/score.log logs/test.log; do
if test -s $p; then tail -2 $p|cut -c1-125;fi;done
if test -s logs/staged.jsonl; then wc -l logs/staged.jsonl;fi
if test -s logs/q1;then tail -1 logs/q1|cut -c1-75;fi
docker images --format '{{.Repository}}'|grep -c swebench || true"""
    for n in range(5):
        try:
            r=subprocess.run(["ssh","-o","BatchMode=yes","-o","ConnectTimeout=18",host,
                              "cd "+base+" || exit 1; umask 077; "+command],
                             input=data,capture_output=True,timeout=80)
            if r.returncode!=255:break
        except subprocess.TimeoutExpired:
            if n==4:raise
        time.sleep(3+n*4)
    if stage=="export" and r.returncode==0:
        items=json.loads(r.stdout)
        for row in items:
            assert row["arm"] in ("low","medium","high") and row["task"] in valid[host]
            folder=root/"local/records"/row["task"]
            folder.mkdir(exist_ok=True,parents=True)
            (folder/(row["arm"]+".json")).write_text(json.dumps(row,indent=2))
        print(host,len(items),flush=True)
    else:
        print(host,r.returncode,(r.stdout+r.stderr).decode(errors="replace")[-720:],flush=True)
    r.check_returncode()

valid={}
for c in json.loads((root/"cases.json").read_bytes()):
    valid.setdefault(c["host"],set()).add(c["issue"])
with ThreadPoolExecutor(4) as pool:
    list(pool.map(remote,sys.argv[2:] or [1,2,3,4]))
