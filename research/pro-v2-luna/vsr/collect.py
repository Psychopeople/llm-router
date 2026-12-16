"""Read-only export of request-boundary evidence from the frozen Pro workers."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import time

LOCAL = Path(__file__).resolve().parents[1] / "local" / "vsr"
# Only the public opening instruction and structural facts about subsequent
# messages are needed. Never export commands, tool contents, or verifier data.
EXPORT = r"""
import json, pathlib
out = []
for pattern in ('runs/*/done.json', 'comparison/*/*/done.json'):
    for path in pathlib.Path('.').glob(pattern):
        d = path.parent
        m = json.loads((d/'traj.json').read_bytes())['messages']
        assert [x['role'] for x in m[:2]] == ['system', 'user']
        turns = []
        for j,x in enumerate(m):
            extra = x.get('extra', {})
            if 'calibration_id' not in extra:
                continue
            calls = 0
            while m[j-1-calls]['role']=='tool':
                calls += 1
            tools = m[j-calls:j]
            turns.append(dict(id=extra['calibration_id'], last=m[j-1]['role'],
                              after_tool=m[j-1]['role']=='user' and m[j-2]['role']=='tool',
                              results=calls, failed=sum(bool(y['extra']['returncode']) for y in tools),
                              retry=m[j-1].get('extra',{}).get('interrupt_type')=='FormatError'))
        out.append(dict(task=d.name, arm='high' if pattern.startswith('runs') else d.parent.name,
                        opening=m[1]['content'], turns=turns))
print(json.dumps(out))
"""


def fetch(node):
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]
    host = ["-J", "deepswe", f"llm-router-{node}"] if node else ["deepswe"]
    cmd = ssh + host + ["cd /root/workspace/pro-v2-luna50-r1 && python3 -B -"]
    for k in range(4):
        r = subprocess.run(cmd, input=EXPORT.encode(), capture_output=True, timeout=100)
        if r.returncode != 255:
            break
        time.sleep(2 + k)
    if r.returncode:
        raise RuntimeError(node, r.stderr.decode(errors="replace")[-400:])
    records = json.loads(r.stdout)
    print(node, len(records), flush=True)
    return records


if __name__ == "__main__":
    LOCAL.mkdir(exist_ok=True, parents=True)
    with ThreadPoolExecutor(5) as pool:
        items = [v for batch in pool.map(fetch, range(5)) for v in batch]
    (LOCAL / "boundaries.json").write_text(json.dumps(items), encoding="utf8")
