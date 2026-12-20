"""Read-only libsy message-window witnesses bound to the archived trajectories.

Query the frozen classifier twice. The second call has only the opening and
the predicted tool-aligned suffix. Never return messages over the audit link.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import base64
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import sys


# The unmodified Rust program was run on the entire archived prefix and again
# on only the observed window. No timings or user text are in this fingerprint.
FROZEN="c33a71c19a99136bbf39a7ddc43ddda7b70b623692d475c8573db8abc1b46a50"


def require(condition,reason):
    if not condition:raise ValueError("DirectClassifier window: "+reason)


def describe(visible,state):
    """Verify the observed boundary on mini's one-call-batch / tool-result format."""
    require([m["role"] for m in visible[:2]]==["system","user"] and
            state[0]["role"]=="user" and len(state[0]["content"])==1 and
            state[0]["content"][0]["text"]==visible[1]["content"],"different task")
    tail=visible[2:]
    first=max(len(tail)-10,0)
    start=first
    # In these trajectories a tool batch is contiguous and follows its assistant.
    while start and start<len(tail) and tail[start]["role"]=="tool":
        start-=1
    retained=tail[start:]
    require(len(retained)+1==len(state),"different native boundary")
    active=set()
    kept=0
    for old,native in zip(retained,state[1:],strict=True):
        blocks=native["content"]
        if old["role"]=="tool":
            key=old["tool_call_id"]
            require(key in active and native["role"]=="user" and
                    [b.get("tool_call_id") for b in blocks]==[key],"unpaired tool")
            active.remove(key)
            kept+=1
        else:
            require(not active and old["role"]==native["role"],"unfinished tool batch or wrong role")
            ids=[c["id"] for c in old.get("tool_calls") or []]
            require(ids==[b["id"] for b in blocks if "id" in b] and len(ids)==len(set(ids)),
                    "different assistant tools")
            active=set(ids)
    require(not active,"missing last tool result")
    return dict(available=len(tail)+1,retained=len(state),dropped=start,extended=first-start,
                available_tools=sum(m["role"]=="tool" for m in tail),retained_tools=kept)


def worker(payload):
    def offline(event,args):
        if event in ("socket.connect","socket.getaddrinfo"):
            raise RuntimeError("network disabled")
    sys.addaudithook(offline)
    require(Path.cwd().name=="survey05n" and int(Path("node-id").read_text())==payload["node"],
            "wrong host")
    for name in ("stage05","native_adapters.py","routing.py","evidence.py","cases.json"):
        source=Path("..",name) if name=="cases.json" else Path(name)
        require(sha256(source.read_bytes()).hexdigest()==payload["files"][name],"changed "+name)
    env=dict(__name__="direct_input",__package__=None)
    exec(compile(payload["reader"],"<direct_input>","exec"),env)
    import routing as r
    os.environ.update(HF_HUB_OFFLINE="1",LITELLM_LOCAL_MODEL_COST_MAP="True")
    results=[]
    def witness(row,session,trace,visible,state,questions,old):
        key=row["request_id"]
        require(payload["traces"].get(session)==trace,"changed trajectory "+key)
        try:
            counts=describe(visible,state)
        except Exception as exc:
            raise ValueError("window "+key+" at prefix "+str(len(visible))) from exc
        # The second invocation re-enters the actual Rust decoder on the shorter prefix.
        minimal=visible[:2]+visible[2+counts["dropped"]:]
        checked=[]
        def again(v,q):
            require(v==state and q==questions and env["digest"](v)==row["native_hash"],
                    "suffix not equivalent "+key)
            checked.append(True)
            return old
        env["direct"](minimal,again)
        require(checked==[True],"missing second call "+key)
        results.append(dict(**row,node=payload["node"],session=session,trace_sha256=trace,
                            opening_sha256=r.sha(visible[1]["content"]),**counts))
    rows=env["measure"](witness=witness)
    require(len(rows)==len(results) and rows,"empty or partial collection")
    return results


