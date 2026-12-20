"""Offline round trip through the frozen Open-Jev server on each worker.

Never invoke a live model. The only scorer permitted here returns a single
bound set of recorded logits for one exact request. Public output excludes
the request and all tool text. Never append these new responses to the ledger.
"""
import argparse
import asyncio
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading

from .submissions import submitted

PIN={
    "__init__.py":"039d6c25d5ebea9724711756aff885f44d2226abbeea4abb99dfbc7b0b35ce7e",
    "api.py":"f22aa50c00d64aa91c2d415c1973f59bdaad11d1de51308ae5454326b8cbf350",
    "metrics.py":"cb460c78b877a24708a0a8f8ca6b51f9602491f6ea24cd14e9a828c03d92f78b",
    "serving.py":"ff23f5132bc15b524a15b56f3dbdcc5117174b15fc4c36ba6495aa0f3080a45a",
    "server.py":"b3793e9b95c89af18d00bc222c4b35adf0c365ebb8201b721669bb564092f23d",
}
ARMS=("classifier","dual","saving","complexity")
CW=("dual","saving")
MODEL="Qwen/Qwen3.5-2B"
PUBLIC="08e89748b3b56a640d45b5d2899a55cc213d21af680658276ace437b661a5dc0"


def check(ok,reason):
    if not ok:raise ValueError("System One replay: "+reason)


def encode(x):
    return json.dumps(x,separators=(",",":"),allow_nan=False).encode()


def digest(x):
    return sha256(encode(x)).hexdigest()


class BoundScorer:
    """Restore only logits and the actual historical counters. One consumption."""
    def __init__(self):
        self.used=False
        self.current=None

    def arm(self,judge):
        check(self.current is None,"unfinished request")
        self.current=judge
        self.used=False

    def score_request(self,records,*,batch_size):
        check(self.current is not None and not self.used and batch_size==5,"missing or duplicate scoring")
        self.used=True
        old=self.current
        keys=[rec["id"] for rec in records]
        check(len(keys)==len(set(keys)) and set(keys)==set(old["answers"])==set(old["logits"]) and
              all(list(row["answer_keys"])==list(old["scores"][row["id"]]) for row in records),
              "different question or options")
        check(0<old["processed"]<=old["logical"],"recorded token counters")
        rows=[old["logits"][key] for key in keys]
        return rows,dict(logical_input_tokens=old["logical"],processed_input_tokens=old["processed"],
                         reused_input_tokens=old["logical"]-old["processed"])


class BoundPredictor:
    def __init__(self,predictor,scorer):
        self.core=predictor
        self.scorer=scorer
        self.received=None
        self.model_name=predictor.model_name
        self.method=predictor.method

    def predict(self,request):
        old=self.scorer.current
        check(old and self.received is None and request.get("model")=="open-jev"
              and digest(request["state"])==old["state_hash"]
              and digest(request["questions"])==old["question_hash"],"wrong input identity")
        result=self.core.predict(request)
        check(self.scorer.used and result["model"]==MODEL and
              result["usage"]==dict(input_tokens=old["logical"],output_tokens=0),
              "model or token accounting")
        self.received=dict(request=request,response=result)
        return result

    def finish(self):
        check(self.scorer.used and self.received is not None,"no native response")
        exchange=self.received
        self.scorer.current=self.received=None
        return exchange


@contextmanager
def loopback(temperature):
    from jev.serving import Predictor
    from jev.server import make_server
    from jev_systemone import SystemOne
    scorer=BoundScorer()
    predictor=Predictor(scorer,model_name=MODEL,temperature=temperature,method="archived_logits",
                        batch_size=5,prefix_cache=True)
    host=BoundPredictor(predictor,scorer)
    server=make_server(host,host="127.0.0.1",port=0)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        yield SystemOne(server.server_address[1]),host
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)
        check(not thread.is_alive(),"server did not close")


