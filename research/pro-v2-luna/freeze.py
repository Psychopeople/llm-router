from pathlib import Path
from hashlib import sha256
from collections import Counter
import json,tarfile,io,tomllib
v=Path('../../../SWE-bench_Pro-os/v2')
hashes=dict(reversed(line.split('  ',1)) for line in (v/'SHA256SUMS').read_text().splitlines())
def read(k):
    b=(v/k).read_bytes()
    if sha256(b).hexdigest()!=hashes[k]:b=b.replace(b'\r\n',b'\n')
    assert sha256(b).hexdigest()==hashes[k],k
    return b
hard=set(read('hard51_ids.txt').decode().splitlines())
ids={x.name for x in (v/'tasks').iterdir() if x.is_dir()}
assert len(ids)==642 and len(hard)==51 and hard<ids
cases=sorted(ids-hard,key=lambda t:sha256(('luna-high-v2-50/'+t).encode()).digest())[:50]
print(Counter(t.split('__')[0] for t in cases))
Path('local').mkdir(exist_ok=True)
with tarfile.open('local/tasks.tgz','w:gz') as tar:
    def put(src,target):
        b=read(src)
        f=tarfile.TarInfo(target);f.size=len(b);f.mode=0o755
        tar.addfile(f,io.BytesIO(b))
    put('tooling/configs/mini_toolcall.yaml','mini.yaml')
    rows=[]
    for t in cases:
        p='tasks/'+t+'/'
        image=tomllib.loads(read(p+'task.toml').decode())['environment']['docker_image']
        rows.append(dict(id=t,image=image))
        for k in hashes:
            if k==p+'instruction.md' or k.startswith(p+'tests/'):put(k,k)
manifest=Path('cases.json')
if manifest.exists():assert json.loads(manifest.read_bytes())==rows
else:manifest.write_text(json.dumps(rows,indent=2)+'\n')