def validate(rows,events,queues,traces,inputs):
    """Check the native hash independently of the scores or any verdict."""
    expected={e["key"]:e for e in events if e["arm"]=="classifier" and e["choice"].get("judge")}
    before={r["request_id"]:r for r in inputs}
    require(len(expected)==len(rows)==len(inputs)==len(before) and before.keys()==expected.keys(),"coverage")
    out={}
    for r in rows:
        key=r["request_id"]
        require(key in expected and key not in out,"unknown or duplicate "+key)
        e=expected[key]
        c=e["choice"]
        shape=before[key]
        require(all(r[k]==v for k,v in shape.items()) and
                r["trace_sha256"]==traces[c["session"]] and r["session"]==c["session"] and
                r["opening_sha256"]==c["opening_sha256"] and e["index"] in queues[r["node"]] and
                r["summary_hash"]==c["judge"]["state_hash"] and r["question_hash"]==c["judge"]["question_hash"] and
                (r["step"],r["attempt"],r["index"],r["kind"])==(e["step"],e["attempt"],e["index"],c["evidence"]["kind"]),
                "input drift "+key)
        require(r["available"]>=r["retained"]==r["native_messages"]>=1 and
                r["retained"]==min(r["available"],11)+r["extended"] and
                0<=r["extended"]<=r["retained_tools"]<=r["available_tools"]<r["available"] and
                r["dropped"]==r["available"]-r["retained"] and r["latest_tools"]<=r["retained_tools"] and
                (r["kind"]=="opening")== (r["available"]==1),"window counts "+key)
        out[key]=r
    ordered=sorted(out.values(),key=lambda r:(r["index"],r["step"],r["attempt"]))
    pin=sha256(json.dumps(ordered,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
    require(pin==FROZEN,"frozen trajectory windows changed")
    return ordered


def stats(rows):
    return dict(n=len(rows),dropped=sum(r["dropped"]>0 for r in rows),
                affected=len({r["index"] for r in rows if r["dropped"]}),
                extended=sum(r["extended"]>0 for r in rows),overlap=sum(bool(r["dropped"] and r["extended"]) for r in rows),
                max_extra=max(r["extended"] for r in rows),max_window=max(r["retained"] for r in rows),
                max_available=max(r["available"] for r in rows))


def collect(node,traces):
    from . import audit,direct_input
    from .submissions import remote_source
    from .fleet import remote,RUN,PY
    payload=dict(node=node,files=audit.PINS["files"],reader=remote_source(direct_input.__file__),traces=traces)
    code=base64.b64encode(gzip.compress(Path(__file__).read_bytes())).decode()
    command=(f"cd {RUN}; env -i PATH=/usr/bin:/bin HOME=/nonexistent HF_HUB_OFFLINE=1 "
             f"LITELLM_LOCAL_MODEL_COST_MAP=True timeout -k 20s 900s nice -n 16 {PY[node]} -B -c "
             f"'import gzip,base64;exec(compile(gzip.decompress(base64.b64decode(\"{code}\")),\"<windows>\",\"exec\"))'")
    buf=remote(node,command,gzip.compress(json.dumps(payload).encode()))
    rows=json.loads(gzip.decompress(buf))
    print(node,"verified",len(rows),"windows",flush=True)
    return rows


def witnesses(ledger):
    """Collect from the same binaries, independently from the scorer input transfer."""
    from . import audit
    events,queues,traces=ledger
    source={e["choice"]["session"]:traces[e["choice"]["session"]] for e in events if e["arm"]=="classifier"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        data=sum(pool.map(lambda n:collect(n,source),audit.WORKERS),[])
    inputs=sum((json.loads((audit.CACHE/f"direct-{n}.json").read_bytes()) for n in audit.WORKERS),[])
    data=validate(data,events,queues,traces,inputs)
    print(stats(data),flush=True)
    return data


def save(rows):
    from . import audit
    dest=audit.CACHE/"direct-windows.json"
    tmp=dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows,separators=(",",":")))
    tmp.replace(dest)


if __name__=="__main__":
    if __package__:
        from .direct_contrast import closed_ledger
        save(witnesses(closed_ledger()))
    else:
        with redirect_stdout(sys.stderr):
            result=worker(json.loads(gzip.decompress(sys.stdin.buffer.read())))
        sys.stdout.buffer.write(gzip.compress(json.dumps(result).encode()))
