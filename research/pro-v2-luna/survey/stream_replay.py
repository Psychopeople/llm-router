"""Paired, offline latency check. Reuse native executables, never pay or feed back."""
from contextlib import redirect_stdout,nullcontext
from hashlib import sha256
import gzip
import io
import json
import os
from pathlib import Path
import sys
import time


def require(ok,why):
    if not ok:raise ValueError("stream replay: "+why)


def module(source,name):
    import types
    m=types.ModuleType(name)
    m.__file__=name+".py"
    exec(compile(source,m.__file__,"exec"),m.__dict__)
    return m


def offline(event,args):
    if event in ("socket.connect","socket.getaddrinfo"):
        raise RuntimeError("outbound connection during offline replay")


def remote_run(payload,mode):
    # A fresh Python interpreter on every pass also isolates in-process caches.
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"]="True"
    sys.addaudithook(offline)
    for k in ("OPENAI_API_KEY","OPENAI_API_BASE","OPENAI_BASE_URL","LITELLM_PROXY_API_KEY"):
        os.environ.pop(k,None)
    transport=module(payload["transport"],"native_stream")
    pins=payload["pins"]
    require(Path.cwd().name=="survey05n" and
            int(Path("node-id").read_text())==payload["node"],"run or host")
    if mode=="workflow":
        import gh_native as gh
        clock=module(payload["clock"],"clock_history")
        history=Path("adaptive.json")
        before=history.read_bytes()
        events=json.loads(before)
        require(len(events)==50,"decision sequence not complete")
        with transport.installed(gh,pins,history=True) as wrapper:
            times=clock.measure(events,gh.adaptive)
            require(len(wrapper.pipes)==1 and wrapper.frames==150,"workflow stream coverage")
        require(history.read_bytes()==before,"history changed")
        return times

    import routing as rt
    replay=module(payload["replay"],"frozen_replay")
    require(mode in ("fresh","persistent"),"mode")
    fresh=mode=="fresh"
    scope=nullcontext() if fresh else transport.installed(rt,pins)
    records={}
    decide=rt.Survey.decide
    def timed(router,messages,previous,key):
        # Real run05 uses a new Python worker for every method and problem.
        # Do not let mom prime task/table or dual prime saving across episodes.
        if not previous:transport.begin_episode(rt)
        n=0 if fresh else wrapper.frames
        begin=time.perf_counter_ns()
        outcome=decide(router,messages,previous,key)
        elapsed=time.perf_counter_ns()-begin
        require(key not in records and elapsed>0,"request key or duration")
        records[key]=[elapsed,0 if fresh else wrapper.frames-n]
        return outcome
    rt.Survey.decide=timed
    raw=io.BytesIO()
    with scope as wrapper, redirect_stdout(io.TextIOWrapper(raw,encoding="utf8")) as output:
        replay.run_remote()
        output.flush()
        proof=json.loads(gzip.decompress(raw.getvalue()))
        n=0 if fresh else len(wrapper.pipes)
        return dict(rows=records,proof=proof,processes=n,cache_scope="episode")


def launch(n,mode):
    from . import replay,gh_clock,native_stream,audit
    from .submissions import remote_source
    from .fleet import remote,RUN,PY
    require(n in (0,1,2,4),"execution nodes only")
    payload=dict(pins=audit.PINS["files"],node=n,
                 replay=remote_source(replay.__file__),
                 clock=Path(gh_clock.__file__).read_text(encoding="utf8"),
                 transport=Path(native_stream.__file__).read_text(encoding="utf8"))
    # All supplementary scripts are passed in memory. No files on the frozen
    # host are created or overwritten. The only accepted output is gzip JSON.
    import base64
    source=base64.b64encode(Path(__file__).read_bytes()).decode()
    program='import base64;exec(compile(base64.b64decode("'+source+'"),"stream_replay.py","exec"))'
    cmd=f"cd {RUN};nice -n 10 timeout --kill-after=20s 900s {PY[n]} -B -c '{program}' {mode}"
    raw=remote(n,cmd,gzip.compress(json.dumps(payload).encode()))
    return json.loads(gzip.decompress(raw))


def collect(arg):
    from . import audit,gh_clock
    cache=audit.CACHE
    if arg=="workflow":
        data=launch(0,"workflow")
        gh_clock.validate(data,audit.load()[0]["adaptive"],True)
        print("workflow 50 x 3 with one upstream process",flush=True)
    else:
        n=int(arg)
        expected=json.loads((cache/f"replay-{n}.json").read_bytes())
        order=("fresh","persistent") if n in (0,2) else ("persistent","fresh")
        data=dict(cache_scope="episode")
        for mode in order:
            rec=launch(n,mode)
            require(rec["cache_scope"]=="episode" and rec["proof"]==expected,"archived evidence differs on node "+str(n))
            require(rec["processes"]==(0 if mode=="fresh" else 5),"unexpected process count")
            require(sum(v["calls"] for v in expected.values())==len(rec["rows"]),"missing requests")
            print(n,mode,len(rec["rows"]),"requests",rec["processes"],"persistent processes",flush=True)
            data[mode]=rec["rows"]
        require(data["fresh"].keys()==data["persistent"].keys(),"mismatched request coverage")
        data["evidence"]=sha256(json.dumps(expected,sort_keys=True).encode()).hexdigest()
    path=cache/f"stream-{arg}.json"
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,sort_keys=True,separators=(",",":")),encoding="utf8")
    tmp.replace(path)