def requests(rt,arm,probe):
    for path in sorted(Path("runs",arm).glob("*/generated.json")):
        meta=submitted(path)
        raw=(path.parent/"traj.json").read_bytes()
        trace=sha256(raw).hexdigest()
        history=json.loads(raw)["messages"]
        records=[json.loads(v) for v in (path.parent/"choices.jsonl").read_bytes().splitlines()]
        check(meta["ids"]==[v["calibration_id"] for v in records],"record order")
        positions=[n for n,m in enumerate(history) if m.get("extra",{}).get("calibration_id")]
        if meta.get("unpriced"):
            check(history[-1]["role"]=="exit" and meta["unpriced"]==[meta["ids"][-1]],"terminal HTTP error")
            positions.append(len(history)-1)
        for pos,choice in zip(positions,records,strict=True):
            key=choice["calibration_id"]
            check(choice["session"]==meta["session"] and
                  (history[pos]["role"]=="exit" or history[pos]["extra"]["calibration_id"]==key),
                  "session or request")
            prefix=history[:pos]
            batch=rt.batch(prefix)
            if batch["kind"]=="retry":
                check("judge" not in choice,"retried classification")
                continue
            summary=rt.summary(prefix,batch)
            old=choice["judge"]
            check(choice["state_sha256"]==digest(summary) and old["id"]==key and old["arm"]==arm,
                  "reconstructed state")
            fields=dict(arm=arm,index=meta["index"],request_id=key,trace_sha256=trace,
                        session=choice["session"],step=choice["step"],attempt=choice["attempt"])
            yield fields,old,prefix,summary
        if probe:break


async def execute(rt,temperature,probe):
    from jev_systemone import receipt
    result=[]
    with loopback(temperature) as (service,host):
        async with service.litellm() as lite:
            for arm in ARMS:
                for fields,judge,prefix,summary in requests(rt,arm,probe):
                    host.scorer.arm(judge)
                    tier=None
                    client_reply=None
                    if arm=="complexity":
                        effort,tier=await lite.classify(summary)
                    elif arm=="classifier":
                        # Preserve the experiment's bounded summary. The separate
                        # direct_contrast experiment checks unabridged prefixes.
                        response=rt.upstream.libsy(prefix,arm,
                            lambda q:service.decide(summary,q["questions"]))
                        effort=response["effort"]
                    else:
                        effort,client_reply=service.codewhale(rt.cw,summary,saving=arm=="saving")
                    pair=host.finish()
                    body=pair["request"]
                    answer=receipt(pair["response"],body["questions"])
                    if arm in CW:
                        # Verify the *actual* decoded HTTP response including timing and extensions.
                        check(client_reply==answer,"wire response differs from server")
                        answer=client_reply
                    check(digest(body["questions"])==judge["question_hash"] and
                          digest(body["state"])==judge["state_hash"],"returned identity")
                    # A transient copy is needed by the Rust request + response
                    # validators on the control machine. Never persist this.
                    result.append(dict(**fields,effort=effort,tier=tier,judge_sha256=judgement_hash(judge),
                        request=body if arm in CW else None,request_sha256=digest(body),
                        response=answer if arm in CW else public_response(answer)))
    return result


def worker(payload):
    check(os.stat("/proc/self/ns/net").st_ino!=os.stat("/proc/1/ns/net").st_ino and
          [r.split(":",1)[0].strip() for r in Path("/proc/net/dev").read_text().splitlines()[2:]]==["lo"],
          "network isolation")
    subprocess.run(["/usr/sbin/ip","link","set","dev","lo","up"],check=True)
    here=Path.cwd()
    check(here.name=="survey05n" and int(Path("node-id").read_text())==payload["node"],"wrong deployment")
    for name in ("cw-native","stage05","native_adapters.py","routing.py","cw.py","evidence.py","judge.py"):
        check(sha256(Path(name).read_bytes()).hexdigest()==payload["files"][name],"deployment "+name)
    with TemporaryDirectory() as tmp:
        root=Path(tmp)
        os.environ.update(HOME=tmp,TMPDIR=tmp,XDG_CACHE_HOME=tmp,LITELLM_LOCAL_MODEL_COST_MAP="True",
                          PYTHON_DOTENV_DISABLED="1",HF_HUB_OFFLINE="1",TOKENIZERS_PARALLELISM="false")
        (root/"jev").mkdir()
        for file,pin in PIN.items():
            data=payload["sources"][file].encode()
            check(sha256(data).hexdigest()==pin,"original Open-Jev "+file)
            (root/"jev"/file).write_bytes(data)
        (root/"jev_systemone.py").write_text(payload["client"])
        sys.path[:0]=[tmp,str(here)]
        import routing as rt,litellm,importlib.metadata
        def deny(*args,**kwargs):
            raise RuntimeError("online experiment transports disabled")
        rt.post=deny
        rt.catalog=deny
        check(importlib.metadata.version("litellm")=="1.113.2","LiteLLM")
        for name,pin in payload["lite"].items():
            check(sha256((Path(litellm.__file__).parent/name).read_bytes()).hexdigest()==pin,"LiteLLM "+name)
        if "native" in payload:
            for name in ("lite_session_router","native_http"):
                (root/(name+".py")).write_text(payload[name],encoding="utf8")
            import native_http
            return asyncio.run(native_http.exercise(rt,payload,sys.modules[__name__]))
        return asyncio.run(execute(rt,payload["temperature"],payload["probe"]))


