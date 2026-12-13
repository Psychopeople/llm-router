"""Pin public image indices at Docker Hub before using a worker-side mirror."""
from pathlib import Path
import concurrent.futures, hashlib, json, sys
root=Path(__file__).resolve().parent
sys.path.insert(0,str(root.parent))
from stage import fetch
cases=json.loads((root/'cases.json').read_bytes())
def pin(c):
    repo='swebench/sweb.eval.x86_64.'+c['issue'].replace('__','_1776_')
    path=fetch(repo,'manifests','latest')
    return c['issue'],hashlib.sha256(path.read_bytes()).hexdigest()
with concurrent.futures.ThreadPoolExecutor(3) as pool:
    pins=dict(pool.map(pin,[c for c in cases if not c['image'] and c['split'] in sys.argv[1:]]))
(root/'local'/'pins.json').write_text(json.dumps(pins,sort_keys=True))