def worker_times(cache,n,steps):
    proof=json.loads((cache/f"replay-{n}.json").read_bytes())
    data=json.loads((cache/f"stream-{n}.json").read_bytes())
    require(data.get("cache_scope")=="episode","invalid cache scope")
    require(data["evidence"]==sha256(json.dumps(proof,sort_keys=True).encode()).hexdigest(),"archive mismatch")
    relevant=[r for r in steps if r["session"] in proof]
    require({r["request_id"] for r in relevant}==data["fresh"].keys()==data["persistent"].keys(),"worker coverage")
    for r in relevant:
        key=r["request_id"]
        fresh,zero=data["fresh"][key]
        reuse,frames=data["persistent"][key]
        active=r["reason"] not in ("format_retry","task_hold")
        a=r["arm"]
        require((a,r["index"])==(proof[r["session"]]["arm"],proof[r["session"]]["index"]) and
                zero==0 and all(type(t) is int and t>0 for t in (fresh,reuse))
                and type(frames) is int and frames>=0,key+" worker evidence")
        if not active or a in ("alias","complexity","adaptive"):
            require(not frames,key+" unexpected process")
        elif a=="task":require(frames<=1 and (r["kind"]!="opening" or frames==1),key+" Go balance frames")
        elif a=="catalog":require(frames==(1 if r["reason"]=="invalid_catalog" else 2),key+" catalog frames")
        elif a in ("dual","saving"):
            require(frames==(3 if r["kind"]=="opening" else 2),key+" question memoization")
        else:
            require(frames in {"mom":(1,), "classifier":(2,), "stage":(1,), "table":(2,)}[a],key+" "+a+" frames "+str(frames))
        r.update(replay_fresh_ns=fresh,replay_reused_ns=reuse,replay_frames=frames)


def summarize(arm,scope,times,quantile):
    # One pair of measurements from the same host for each decision.
    require(times,"absent timings "+arm)
    f,p,frames=zip(*times,strict=True)
    return dict(arm=arm,scope=scope,n=len(f),frames=sum(frames),invoked=sum(x>0 for x in frames),
                fresh_p50_ms=quantile(f,.5),fresh_p95_ms=quantile(f,.95),
                reused_p50_ms=quantile(p,.5),reused_p95_ms=quantile(p,.95),
                faster=sum(x>y for x,y in zip(f,p,strict=True)))


def task_lookups(steps,quantile,final=False):
    """Separate elapsed decisions for distinct projection inputs and local cache hits.

    The signal vector is fixed throughout each session. The deployed cache key
    depends only on Active and the 200k threshold within that session.
    """
    prev={}
    seen={}
    times={"first":[],"repeat":[]}
    for r in steps:
        r["task_lookup"]=None
        if r["arm"]!="task":continue
        session=r["session"]
        previous=prev.get(session)
        prev[session]=r["prompt"]
        if r["kind"]=="retry":continue
        require((previous is None)==(r["kind"]=="opening"),"task predecessor")
        key=(session,r["kind"]!="opening",(previous or 0)>=200000)
        first=key not in seen
        lane=(r["opening_sha256"],r["vela_lane"],r["effort"])
        require(seen.setdefault(key,lane)==lane and r["reason"]=="lane_"+r["vela_lane"],"task projection drift")
        if final:require(r["replay_frames"]==int(first),"wrong task invocation count")
        label="first" if first else "repeat"
        r["task_lookup"]=label
        times[label].append(r["latency_us"]/1000)
    return {k:dict(n=len(values),p50_ms=quantile(values,.5),p95_ms=quantile(values,.95))
            for k,values in times.items()}


def compare(cache,steps,workflow,events,quantile):
    from . import gh_clock,plan
    for n in plan.WORKERS:worker_times(cache,n,steps)
    require(all("replay_frames" in r for r in steps),"missing timing")
    measurements=json.loads((cache/"stream-workflow.json").read_bytes())
    warm=gh_clock.validate(measurements,events,True)
    workflow_times=[]
    for r,item,ms in zip(workflow,measurements,warm,strict=True):
        ns=item["elapsed_ns"]
        r.update(reused_ns_1=ns[0],reused_ns_2=ns[1],reused_ns_3=ns[2],reused_median_ms=ms)
        workflow_times.append((r["offline_median_ms"],ms,1))
    result=[]
    for arm in plan.ARMS:
        if arm=="adaptive":
            result.append(summarize(arm,"selector",workflow_times,quantile))
            continue
        times=[(r["replay_fresh_ns"]/1e6,r["replay_reused_ns"]/1e6,r["replay_frames"])
               for r in steps if r["arm"]==arm and r["reason"] not in ("format_retry","task_hold")]
        scope="unchanged" if arm in ("complexity","alias") else "worker"
        result.append(summarize(arm,scope,times,quantile))
    return result


if __name__=="__main__":
    if __package__:
        for arg in sys.argv[1:]:collect(arg)
    else:
        data=remote_run(json.loads(gzip.decompress(sys.stdin.buffer.read())),sys.argv[1])
        sys.stdout.buffer.write(gzip.compress(json.dumps(data).encode()))
