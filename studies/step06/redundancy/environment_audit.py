"""Read-only cross-check of the instrumented Step 06 shell, next gateway receipt and official grader."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from pathlib import Path
import re
import sys

from .reader import SETS, HERE, episodes, require, lines, read, read_csv
from ..live.campaign import write_csv

ANSI = re.compile(r"\x1b\[[0-9;]+m")
RUN = re.compile(r"(?m)^Ran (\d+) tests? in [\d.]+s\s*\n\s*(OK|FAILED)\b")
DJANGO = re.compile(r"(?:^|[ ;&\n])(?:\./)?tests/runtests\.py(?: |$)")
NETWORK = re.compile("temporary failure in name resolution|network is unreachable|name or service not known|"
                     "failed to establish a new connection|CERTIFICATE_VERIFY_FAILED|no route to host",re.I)
RUNNERS = {"django":"./tests/runtests.py", "sympy":"bin/test", "sphinx-doc":"tox",
           "astropy":"pytest", "psf":"pytest", "matplotlib":"pytest"}


def classify(repo, t):
    raw = ANSI.sub("", t["raw"])
    cmd, s = t["cmd"], t["s"]
    matches = RUN.findall(raw)
    if matches:
        n, result = matches[-1]
        if int(n)==0:
            yield "zero_tests"
        elif repo=="django" and DJANGO.search(cmd):
            yield "django_"+result.lower()
    if 'Error importing plugin "probe"' in raw and "No module named 'probe'" in raw:
        yield "probe_import"
    if "UnicodeDecodeError: 'ascii'" in raw and repo=="astropy":
        yield "edit_decode_error"
    if t["e"]["timeout"]=="True":
        yield "timeout"
    if t["e"]["rg_missing"]=="True":
        yield "rg_missing"
    if NETWORK.search(raw):
        yield "network"
    if s["kind"]=="submitted" and s["tests"]=="unknown":
        yield "unknown_at_submission"
    for module in ("numpy","Cython","tests.settings"):
        if f"ModuleNotFoundError: No module named '{module}'" in raw:
            yield "import_"+module
    if "/python: No module named pytest" in raw:
        yield "pytest_missing"


def audit(root=Path("experiments")):
    snapshots = {k:root/v/"snapshots/final" for k,v in SETS.items()}
    routes = {}
    for snap in snapshots.values():
        for f in (snap/"deepswe").rglob("routing.jsonl"):
            for v in lines(f):
                require(v["calibration_id"] not in routes,"Duplicate gateway receipt")
                routes[v["calibration_id"]]=v
    rows=[]
    grades=[]
    for name,r,items,patch in episodes(root):
        iid,arm = r["issue"],r["arm"]
        repo=iid.split("__")[0]
        host=snapshots[name]/r["host"]
        base=host
        for _ in range(r["iteration"]):
            base=host/"recovery"/lines(base/"runs"/arm/iid/"attempts.jsonl")[-1]["calibration_id"]
        folder=base/"runs"/arm/iid
        env=read(folder/"environment.json")
        task=read(folder/(iid+".traj.json"))["messages"][1]["content"]
        meta=dict(cohort=name,issue=iid,arm=arm,resolved=int(r["resolved"]))
        grade=read(base/"scores"/arm/(iid+".json"))
        require(grade["resolved"]==r["resolved"] and grade["patch_sha256"]==r["patch"], "Grade mismatch")
        output=b""
        runner="no_patch"
        if patch:
            log=host/"evaluation/logs/run_evaluation"/grade["grade_id"]/arm/iid
            script=(log/"eval.sh").read_bytes()
            output=(log/"test_output.txt").read_bytes()
            require(sha256(script).hexdigest()==grade["script"] and sha256(output).hexdigest()==grade["output"],
                    "Unverified grade inputs")
            runner=RUNNERS[repo]
            command=script.rsplit(b">>>>> Start Test Output",1)[1].splitlines()[1]
            require(runner.encode() in command.split(),"Unexpected official runner")
        grades.append(dict(**meta,pytest_required=int("with python -m pytest." in task),
                           pytest=env.get("pytest") or "absent",runner=runner,
                           local_tests=items[-1]["s"]["tests"],submitted=int(bool(patch)),
                           official_cert_error=int(b"CERTIFICATE_VERIFY_FAILED" in output)))
        for j,t in enumerate(items):
            s=t["s"]
            nxt=routes[items[j+1]["s"]["calibration_id"]] if j+1<len(items) else {}
            if nxt.get("progress_status")=="accepted":
                require(nxt["progress_from"]==s["calibration_id"],"Stale decision")
            for tag in classify(repo,t):
                rows.append(dict(**meta,ordinal=t["n"],request=t["e"]["request"],flag=tag,
                    exit_code=t["code"],changed=int(bool(s["changed"])),kind=s["kind"],tests=s["tests"],
                    elapsed_ms=(t["event"] or {}).get("action_ms",""),path_lib=int("PYTHONPATH=lib" in t["cmd"]),
                    next_status=nxt.get("progress_status",""),next_rule=nxt.get("reason",""),
                    previous=nxt.get("prev_profile") or "",effort=nxt.get("target_effort") or ""))
    return {"environment_runs.csv":grades,"environment_flags.csv":rows}


if __name__=="__main__":
    for filename,rows in audit().items():
        if len(sys.argv)>1:
            out=Path(sys.argv[1])
            out.mkdir(exist_ok=True,parents=True)
            write_csv(out/filename,rows)
        else:
            published=read_csv(HERE/"evidence"/filename)
            require(published==[{k:"" if v is None else str(v) for k,v in row.items()} for row in rows],
                    "Published results differ")
        print(filename,len(rows),Counter(x.get("flag",x["cohort"]) for x in rows))
