"""Forward the original libsy DecisionRequest, or measure it with no model call."""
from hashlib import sha256
import gzip
import json
from pathlib import Path
from .submissions import submitted
import sys


def digest(obj):
    return sha256(json.dumps(obj,separators=(",",":")).encode()).hexdigest()


def direct(messages, choose, adapter=None):
    """The injected backend must accept structured Open-Jev states.

    Keep the native list and the native route question unchanged. Never
    silently fall back to a different input to satisfy a transport bound.
    """
    if adapter is None:
        if __package__:
            from . import native_adapters as adapter
        else:
            import native_adapters as adapter
    def answer(req):
        state=req["input"]
        if not isinstance(state,list) or not state or set(req["questions"])!={"route"}:
            raise ValueError("expected original DecisionRequest with a route question")
        return choose(state,req["questions"])
    return adapter.libsy(messages,"classifier",answer)


def size_of(state,questions,key):
    data=dict(id=key,arm="classifier",text=state,questions=questions)
    length=len(json.dumps(state))
    size=len(json.dumps(data,separators=(",",":")).encode())
    # The limits are imposed by this study's local HTTP endpoint, not by libsy.
    return dict(chars=length,body=size,fits=(0<length<=12000 and 0<size<20000))


def positions(row,messages,indices,choices):
    """Bind all attempts before omitting format retries from the classifier workload."""
    if len(row["ids"])!=len(choices) or len(choices)!=len(indices):
        raise ValueError("classifier request count")
    for key,pos,c in zip(row["ids"],indices,choices,strict=True):
        if (messages[pos]["extra"]["calibration_id"]!=key or c["calibration_id"]!=key
                or c["session"]!=row["session"]):
            raise ValueError("classifier request identity")
    return zip(indices,choices,strict=True)


def measure(inspect=None,*,witness=None):
    import routing as r
    rows=[]
    def read(p):
        return [json.loads(s) for s in p.read_bytes().splitlines()]
    for path in sorted(Path("runs/classifier").glob("*/generated.json")):
        row=submitted(path)
        raw=(path.parent/"traj.json").read_bytes()
        trace=sha256(raw).hexdigest()
        messages=json.loads(raw)["messages"]
        choices=read(path.parent/"choices.jsonl")
        idx=[i for i,m in enumerate(messages) if m.get("extra",{}).get("calibration_id")]
        for pos,c in positions(row,messages,idx,choices):
            if c["reason"]=="format_retry":
                if c.get("judge"):raise ValueError("retry")
                continue
            key=c["calibration_id"]
            visible=messages[:pos]
            info=r.batch(visible)
            clipped=r.summary(visible,info)
            prev=c["judge"]
            if digest(clipped)!=prev["state_hash"] or digest(clipped)!=c["state_sha256"]:
                raise ValueError("recorded summary differs")
            def diagnostic(state,questions):
                if digest(questions)!=prev["question_hash"]:raise ValueError("changed question")
                small=size_of(clipped,questions,key)
                native=size_of(state,questions,key)
                if not small["fits"]:raise ValueError("summary outside live deployment bounds")
                rows.append(dict(index=row["index"],step=c["step"],attempt=c["attempt"],request_id=key,
                            kind=info["kind"],native_hash=digest(state),summary_hash=digest(clipped),
                            question_hash=digest(questions),native_messages=len(state),
                            native_json_bytes=native["chars"],summary_json_bytes=small["chars"],
                            native_body_bytes=native["body"],summary_body_bytes=small["body"],
                            native_fits=int(native["fits"]),latest_tools=len(info["calls"]),
                            omitted_tool_details=max(0,len(info["calls"])-2)))
                if witness is not None:
                    witness(rows[-1],row["session"],trace,visible,state,questions,prev)
                if inspect is not None:
                    # The optional visitor may return an independently measured
                    # structured answer to run through the same native selector.
                    measured=inspect(rows[-1],state,questions,clipped)
                    if measured is not None:
                        return measured
                # This answer belongs to the summary. It only closes the
                # original Rust channel and is never labeled a native score.
                return prev
            before=len(rows)
            selected=direct(visible,diagnostic)
            if inspect is not None:
                rows[-1]["selected"]=selected["effort"]
            if len(rows)!=before+1:raise ValueError("unexpected classifier frequency")
    return rows


def collect(nodes):
    import concurrent.futures as cf
    from .fleet import CACHE,remote,PY,RUN
    from .submissions import remote_source
    program=remote_source(__file__).encode()
    def one(i):
        payload=remote(i,f"cd {RUN};nice -n 16 timeout --kill-after=20s 900s {PY[i]} -B -",program)
        rows=json.loads(gzip.decompress(payload))
        path=CACHE/f"direct-{i}.json"
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows,sort_keys=True))
        tmp.replace(path)
        print(i,len(rows),"classifier inputs,",sum(not r["native_fits"] for r in rows),"outside the study HTTP bounds",flush=True)
    with cf.ThreadPoolExecutor(4) as pool:
        list(pool.map(one,nodes))


def stats(rows,events):
    expected={e["key"]:e for e in events if e["arm"]=="classifier" and "judge" in e["choice"]}
    result={"calls":0,"over":0,"openings":0,"openings_over":0,"omitted_calls":0,"omitted_batches":0}
    for row in rows:
        e=expected.pop(row["request_id"],None)
        if not e or (row["index"],row["summary_hash"],row["question_hash"])!=(
                e["index"],e["choice"]["state_sha256"],e["choice"]["judge"]["question_hash"]):
            raise ValueError("unmatched classifier record")
        if row["kind"]=="opening":
            result["openings"]+=1
            result["openings_over"]+=1-row["native_fits"]
        result["calls"]+=1
        result["over"]+=1-row["native_fits"]
        result["omitted_calls"]+=row["omitted_tool_details"]
        result["omitted_batches"]+=int(bool(row["omitted_tool_details"]))
    if expected:raise ValueError("incomplete classifier coverage")
    return result


if __name__=="__main__":
    if __package__:
        from .plan import WORKERS
        collect(list(map(int,sys.argv[1:])) or WORKERS)
    else:
        sys.stdout.buffer.write(gzip.compress(json.dumps(measure()).encode()))