def judgement_hash(judge):
    return sha256(json.dumps(judge,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def validate(rows,events,queues,traces,final):
    from .jev_systemone import receipt,LEVELS
    from . import cw  # independent check of the Rust answer, never used for serving
    wanted={e["key"]:e for e in events if "judge" in e["choice"]}
    seen=set()
    output=[]
    for item in rows:
        k=item["request_id"]
        check(k in wanted and k not in seen,"unknown or repeated "+k)
        seen.add(k)
        e=wanted[k]
        arm=e["arm"]
        choice=e["choice"]
        old=choice["judge"]
        check(item["session"]==choice["session"] and item["trace_sha256"]==traces[item["session"]]
              and all(item[a]==e[a] for a in ("index","arm","step","attempt")) and
              item["index"] in queues[item["node"]] and item["judge_sha256"]==judgement_hash(old),
              "source binding "+k)
        check(item["cw_valid"]==(1 if arm in CW else None) and
              (arm=="complexity" or item["tier"] is None) and "request" not in item,
              "contract or unexpected payload "+k)
        questions={name:dict(type="choice",criteria=values) for name,values in old["scores"].items()}
        fresh=receipt(item["response"],questions)
        check(fresh["model"]==MODEL and fresh["usage"]==dict(input_tokens=old["logical"],output_tokens=0)
              and set(fresh)=={"model","usage","answers"} and item["effort"] in LEVELS,"native metadata "+k)
        changed=max_p=max_c=0
        for key,before in old["answers"].items():
            a=fresh["answers"][key]
            check(set(a)=={"choice","type","probabilities","confidence"},"unexpected answer shape")
            changed+=a["choice"]!=before["choice"]
            max_c=max(max_c,abs(a["confidence"]-before["confidence"]))
            for label,p in a["probabilities"].items():
                max_p=max(max_p,abs(p-before["probabilities"][label]))
        if arm in CW:
            answers=fresh["answers"]
            independent=cw.select({name:v["probabilities"] for name,v in answers.items()},arm=="saving",
                                  confidence={name:v["confidence"] for name,v in answers.items()})
            check(independent["effort"]==item["effort"],"Rust effort projection "+k)
        if arm=="classifier":
            check(item["effort"]==fresh["answers"]["route"]["choice"],"libsy target")
        if arm=="complexity":
            check(item["tier"]==fresh["answers"]["tier"]["choice"] and item["effort"]==dict(
                  SIMPLE="low",MEDIUM="medium",COMPLEX="high",REASONING="high")[item["tier"]],"LiteLLM mapping")
        check(len(item["request_sha256"])==64 and set(item["request_sha256"])<=set("0123456789abcdef"),"request digest")
        output.append(dict(arm=arm,index=item["index"],step=item["step"],attempt=item["attempt"],
            session=item["session"],node=item["node"],request_id=k,trace_sha256=item["trace_sha256"],
            state_sha256=old["state_hash"],question_sha256=old["question_hash"],request_sha256=item["request_sha256"],
            model=fresh["model"],input_tokens=fresh["usage"]["input_tokens"],output_tokens=fresh["usage"]["output_tokens"],
            actual=e["effort"],native=item["effort"],different=int(e["effort"]!=item["effort"]),
            answer_changes=changed,probability_gap=max_p,confidence_gap=max_c,cw_valid=item["cw_valid"],
            native_answers=encode(fresh["answers"]).decode()))
    check(not final or wanted.keys()==seen,"missing native HTTP calls")
    ordered=sorted(output,key=lambda r:(r["arm"],r["index"],r["step"],r["attempt"]))
    if final:
        check(judgement_hash(ordered)==PUBLIC,"frozen native HTTP replay changed")
    return ordered


def stats(rows):
    return {arm:dict(n=len(records),different=sum(v["different"] for v in records),
                     answers=sum(v["answer_changes"] for v in records),
                     max_probability=max(v["probability_gap"] for v in records),
                     max_confidence=max(v["confidence_gap"] for v in records),
                     logical=sum(v["input_tokens"] for v in records))
            for arm in ARMS if (records:=[v for v in rows if v["arm"]==arm])}


def modules():
    """Copy only five pinned lightweight upstream modules, in memory."""
    from .fleet import remote
    src="""import json
from pathlib import Path
root=Path('/root/workspace/open-jev-bf16/open-jev/jev')
print(json.dumps({f:(root/f).read_bytes().decode() for f in %s}))
"""%list(PIN)
    files=json.loads(remote(3,"python3 -BI -",src.encode()))
    check({k:sha256(v.encode()).hexdigest() for k,v in files.items()}==PIN,"source provenance")
    return files


def collect(node,sources,probe,*,native=None):
    from . import audit,lite_boundary,submissions
    from .fleet import remote,RUN,PY
    payload=dict(node=node,sources=sources,client=Path(__file__).with_name("jev_systemone.py").read_text(encoding="utf8"),
                 files=audit.PINS["files"],temperature=audit.PINS["jev"]["temperature"],
                 lite=lite_boundary.PINS,probe=probe)
    if native is not None:
        from .lite_sessions import PINS as session_pins
        check(not probe and bool(native["judges"]),"native input set")
        payload.update(native=native,lite=lite_boundary.PINS|session_pins)
        for name in ("lite_session_router","native_http"):
            payload[name]=Path(__file__).with_name(name+".py").read_text(encoding="utf8")
    program=base64.b64encode(gzip.compress(submissions.remote_source(__file__).encode())).decode()
    code='import base64,gzip;exec(compile(gzip.decompress(base64.b64decode("'+program+'")),"<systemone>","exec"))'
    cmd=(f"cd {RUN};test -f run.log;test ! -d /proc/$(cat run.pid); "
         f"env -i PATH=/usr/bin:/bin /usr/bin/unshare --net nice -n 14 timeout -k 20s 900s "
         f"{PY[node]} -BI -c '{code}'")
    data=json.loads(gzip.decompress(remote(node,cmd,gzip.compress(encode(payload)))))
    expected=("classifier",) if native and native["direct_only"] else ARMS
    check(set(r["arm"] for r in data)==set(expected),"missing arms")
    print(node,dict(Counter(v["arm"] for v in data)),flush=True)
    return [dict(node=node,**v) for v in data]


def public_response(answer):
    """Drop nondeterministic server timings only after verifying the full response."""
    return {k:answer[k] for k in ("model","usage","answers")}


def rust_checks(items):
    from .cw_native import contract_wire as cw
    rows=[r for r in items if r["arm"] in CW]
    args=(cw.prepare.CACHE/"Codewhale.tar.gz",cw.up.WORK/"crate/target/release/deps",
          cw.up.compiler(),cw.up.WORK)
    with cw.validator(*args) as call:
        out=call(dict(mode="protocol"),[dict(request=r["request"],response=r["response"]) for r in rows])
    for r,v in zip(rows,out,strict=True):
        check(v["request_valid"] and v["response"]["full"] and v["response"]["usage_complete"] and
              all(v["response"]["checks"].values()) and digest(r["request"])==r["request_sha256"],
              "upstream Rust protocol "+r["request_id"])
        r["response"]=public_response(r["response"])
        r["cw_valid"]=1
    for r in items:
        r.pop("request")
        r.setdefault("cw_valid",None)


def run(nodes,probe):
    from . import audit,direct_contrast
    from .plan import WORKERS
    check(set(nodes)<=set(WORKERS) and len(nodes)==len(set(nodes)),"worker list")
    ledger=direct_contrast.closed_ledger()
    source=modules()
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows=sum(pool.map(lambda n:collect(n,source,probe),nodes),[])
    rust_checks(rows)
    final=not probe and set(nodes)==set(WORKERS)
    out=validate(rows,*ledger,final)
    print(len(out),"responses",stats(out),flush=True)
    if final:
        dest=audit.CACHE/"systemone.json"
        tmp=dest.with_suffix(".tmp")
        tmp.write_bytes(encode(rows))
        tmp.replace(dest)


def encode_worker(payload):
    # mini-SWE-agent may write a first-run notice to stdout on import.
    # Only the gzip member belongs on the transport stream.
    with redirect_stdout(sys.stderr):
        return gzip.compress(encode(worker(payload)))


if __name__=="__main__":
    if __package__:
        from .plan import WORKERS
        ap=argparse.ArgumentParser()
        ap.add_argument("nodes",nargs="*",type=int)
        ap.add_argument("--probe",action="store_true")
        opts=ap.parse_args()
        run(opts.nodes or WORKERS,opts.probe)
    else:
        payload=json.loads(gzip.decompress(sys.stdin.buffer.read()))
        sys.stdout.buffer.write(encode_worker(payload))
