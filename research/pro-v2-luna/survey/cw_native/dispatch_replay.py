"""Run the frozen CodeWhale Rust dispatcher outside the formal worker.

An offline extension of the catalog harness. Replace only the mock backend
and fixture cost switch, leaving the upstream eligibility, selection, fallback
and TUI preference code intact. Never send a prompt, call a model or use a grade.
"""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from . import JOINT, binary
from .prepare import HERE
from .test_catalog_contract import pinned_files, audit_program, toolchain


def require(ok, context):
    if not ok:
        raise ValueError("CodeWhale dispatch "+context)


def build_fixture():
    code = audit_program(pinned_files())
    # Both points are part of the test fixture, not archive content.
    saving = "fn auto_cost_saving(&self) -> bool { false }"
    function = "async fn auto_route_decision_recommendation("
    require(code.count(saving)==code.count(function)==1, "fixture drift")
    code = code.replace(saving,"fn auto_cost_saving(&self) -> bool { SAVING.get() }")
    return code[:code.index(function)] + (HERE/"dispatch.rs").read_text(encoding="utf8")


def run(records):
    rustc = toolchain()
    require(rustc, "missing Rust toolchain")
    deps = Path(os.getenv("CW_TEST_DEPS", str(binary().parent/"deps"))).resolve()
    args = [rustc, "--edition=2024", "-A", "warnings", "-L", f"dependency={deps}"]
    for name in ("serde", "serde_json"):
        libs = list(deps.glob(f"lib{name}-*.rlib"))
        require(len(libs)==1, "ambiguous release library "+name)
        args.extend(["--extern", f"{name}={libs[0]}"])
    data = b"".join(json.dumps(x,allow_nan=False).encode()+b"\n" for x in records)
    with TemporaryDirectory(prefix="cw-dispatch-") as temp:
        path = Path(temp)
        exe = path/("dispatch.exe" if os.name=="nt" else "dispatch")
        (path/"dispatch.rs").write_text(build_fixture(),encoding="utf8")
        env = {k:os.environ[k] for k in ("PATH","SYSTEMROOT","RUSTUP_HOME","CARGO_HOME") if k in os.environ}
        env.update(HOME=temp,TMP=temp,TEMP=temp,TMPDIR=temp,CARGO_NET_OFFLINE="true")
        env["PATH"] = str(Path(rustc).parent)+os.pathsep+env["PATH"]
        options = dict(cwd=path, timeout=120, check=True, env=env)
        subprocess.run([*args,"dispatch.rs","-o",str(exe)],**options)
        raw = subprocess.run([str(exe)],input=data,stdout=subprocess.PIPE,**options).stdout
    checks, *results = [json.loads(s) for s in raw.splitlines()]
    require(checks=={"unpaired":6} and len(results)==len(records), "controls and target count")
    return results


def join(results, expected):
    """Bind each native output to both original single-model projections."""
    require(len(results)==len(expected) and len({r["id"] for r in results})==len(results), "coverage")
    joined = []
    for r, reference in zip(results, expected, strict=True):
        key = r["id"]
        a, b = r["dual"], r["saving"]
        require(reference["id"]==key and a["reason"]==b["reason"] in ("accepted","fallback") and
                (a["reason"]=="accepted")==bool(reference["accepted"]) and a["gate"] is False and
                b["gate"] is bool(reference["gate"]), key+" cause")
        require(a["thinking"]==b["thinking"] and a["thinking"] in ("off","high","max") and
                all(x["tier"] in JOINT and JOINT[x["tier"]][x["thinking"]]==reference[mode]
                    for x,mode in ((a,"dual"),(b,"saving"))), key+" mapped effort")
        if a["reason"]=="fallback":
            require((a["tier"],b["tier"],a["thinking"])==("strong","fast","high") and
                    reference["difference"]=="fallback", key+" declared fallback")
        else:
            require(a["tier"]==reference["tier"] and b["tier"]==("fast" if b["gate"] else a["tier"]),
                    key+" accepted recommendation")
        require(a["qualified"]==b["qualified"] and a["used"]==b["used"] and
                a["used"]==(a["qualified"] and a["reason"]=="accepted"), key+" thinking path")
        joined.append(dict(reference, native_reason=a["reason"], native_dual=a["tier"],
                           native_saving=b["tier"], native_thinking=a["thinking"],
                           qualified=int(a["qualified"]), used=int(a["used"])))
    return joined


def summarize(rows):
    return dict(n=len(rows), accepted=sum(r["accepted"] for r in rows),
                fallback=sum(r["native_reason"]=="fallback" for r in rows),
                qualified=sum(r["qualified"] for r in rows), used=sum(r["used"] for r in rows),
                gate=sum(r["gate"] for r in rows))


def check(events, references):
    inputs = [dict(id=e["key"], answers=e["choice"]["judge"]["answers"]) for e in events
              if e["arm"] in ("dual","saving") and e["choice"].get("judge")]
    result = join(run(inputs),references)
    original = {e["key"]:e["choice"] for e in events if e["arm"] in ("dual","saving")}
    for r in result:
        c = original[r["id"]]
        require(c["effective_tier"]==r["native_"+r["arm"]] and c["effective_thinking"]==r["native_thinking"]
                and c["thinking_accepted"]==bool(r["used"]), r["id"]+" formal receipt")
    return result


if __name__=="__main__":
    from .contract_wire import records, CACHE
    from ..crosscheck import replay
    rows, skipped = records(CACHE)
    events = [dict(arm=c["policy"], key=c["calibration_id"], index=i, choice=c, judge=True) for i,_,c in rows]
    result = check(events,replay(events))
    print(summarize(result))
    print("6 unpaired controls,",len(result)*2,"native selections,",
          sum(x["native_reason"]=="fallback" for x in result),"fallback pairs,",
          sum(x["gate"] for x in result),"gates,",sum(skipped.values()),"unclassified retries")
