"""Paired, read-only cost and feedback probes on the 004 and 005 Go adapter.

The archived input is reconstructed locally on each worker. No alternate
decision is committed, charged, graded or used as the next step's history.
"""
from pathlib import Path
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import gzip
from hashlib import sha256
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

HERE=Path(__file__).resolve().parent if "__file__" in globals() else None
ARMS=("ladder","session","alias")
LEVELS=("low","medium","high")
MODES=("value_margin","prior","no_pace","tariff","joint")
WRAPPER="619a03cceadcec03168060cce2b4e03c0eac883c7ee39f8f5b96e661b423b734"


def check(ok,why):
    if not ok:raise ValueError("vLLM session probe: "+why)


def stamp(v):
    return sha256(json.dumps(v,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def binary():
    """Only add observers to a temporary copy of router.go. No upstream patches."""
    from dynamic import build
    from .plan import PRIOR_SHA
    go=build.BASE/"local/vsr/go/bin"/("go.exe" if os.name=="nt" else "go")
    with TemporaryDirectory() as tmp,patch.object(build,"CACHE",Path(tmp)):
        source=build.source()  # verifies the combined digest of the original Go sources
        path=source/"router.go"
        raw=path.read_text(encoding="utf8")
        check(sha256(raw.encode()).hexdigest()==WRAPPER,"adapter version")
        check(sha256((Path(tmp)/"prior.json").read_bytes()).hexdigest()==PRIOR_SHA,"historical prior")
        for before,after in (("type Decision struct {",'\n\tObserver Observation `json:"observer"`'),

                            ('Move: "LadderMoveKeep", Tests: []string{}}','\n\td.Observer = observeTools(in)'),
                            ("trace := e.memory.Decide(s, params, e.priors)",
                             "\n\t\td.Observer.Proposals = probe(&e.memory, s, params, e.priors, trace)")):
            check(raw.count(before)==1,"single instrumentation site")
            raw=raw.replace(before,before+after)
        path.write_text(raw,encoding="utf8",newline="\n")
        (source/"observe.go").write_text((HERE/"session_native/observe.go").read_text(encoding="utf8"),
                                         encoding="utf8",newline="\n")
        target=Path(tmp)/"observer"
        env=dict(os.environ,GOWORK="off",GOPROXY="off",GOSUMDB="off",GOTOOLCHAIN="local",
                 GOVCS="*:off",GOOS="linux",GOARCH="amd64",CGO_ENABLED="0",GOMAXPROCS="4",
                 GOCACHE=str(Path(tmp)/"cache"))
        subprocess.run([str(go),"build","-trimpath","-buildvcs=false","-ldflags=-s -w",
                        "-o",str(target),"."],env=env,cwd=source,check=True,timeout=300)
        return target.read_bytes()


def apply(proposals,valid,held):
    check(set(proposals)=={"reference",*MODES} and all(x in LEVELS for x in proposals.values()),"proposal set")
    check(held in LEVELS and type(valid) is int and valid>=0 and
          all(abs(LEVELS.index(x)-LEVELS.index(held))<=1 for x in proposals.values()),"not adjacent")
    return {k:(v if valid else held) for k,v in proposals.items()}


def attribution(m,pos,ev,observed,tests):
    """Record why a parsed summary was (not) eligible. Never elevate a raw match."""
    import evidence
    calls=ev["calls"]
    if not calls:
        check(not observed and not tests,"spurious observations")
        return []
    start=pos-len(calls)
    cmd=evidence._commands(m[start-1])
    ids=Counter(v["tool_call_id"] for v in m[start:pos])
    out=[]
    for position,(tool,summary,accepted,event) in enumerate(zip(m[start:pos],observed,tests,calls,strict=True)):
        if not (summary or event["test_runner"]):continue
        key=tool["tool_call_id"]
        command=cmd.get(key,"") if ids[key]==1 else ""
        check((sha256(command.encode("utf8","surrogatepass")).hexdigest() if command else "")==
              event["command_hash"],"command identity")
        code=event["returncode"]
        if event["issue"] not in ("normal","error"):
            why="not_attributable"
        elif not event["test_runner"]:
            args=evidence._argv(command)
            why="other_program" if args else "unparsed_command"
        elif not summary:
            why="no_summary"
        elif (summary=="pass")!=(code==0):
            why="exit_mismatch"
        else:
            why="accepted"
        check((accepted==summary and bool(summary))==(why=="accepted"),"signal admission")
        out.append(dict(tool_index=position,command=event["command_hash"],output=event["output_hash"],issue=event["issue"],
                        code=code,parsed=summary,why=why,accepted=accepted))
    return out


def worker(payload):
    def reject(event,args):
        if event in ("socket.connect","socket.getaddrinfo"):raise RuntimeError("no network in observer")
    sys.addaudithook(reject)
    base=Path.cwd()
    code=base64.b64decode(payload["observer"])
    check(sha256(code).hexdigest()==payload["sha"],"observer bytes")
    for name in ("decision.py","evidence.py","prior.json","router"):
        check(sha256((base/"dynamic04"/name).read_bytes()).hexdigest()==payload["files"][name],name)
    sys.path.insert(0,str(base/"dynamic04"))
    from decision import Decisions
    def read(folder,filename):
        return [json.loads(line) for line in (folder/filename).read_bytes().splitlines()]
    rows=[]
    case_ids=[c["id"] for c in json.loads((base/"cases.json").read_bytes())]
    with TemporaryDirectory() as tmp:
        path=Path(tmp)
        (path/"observer").write_bytes(code)
        (path/"observer").chmod(0o700)
        (path/"prior.json").write_bytes((base/"dynamic04/prior.json").read_bytes())
        for h in payload["sessions"]:
            a,i=h["arm"],h["index"]
            check(a in ARMS and i in range(50),"session identity")
            folder=base/("survey05n" if a=="alias" else "dynamic04")/"runs"/a/case_ids[i]
            raw=(folder/"traj.json").read_bytes()
            check(sha256(raw).hexdigest()==h["trace_sha256"],"trajectory "+a+" "+str(i))
            m=json.loads(raw)["messages"]
            positions=[n for n,v in enumerate(m) if v.get("extra",{}).get("calibration_id")]
            attempts=read(folder,"attempts.jsonl")
            choices=read(folder,"choices.jsonl")
            check(len(attempts)==len(positions)==len(choices)>0 and
                  h["first_id"]==attempts[0]["calibration_id"],"history coverage")
            go=Decisions("session" if a=="alias" else a,path,"observer")
            previous={}
            try:
                for j,c,attempt in zip(positions,choices,attempts,strict=True):
                    key=c["calibration_id"]
                    check(key==attempt["calibration_id"]==m[j]["extra"]["calibration_id"] and
                          h["session"]==c["session"]==attempt["session"],"history order")
                    result=go.decide(m[:j],previous)
                    source=c["source_hash" if a=="alias" else "input_sha256"]
                    trace=c.get("session_trace" if a=="alias" else "utility")
                    check(result["input_sha256"]==source and result["effort"]==c["effort"] and
                          result["reason"]==c["reason"] and result.get("utility")==trace,"baseline "+key)
                    if a!="alias":
                        check(all(c[k]==result[k] for k in ("move","failures","streak","tests","evidence")),
                              "input or action "+key)
                    o=result["observer"]
                    held=previous.get("effort")
                    if trace:
                        check(held==trace["held"]["effort"],"held effort")
                        acts=apply(o["proposals"],o["valid_calls"],held)
                        check(acts.pop("reference")==result["effort"],"observed post-filter effort")
                    else:
                        check("proposals" not in o,"unexpected utility")
                        acts=dict.fromkeys(MODES)
                    rows.append(dict(arm=a,index=i,step=c["step"],attempt=c["attempt"],request_id=key,
                        session=h["session"],trace_sha256=h["trace_sha256"],source_hash=source,
                        utility_sha256=stamp(trace) if trace else None,
                        kind=c["evidence"]["kind"],tools=len(result["tests"]),valid_calls=o["valid_calls"],
                        runners=sum(int(t["test_runner"]) for t in c["evidence"]["calls"]),
                        parsed_pass=o["parsed_pass"],parsed_fail=o["parsed_fail"],
                        accepted_pass=result["tests"].count("pass"),accepted_fail=result["tests"].count("fail"),
                        candidates=len(trace["actions"]) if trace else 0,held=held,actual=result["effort"],
                        signals=attribution(m,j,result["evidence"],o["parsed"],result["tests"]),**acts))
                    previous=attempt
            finally:go.close()
    return rows


def fetch(node,sessions,program):
    from . import audit
    from .fleet import remote
    code=base64.b64encode(gzip.compress(Path(__file__).read_bytes())).decode()
    cmd=(f"env -i PATH=/usr/bin:/bin GOMAXPROCS=1 nice -n 19 timeout -k 10s 300s python3 -IB -c "
         f"'import base64,gzip;exec(compile(gzip.decompress(base64.b64decode(\"{code}\")),\"<observer>\",\"exec\"))'")
    data=dict(sessions=sessions,files=audit.PINS["files"],sha=sha256(program).hexdigest(),
              observer=base64.b64encode(program).decode())
    output=json.loads(gzip.decompress(remote(node,cmd,gzip.compress(json.dumps(data).encode()))))
    print(node,dict(Counter(r["arm"] for r in output)),flush=True)
    return output


def inputs():
    from . import audit
    headers=[r for r in json.loads((audit.CACHE/"opening-contract.json").read_bytes()) if r["arm"] in ARMS]
    check(len(headers)==150 and {(h["arm"],h["index"]) for h in headers}=={(a,i) for a in ARMS for i in range(50)},
          "missing archives")
    return headers


FROZEN="b328d169d90cb045ca291da8daf6e0b4fe64bd598f2f4b0baec3e355d0343058"


def compare_signal(item,calls,ctx):
    tags=item["signals"]
    positions=[x["tool_index"] for x in tags]
    check(positions==sorted(set(positions)) and all(i in range(len(calls)) for i in positions),ctx+" position")
    for evidence in tags:
        v=calls[evidence["tool_index"]]
        check((v["command_hash"],v["output_hash"],v["issue"],v["returncode"])==
              (evidence["command"],evidence["output"],evidence["issue"],evidence["code"]) and
              evidence["parsed"] in ("","pass","fail"),ctx+" tool identity")
        admitted=bool(evidence["parsed"]) and v["test_runner"] and (
            evidence["parsed"]=="pass")== (evidence["code"]==0)
        check(evidence["accepted"]==(evidence["parsed"] if admitted else "") and
              admitted==(evidence["why"]=="accepted"),ctx+" result admission")
    check(item["tools"]==len(calls) and item["runners"]==sum(v["test_runner"] for v in calls) and
          item["valid_calls"]==sum(v["issue"] in ("normal","error") for v in calls),ctx+" tool counts")
    for field in ("parsed","accepted"):
        for tag in ("pass","fail"):
            check(item[field+"_"+tag]==sum(x[field]==tag for x in tags),ctx+" test counts")


def compare_event(r,c,header,held):
    a=r["arm"]
    key=r["request_id"]
    ctx=a+" "+key
    check(r["kind"]==c["evidence"]["kind"] and
          r["source_hash"]==c["source_hash" if a=="alias" else "input_sha256"] and
          c["session"]==header["session"]==r["session"] and header["trace_sha256"]==r["trace_sha256"] and
          key==c["calibration_id"] and r["held"]==held and r["actual"]==c["effort"] and
          r["step"]==c["step"] and r["attempt"]==c["attempt"],ctx+" identity")
    compare_signal(r,c["evidence"]["calls"],ctx)
    t=c.get("session_trace" if a=="alias" else "utility")
    expected=a!="ladder" and r["kind"]=="tools"
    check(bool(t)==expected and r["utility_sha256"]==(stamp(t) if t else None),ctx+" utility trace")
    if not expected:
        check(not r["candidates"] and all(r[k] is None for k in MODES),ctx+" unexpected alternate")
        return
    steps=t["steps"]
    check(r["candidates"]==len(steps)==len(t["actions"]) and t["held"]["effort"]==held and
          all(not term[f] for term in t["actions"].values() for f in ("cache","friction","hysteresis")) and
          len({term["latency"] for term in t["actions"].values()})==1,ctx+" utility terms")
    choices={k:r[k] for k in MODES}
    allowed={v["effort"] for v in steps.values()}
    check(set(choices.values())<=allowed and (r["valid_calls"] or set(choices.values())=={held}),ctx+" eligibility")
    effective=apply(dict(reference=steps[t["chosen"]]["effort"],**choices),r["valid_calls"],held)
    check(effective.pop("reference")==r["actual"] and effective==choices,ctx+" baseline")


def validate(rows,headers,current,earlier):
    indexed={r["request_id"]:r for r in rows}
    check(len(indexed)==len(rows),"duplicate record")
    for h in headers:
        node=h["node"]
        arm=h["arm"]
        src=(current if arm=="alias" else earlier)[node]["exported"][arm]
        body,=[v for v in src.values() if v["row"]["session"]==h["session"]]
        held=None
        check(body["row"]["ids"]==[v["calibration_id"] for v in body["choices"]],"order")
        for c in body["choices"]:
            r=indexed.pop(c["calibration_id"],None)
            check(r and r["arm"]==arm and r["index"]==h["index"],"record identity")
            compare_event(r,c,h,held)
            held=c["effort"]
    check(not indexed and stamp(rows)==FROZEN,"extra or changed records")
    return rows


def tables(rows):
    data=[{k:v for k,v in r.items() if k!="signals"} for r in rows]
    signals=[dict(arm=r["arm"],index=r["index"],request_id=r["request_id"],**v)
             for r in rows for v in r["signals"]]
    return data,signals


def stats(rows):
    result={}
    for arm in ARMS:
        group=[r for r in rows if r["arm"]==arm]
        tools=[r for r in group if r["kind"]=="tools"]
        signals=[v for r in tools for v in r["signals"]]
        effects={}
        if arm!="ladder":
            for k in MODES:
                diff=[r for r in tools if r[k]!=r["actual"]]
                effects[k]=dict(changed=len(diff),tasks=len({r["index"] for r in diff}),
                                higher=sum(LEVELS.index(r[k])>LEVELS.index(r["actual"]) for r in diff))
        result[arm]=dict(n=len(group),batches=len(tools),eligible=sum(bool(r["valid_calls"]) for r in tools),
                         effects=effects,admission=dict(Counter(v["why"] for v in signals)),
                         conflicts=sum(v["code"] is not None and v["code"]>=0 and bool(v["parsed"]) and
                                       (v["parsed"]=="pass")!=(v["code"]==0) for v in signals),
                         **{k:sum(r[k] for r in tools) for k in ("tools","runners","parsed_pass","parsed_fail",
                                                               "accepted_pass","accepted_fail","candidates")})
    return result


def published(current,headers):
    from . import audit
    from dynamic import audit as old
    selected=[h for h in headers if h["arm"] in ARMS]
    return validate(json.loads((audit.CACHE/"session-probe.json").read_bytes()),selected,current,old.snapshot())


def run(probe=None):
    headers=inputs()
    code=binary()
    print("offline Go binary",sha256(code).hexdigest(),flush=True)
    def one(n):return fetch(n,[h for h in headers if h["node"]==n],code)
    if probe is not None:
        output=one(probe)
    else:
        with ThreadPoolExecutor(max_workers=5) as pool:
            output=sum(pool.map(one,range(5)),[])
    for a in ARMS:
        batch=[r for r in output if r["arm"]==a and r["kind"]=="tools"]
        print(a,len(batch),{m:sum(r[m]!=r["actual"] for r in batch if r[m]) for m in MODES},
              Counter((r["accepted_pass"],r["accepted_fail"]) for r in batch))
    return sorted(output,key=lambda x:(ARMS.index(x["arm"]),x["index"],x["step"],x["attempt"]))


def main():
    from . import audit
    from dynamic import audit as old
    if len(sys.argv)>1:
        node=int(sys.argv[1])
        check(node in range(5),"unknown worker")
        run(node)
        return
    current=audit.load()
    earlier=old.snapshot()
    audit.audit(current,True)
    old.audit(earlier,True)
    observed=validate(run(),inputs(),current,earlier)
    print(stats(observed),flush=True)
    dest=audit.CACHE/"session-probe.json"
    tmp=dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(observed,separators=(",",":"),allow_nan=False))
    tmp.replace(dest)


if __name__=="__main__":
    if __package__:main()
    else:
        data=worker(json.loads(gzip.decompress(sys.stdin.buffer.read())))
        sys.stdout.buffer.write(gzip.compress(json.dumps(data).encode()))
