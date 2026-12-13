"""Copy only the unmodified native executor helpers and this study to a private directory."""
import concurrent.futures, io, subprocess, sys, tarfile
from pathlib import Path
home = Path(__file__).resolve().parent
base = home.parents[1]
remote = "/root/workspace/routefm150-v1"
old = "/root/workspace/step06-wide-20261213T1143Z"
def deploy(host):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf,mode='w:gz') as tar:
        for name in ('worker.py','cases.json'):
            tar.add(home/name,arcname=name)
        for folder in ('live','holdout','native'):
            for f in (base/'studies/step06'/folder).glob('*.py'):
                tar.add(f,arcname=folder+'/'+f.name)
    cmd = f"""set -eu
umask 077
if [ ! -d {remote} ]; then
  mkdir {remote}
  cd {remote}
  cp -a {old}/code {old}/source.txt .
  ln -s {old}/runtime runtime
  mkdir logs
fi
cd {remote}
tar xzf -
sha256sum --quiet -c source.txt
runtime/swe/bin/python -Bu worker.py {host} check"""
    p = subprocess.run(["ssh","-o","BatchMode=yes",host,cmd],input=buf.getvalue(),
                       stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    print(host,p.returncode,p.stdout.decode(errors='replace')[-850:],flush=True)
    p.check_returncode()
with concurrent.futures.ThreadPoolExecutor(4) as pool:
    list(pool.map(deploy,sys.argv[1:] or ["llm-router-"+str(i) for i in range(1,5)]))
