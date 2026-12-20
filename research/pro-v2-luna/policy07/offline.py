"""Isolated smoke checks and deterministic, prefix-only action comparisons."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from hashlib import sha256
import json
import subprocess
import sys

from dynamic import fleet
from policy06.fleet import replace_once
from survey.plan import CASES_SHA, PINS_SHA, TEMPLATE_SHA, WORKER_SHA
from .build import CACHE, HERE, ROOT
from .bundle import package, compress


def run(node, gateway_only=False):
    files = package(node)
    # Reuse 006's official boundary reconstruction, including all format retries.
    prefix = (ROOT/"policy06"/"replay.py").read_text(encoding="utf8")
    files["prefixes.py"] = replace_once(prefix, "from decision import Decisions, RefinedSession",
                                       "from policy06.decision import Decisions, RefinedSession").encode()
    files["replay.py"] = (HERE/"replay.py").read_bytes()
    if node == 0:
        files["gateway04.py"] = (ROOT/"dynamic"/"gateway04.py").read_bytes()
        files["dynamic/test_evidence.py"] = (ROOT/"dynamic"/"test_evidence.py").read_bytes()
        files["gateway_check.py"] = (HERE/"gateway_check.py").read_bytes()
        for name in ("api.py","gateway.py","__init__.py"):
            files["bridge/"+name] = (ROOT.parents[1]/"studies"/"step06"/"bridge"/name).read_bytes()
    python = "/root/swe-venv/bin/python" if node == 0 else "../runtime/swe/bin/python"
    cmd = """set -eu
p=$(mktemp -d "$PWD/check07.XXXXXXXX")
case "$p" in "$PWD"/check07.????????) ;; *) exit 2 ;; esac
trap 'rm -rf -- "$p"' EXIT
tar xzf - -C "$p"
cd "$p"
export LITELLM_LOCAL_MODEL_COST_MAP=True
"""
    for name, digest in (("cases.json", CASES_SHA), ("pins.json", PINS_SHA),
                         ("mini.yaml", TEMPLATE_SHA), ("worker_compare.py", WORKER_SHA)):
        cmd += f"echo '{digest}  ../{name}' | sha256sum -c - >/dev/null\n"
    cmd += f"echo '{sha256(files['router']).hexdigest()}  router' | sha256sum -c - >/dev/null\n"
    cmd += f"""for arm in E bidir; do
{python} -B worker04.py smoke $arm >smoke.log 2>&1 || {{ tail -8 smoke.log >&2; exit 1; }}
grep -q "SMOKE OK $arm" smoke.log
done
"""
    if node == 0:
        cmd += """/root/llm-router/.venv/bin/python -B gateway04.py check >gateway.log 2>&1 || { tail -8 gateway.log >&2; exit 1; }
grep -q 'GATEWAY MOCK OK' gateway.log
/root/llm-router/.venv/bin/python -B gateway_check.py >wire.log 2>&1 || { tail -10 wire.log >&2; exit 1; }
grep -q 'BIDIR WIRE OK 9 6' wire.log
"""
    if not gateway_only:
        cmd += "python3 -B replay.py\n"
    # No worker run, evaluation, gateway live, network model call or changes to archived runs.
    output = subprocess.run(fleet.ssh(node)+[f"cd {fleet.BASE} && (\n{cmd})"], input=compress(files),
                            capture_output=True, timeout=240)
    if output.returncode:
        raise RuntimeError((node,output.stderr.decode(errors="replace")[-1200:]))
    if gateway_only:
        print("E/bidir worker and gateway mocks OK, 9 wire requests, 6 configuration updates")
        return
    doc = json.loads(output.stdout)
    print(node, "worker mock OK", "gateway mock OK" if not node else "",
          {a:len(v) for a,v in doc.items()}, flush=True)
    return doc


def ledger():
    tasks = json.loads((ROOT/"cases.json").read_bytes())
    result = {}
    for part in ("dynamic","policy06"):
        with (ROOT/part/"steps.csv").open(encoding="utf8",newline="") as stream:
            for row in csv.DictReader(stream):
                if row["arm"] not in ("C","E","session"):
                    continue
                i = int(row["index"])
                result.setdefault((row["arm"],tasks[i]["id"]),[]).append(row)
    if len(result) != 150:
        raise ValueError("Incomplete ledger")
    return result


def verify(snapshots):
    expected = ledger()
    rows = []
    for doc in snapshots:
        for arm, cases in doc.items():
            for case, actions in cases.items():
                prior = expected.pop((arm,case))
                if not prior or len(prior) != len(actions):
                    raise ValueError((arm,case,"missing rows"))
                fork = False
                for action, recorded in zip(actions,prior):
                    if (action["request_id"], action["original"]) != (recorded["request_id"], recorded["effort"]):
                        raise ValueError((arm,case,"wrong request"))
                    different = action["control"] != action["effort"]
                    rows.append(dict(source=arm, index=int(recorded["index"]), step=int(recorded["step"]),
                                     attempt=int(recorded["attempt"]), first_change=int(different and not fork),
                                     after_change=int(fork), **action))
                    fork |= different
    if expected:
        raise ValueError("Missing episodes")
    return sorted(rows,key=lambda r:(r["source"],r["index"],r["step"],r["attempt"]))


def report(rows):
    for arm in ("E","C","session"):
        group = [r for r in rows if r["source"]==arm]
        down = [r for r in group if int(r["delta"])<0]
        print(arm, "n", len(group), "moves", Counter(int(r["delta"]) for r in group),
              "release", Counter(r["signal"] for r in down),
              "first divergence", [(r["index"],r["step"]) for r in group if int(r["first_change"])])


if __name__ == "__main__":
    archive = CACHE/"prefixes.json"
    if not sys.argv[1:]:
        with (HERE/"actions.csv").open(encoding="utf8", newline="") as stream:
            report(list(csv.DictReader(stream)))
        sys.exit(0)
    if sys.argv[1:] == ["--gateway"]:
        run(0, gateway_only=True)
        sys.exit(0)
    if sys.argv[1:] not in (["--fetch"], ["--cached"]):
        sys.exit("Use no option, --fetch, --gateway or --cached")
    if "--fetch" in sys.argv:
        with ThreadPoolExecutor(5) as pool:
            snapshots = list(pool.map(run,range(5)))
        rows = verify(snapshots)
        archive.write_text(json.dumps(snapshots),encoding="utf8")
    else:
        rows = verify(json.loads(archive.read_bytes()))
    report(rows)
    with (CACHE/"actions.csv").open("w",encoding="utf8",newline="") as stream:
        out = csv.DictWriter(stream,list(rows[0]),lineterminator="\n")
        out.writeheader()
        out.writerows(rows)
