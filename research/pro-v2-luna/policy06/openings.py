"""Verify actual rendered P2 prompts, container settings and model limits against the archive."""
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
import inspect
import json
import sys

from survey import openings
from .fleet import HERE, ROOT, base, RUN, ARMS, QUEUES, CACHE
from .metrics import read
from .audit import write_csv, check


def fetch(i):
    parts = ["from pathlib import Path\nfrom hashlib import sha256\nimport json\n",
             "KERNELS = " + repr(openings.KERNELS)]
    for fn in (openings.require, openings.digest, openings.kernel_line, openings.settings, openings.extract):
        parts.append(inspect.getsource(fn))
    parts.append("""out=[]
for d in sorted(Path("runs").glob("*/*/generated.json")):
    row=json.loads(d.read_bytes())
    row["index"]=[t["id"] for t in json.loads(Path("../cases.json").read_bytes())].index(row["id"])
    row["ids"]=[json.loads(b)["calibration_id"] for b in (d.parent/"attempts.jsonl").read_bytes().splitlines()]
    out.append(extract(d.parent.parent.name,row,(d.parent/"traj.json").read_bytes(),NODE))
print(json.dumps(out))""".replace("NODE",str(i)))
    blob=base.remote(i, f"cd {RUN};python3 -B -", "\n".join(parts).encode())
    (CACHE/f"{i}.headers.json").write_bytes(blob)
    return json.loads(blob)


def verify(rows, final):
    hist = {(x["arm"],int(x["index"])):x for x in read(ROOT/"survey/openings.csv")}
    seen = {}
    for x in rows:
        arm,i = x["arm"],int(x["index"])
        check(arm in ARMS and i in QUEUES[int(x["node"])] and (arm,i) not in seen, (arm,i))
        seen[arm,i] = x
        for k in ("image_sha256","system_sha256","normalized_sha256","settings_sha256"):
            check(x[k] == hist["session",i][k], (arm,i,k))
    if final:
        pairs = {(x["arm"],int(x["index"])):x for x in read(HERE/"pairs.csv")}
        first = {(x["arm"],int(x["index"])):x for x in read(HERE/"steps.csv")
                 if x["step"] == x["attempt"] == "1"}
        check(seen.keys() == pairs.keys() == first.keys() and len(seen) == 100, "missing header")
        for key, x in seen.items():
            check(x["session"] == pairs[key]["session"] and x["first_id"] == first[key]["request_id"], key)
    paired = [i for i in range(50) if all((a,i) in seen for a in ARMS)]
    for i in paired:
        for k in ("opening_sha256", "system_sha256", "settings_sha256", "image_sha256", "kernel"):
            check(seen["C",i][k] == seen["E",i][k], (i,k))
    print("Matched C/E:", len(paired), "kernels", Counter(seen["C",i]["kernel"] for i in paired))
    for a in ("session","alias","low","medium","high"):
        print("Different uname lines vs",a,[i for i in paired if seen["C",i]["opening_sha256"] != hist[a,i]["opening_sha256"]])
    if final:
        write_csv("openings.csv", [seen[a,i] for i in paired for a in ARMS])


if __name__ == "__main__":
    if "--remote" in sys.argv:
        with ThreadPoolExecutor(5) as pool:
            data=[x for records in pool.map(fetch,range(5)) for x in records]
    else:
        data=list(read(HERE/"openings.csv"))
    verify(data,"--final" in sys.argv)
