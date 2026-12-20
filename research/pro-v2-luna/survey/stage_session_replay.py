"""Read-only per-prefix comparison of two original libsy execution paths.

Run after the frozen Stage jobs. Only identifiers, hashes, byte counts,
nanosecond timings and selections return from the originating machine.
"""
import base64
import gzip
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
import time

from .submissions import submitted

# These identify the second host used ONLY for the post-run transport study.
# A clean rebuild can have a different path-dependent Rust binary digest.
PUBLISHED_HOST="f94d24475f65e7c0fe9f2a6553f6dc8c36c9f1a6e958e99a3f61732f166be7dc"
PUBLISHED_BINARY="b9b0f9759b34e49aba6d47a72290f8902920a332d5989a236530521289193e5e"


def check(condition,message):
    if not condition:
        raise ValueError("incremental Stage: "+message)


def remote_episode(host,folder,old):
    from native_stream import Pipe
    from native_adapters import visible
    from stage_session import encode
    sub = submitted(folder/"generated.json")
    raw = (folder/"traj.json").read_bytes()
    messages = json.loads(raw)["messages"]
    trace = sha256(raw).hexdigest()
    choices = [json.loads(m) for m in (folder/"choices.jsonl").read_bytes().splitlines()]
    positions = [i for i,m in enumerate(messages) if m.get("extra",{}).get("calibration_id")]
    check([c["calibration_id"] for c in choices]==sub["ids"] and
          [messages[k]["extra"]["calibration_id"] for k in positions]==sub["ids"],"request order")
    rows = []
    session = sub["session"]
    prompts = [messages[:j] for j in positions]
    # Both paths start a new resident process per episode, including the first call.
    # Alternate order by case and only compare exactly the same visible prefix.
    def baseline(prefix,retry,held):
        if retry:
            return dict(effort=held,reason="format_retry"),0
        body=encode(visible(prefix))
        return json.loads(pipe.ask(body,30)),len(body)

    pipe=Pipe([str(old),"stage"])
    try:
        with host.episode(session) as state:
            held=None
            for pos,(c,prefix) in enumerate(zip(choices,prompts,strict=True)):
                key=c["calibration_id"]
                check(c["session"]==session,"archived session "+key)
                retry=c["evidence"]["kind"]=="retry"
                before=state.drives
                outputs={}
                measurements={}
                order=("full","delta") if (sub["index"]+pos)%2==0 else ("delta","full")
                for mode in order:
                    t=time.perf_counter_ns()
                    if mode=="full":
                        result,size=baseline(prefix,retry,held)
                    else:
                        result=state.decide(prefix)
                        size=state.last_bytes
                    elapsed=time.perf_counter_ns()-t
                    outputs[mode]=result
                    measurements[mode+"_ns"]=elapsed
                    measurements[mode+"_bytes"]=size
                outcome=outputs["full"]
                check(outcome==outputs["delta"] and all(c[k]==v for k,v in outcome.items()),
                      "changed evidence "+key)
                check(state.drives==before+int(not retry),"drive count "+key)
                held=outcome["effort"]
                rows.append(dict(request_id=key,index=sub["index"],session=session,trace_sha256=trace,
                    step=c["step"],attempt=c["attempt"],effort=held,reason=outcome["reason"],
                    kind=c["evidence"]["kind"],prefix_messages=len(prefix),
                    tool_calls=len(c["evidence"]["calls"]),first=order[0],
                    full_drives=state.drives if not retry else 0,delta_drives=int(not retry),
                    decision_sha256=decision_digest(outcome),**measurements))
    finally:
        pipe.close(abort=sys.exc_info()[0] is not None)
    return rows


def decision_digest(result):
    return sha256(json.dumps(result,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def worker(bundle):
    def offline(event,args):
        if event in ("socket.connect","socket.getaddrinfo"):
            raise RuntimeError("outbound call in offline replay")
    sys.addaudithook(offline)
    node=bundle["node"]
    check(Path.cwd().name=="survey05n" and int(Path("node-id").read_text())==node,"wrong host")
    for name in ("native_adapters.py","stage05"):
        check(sha256(Path(name).read_bytes()).hexdigest()==bundle["pins"][name],"wrong "+name)
    old=Path("stage05").resolve(strict=True)
    with TemporaryDirectory() as tmp:
        root=Path(tmp)
        for name in ("stage_session","native_stream","check","check_session"):
            (root/(name+".py")).write_text(bundle["scripts"][name],encoding="utf8")
        binary=root/"stage_session"
        binary.write_bytes(base64.b64decode(bundle["binary"],validate=True))
        binary.chmod(0o700)
        sys.path.insert(0,tmp)
        import stage_session, native_adapters, check_session
        host=stage_session.StageHost(binary,bundle["target"],native_adapters.visible)
        control=check_session.check(old,binary)
        rows=[]
        for p in sorted(Path("runs/stage").glob("*/generated.json")):
            rows.extend(remote_episode(host,p.parent,old))
    return dict(node=node,checks=control,binary=bundle["target"],rows=rows)


def collect(node):
    from . import audit
    from .fleet import remote, RUN, PY
    from .submissions import remote_source
    folder = Path(__file__).parent
    binary=(audit.CACHE/"stage_session").read_bytes()
    target=sha256(binary).hexdigest()
    scripts={name:(folder/path).read_text(encoding="utf8") for name,path in
             (("stage_session","stage_session.py"),("native_stream","native_stream.py"),
              ("check","stage_native/check.py"),("check_session","stage_native/check_session.py"))}
    payload=dict(node=node,target=target,pins=audit.PINS["files"],scripts=scripts,
                 binary=base64.b64encode(binary).decode())
    program=base64.b64encode(gzip.compress(remote_source(__file__).encode())).decode()
    code='import gzip,base64;exec(compile(gzip.decompress(base64.b64decode("'+program+'")),"<stage-session>","exec"))'
    cmd=f"cd {RUN};nice -n 16 timeout --kill-after=20s 900s {PY[node]} -B -c '{code}'"
    data=json.loads(gzip.decompress(remote(node,cmd,gzip.compress(json.dumps(payload).encode()))))
    check(data["node"]==node and data["binary"]==target,"wrong replay response")
    return data


def validate(records,events,traces,queues,target):
    expected={e["key"]:e for e in events if e["arm"]=="stage"}
    used=set()
    nodes=set()
    rows=[]
    for proof in records:
        node=proof["node"]
        check(type(node) is int and node in queues and node not in nodes,"unknown or duplicate host")
        nodes.add(node)
        check(proof["binary"]==target and proof["checks"]==dict(episodes=4,decisions=21,rejected=11),
              "unverified build or fixture")
        for r in proof["rows"]:
            k=r["request_id"]
            check(k in expected and k not in used,"repeated or unknown request "+k)
            used.add(k)
            e=expected[k]
            c=e["choice"]
            retry=c["evidence"]["kind"]=="retry"
            result={q:c[q] for q in (("effort","reason") if retry else
                          ("effort","reason","upstream","diagnostics"))}
            check(r["index"] in queues[node] and all(r[x]==e[x] for x in ("step","attempt","index","effort"))
                  and r["session"]==c["session"] and r["trace_sha256"]==traces[c["session"]]
                  and r["reason"]==c["reason"] and r["kind"]==c["evidence"]["kind"]
                  and r["tool_calls"]==len(c["evidence"]["calls"]) and
                  r["decision_sha256"]==decision_digest(result),"decision drift "+k)
            rows.append(dict(node=node,**r))
    check(used==expected.keys(),"not all historical Stage decisions were verified")
    return counters(sorted(rows,key=lambda r:(r["index"],r["step"],r["attempt"])))


def counters(rows):
    previous={}
    for r in rows:
        n,turns,length=previous.get(r["session"],(0,0,0))
        active=int(r["kind"]!="retry")
        turns+=active
        check(r["first"]==("full" if (r["index"]+n)%2==0 else "delta") and
              r["kind"] in ("opening","tools","retry") and (n==0)==(r["kind"]=="opening") and
              type(r["tool_calls"]) is int and r["tool_calls"]>=0 and (r["kind"]=="tools")==bool(r["tool_calls"]) and
              r["prefix_messages"]==(2 if n==0 else length+1+r["tool_calls"]) and
              type(r["full_drives"]) is int and r["full_drives"]==active*turns and
              type(r["delta_drives"]) is int and r["delta_drives"]==active and
              all(type(r[k+"_bytes"]) is int and (r[k+"_bytes"]>0 if active else r[k+"_bytes"]==0)
                  and type(r[k+"_ns"]) is int and r[k+"_ns"]>0 for k in ("full","delta")),
              "invalid prefix or timings "+r["request_id"])
        previous[r["session"]]=(n+1,turns,r["prefix_messages"])
    return rows


def stats(rows):
    tools=[r for r in rows if r["kind"]=="tools"]
    return dict(cases=len({r["session"] for r in rows}),requests=len(rows),tools=len(tools),
                retries=sum(r["kind"]=="retry" for r in rows),
                multiple=sum(r["tool_calls"]>1 for r in rows),
                **{k:sum(r[k] for r in rows) for k in
                   ("full_drives","delta_drives","full_bytes","delta_bytes")},
                **{m+"_tool_ms":round(median(r[m+"_ns"] for r in tools)/1e6,5)
                   for m in ("full","delta")})


def published(cache,events,traces,queues):
    from .stage_native import session_build
    from .plan import WORKERS
    records=json.loads((cache/"stage-session.json").read_bytes())
    target=sha256((cache/"stage_session").read_bytes()).hexdigest()
    check(target==PUBLISHED_BINARY and sha256(session_build.source()).hexdigest()==PUBLISHED_HOST,
          "host changed since the frozen replay")
    check({proof["node"] for proof in records}==set(WORKERS),"missing host")
    return validate(records,events,traces,queues,target)


def run(nodes):
    from . import audit,direct_contrast
    from .plan import WORKERS
    check(len(nodes)==len(set(nodes)) and set(nodes)<=set(WORKERS),"node selection")
    events,queues,traces=direct_contrast.closed_ledger()
    selected=[e for e in events if any(e["index"] in queues[node] for node in nodes)]
    target=sha256((audit.CACHE/"stage_session").read_bytes()).hexdigest()
    proofs=[]
    for n in nodes:
        proof=collect(n)
        subset=[e for e in selected if e["index"] in queues[n]]
        rows=validate([proof],subset,traces,queues,target)
        print(n,proof["checks"],stats(rows),flush=True)
        proofs.append(proof)
    if set(nodes)==set(WORKERS):
        rows=validate(proofs,events,traces,queues,target)
        dst=audit.CACHE/"stage-session.json"
        tmp=dst.with_suffix(".tmp")
        tmp.write_text(json.dumps(proofs,sort_keys=True,allow_nan=False))
        tmp.replace(dst)
        print(target,stats(rows))


if __name__=="__main__":
    if __package__:
        from .plan import WORKERS
        run(list(map(int,sys.argv[1:])) or WORKERS)
    else:
        request=json.loads(gzip.decompress(sys.stdin.buffer.read()))
        sys.stdout.buffer.write(gzip.compress(json.dumps(worker(request)).encode()))
