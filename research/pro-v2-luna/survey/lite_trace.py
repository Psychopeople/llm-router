"""Replay visible prefixes through the installed LiteLLM and a local fake API.

The three calls per prefix never go to the experiment gateway. No tool executes.
Per-request proof contains counts and digests only, never the original messages.
"""
import asyncio
from contextlib import redirect_stdout
from copy import deepcopy
import gzip
from hashlib import sha256
import json
import re
from pathlib import Path
from .submissions import submitted
import sys
import threading
from unittest.mock import patch


def digest(x):
    return sha256(json.dumps(x,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def text(value):
    if isinstance(value,str) or value is None:return value or ""
    if not all(p["type"] in {"text","input_text","output_text"} and isinstance(p["text"],str) for p in value):
        raise ValueError("non-text SWE message")
    return "".join(p["text"] for p in value)


def events(content,chat):
    # Represent the semantics shared by Chat Completions and Responses.
    # Tool-only assistant turns may lack an empty message in Responses.
    for part in content:
        if chat:
            role=part["role"]
            value=text(part.get("content"))
            if role=="tool":
                yield "result",part["tool_call_id"],value
            elif role!="assistant" or value:
                yield "message",role,value
            for call in part.get("tool_calls") or []:
                yield "call",call["id"],call["function"]["name"],call["function"]["arguments"]
        elif part["type"]=="message":
            value=text(part["content"])
            if part["role"]!="assistant" or value:
                yield "message",part["role"],value
        elif part["type"]=="function_call":
            yield "call",part["call_id"],part["name"],part["arguments"]
        elif part["type"]=="function_call_output":
            yield "result",part["call_id"],text(part["output"])
        else:raise ValueError("unexpected Responses item")


def compare(raw,via,prepared,tools,effort,logical):
    if any(body.get("stream",False) is not False for body in (raw,via,logical)):
        raise ValueError("unexpected streaming")
    if {"stream":False,**raw}!={"stream":False,**via}:
        raise ValueError("LiteLLM aliases changed body keys: "+str([k for k in raw.keys()|via.keys()
                                                                  if raw.get(k)!=via.get(k)]))
    if raw.get("model")!="gpt-6-luna" or raw.get("reasoning",{}).get("effort")!=effort or raw.get("max_output_tokens")!=16384:
        raise ValueError("Responses model/effort/token limit "+str(sorted(raw)))
    if logical.get("model")!=effort or logical.get("max_completion_tokens")!=16384 or "reasoning_effort" in logical:
        raise ValueError("gateway target/limit "+str(sorted(logical)))
    expected=[dict(type=t["type"],strict=None,**t["function"]) if "strict" not in t["function"]
              else dict(type=t["type"],**t["function"]) for t in tools]
    if raw.get("tools")!=expected or logical.get("tools")!=tools:
        raise ValueError("tool schema changed")
    original=list(events(prepared,True))
    for body,key in ((raw,"input"),(logical,"messages")):
        converted=list(events(body[key],key=="messages"))
        if converted!=original:
            delta=next((i for i,(u,v) in enumerate(zip(original,converted)) if u!=v),min(len(original),len(converted)))
            raise ValueError(f"changed {key} event {delta} of {len(original)} / {len(converted)}")
    return dict(direct_sha256=digest(raw),alias_sha256=digest(via),logical_sha256=digest(logical),
                stream_field_added="stream" in via and "stream" not in raw,
                messages_sha256=digest(prepared),tools_sha256=digest(tools),events_sha256=digest(original),
                messages=len(prepared),results=sum(m["role"]=="tool" for m in prepared),
                calls=sum(len(m.get("tool_calls") or []) for m in prepared))


def records(limit=0):
    for arm in ("alias","complexity"):
        count=0
        for f in sorted(Path("runs",arm).glob("*/generated.json")):
            if limit and count>=limit:break
            row=submitted(f)
            choices=[json.loads(x) for x in (f.parent/"choices.jsonl").read_bytes().splitlines()]
            b=(f.parent/"traj.json").read_bytes()
            trace=sha256(b).hexdigest()
            msgs=json.loads(b)["messages"]
            if row["arm"]!=arm or row["ids"]!=[c["calibration_id"] for c in choices]:
                raise ValueError("episode chain")
            positions=[i for i,m in enumerate(msgs) if m.get("extra",{}).get("calibration_id")]
            for c,j in zip(choices,positions,strict=True):
                if c["calibration_id"]!=msgs[j]["extra"]["calibration_id"] or c["session"]!=row["session"]:
                    raise ValueError("message position")
                name=c.get("alias",c.get("lite_alias"))
                if name is None and c["reason"]=="format_retry":
                    name="luna-"+c["effort"]
                if name!="luna-"+c["effort"]:raise ValueError("wrong alias")
                yield row,trace,c,name,msgs[:j]
            count+=1


def run_remote(limit=0):
    from lite_boundary import Local,ThreadingHTTPServer,sandbox
    server=ThreadingHTTPServer(("127.0.0.1",0),Local)
    litellm,routing=sandbox(server.server_port)
    from minisweagent.models.litellm_model import LitellmModel
    import yaml,plan,importlib.metadata
    if importlib.metadata.version("mini-swe-agent")!="2.4.6":raise ValueError("agent version")
    template=Path("../mini.yaml").read_bytes()
    if sha256(template).hexdigest()!=plan.TEMPLATE_SHA:raise ValueError("template hash")
    config=yaml.safe_load(template)["model"]
    config.pop("model_class",None)
    config["model_kwargs"].pop("reasoning_effort",None)
    config["model_kwargs"].update(max_completion_tokens=16384,num_retries=0,timeout=15)
    model=LitellmModel(model_name="openai/gpt-6-luna",**config)
    url="http://127.0.0.1:"+str(server.server_port)+"/v1"
    local=dict(api_base=url,api_key="loopback-only")
    aliases=routing.aliases()
    router=litellm.Router(model_list=[dict(model_name=name,litellm_params=dict(
          model="openai/gpt-6-luna",reasoning_effort=eff,**local)) for name,eff in aliases.items()],num_retries=0)
    server.observed=[]
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    def receipt(out):
        if out.choices[0].message.content!="stub" or len(server.observed)!=1:
            raise ValueError("unexpected response or request count")
        return server.observed.pop()
    rows=[]
    async def replay():
        for row,trace,c,name,msgs in records(limit):
            before=digest(msgs)
            prepared=model._prepare_messages_for_api(deepcopy(msgs))
            with patch.object(litellm,"completion",side_effect=lambda **kw:kw):
                fields=model._query(deepcopy(prepared))
            target=fields.pop("model")
            eff=c["effort"]
            if aliases[name]!=eff or fields["messages"]!=prepared:raise ValueError("query shape")
            normal=receipt(await asyncio.to_thread(litellm.completion,model=target,reasoning_effort=eff,
                                                   **local,**deepcopy(fields)))
            via=receipt(await router.acompletion(model=name,**deepcopy(fields)))
            if before!=digest(msgs):raise ValueError("mutated trajectory")
            logical=receipt(await asyncio.to_thread(litellm.completion,model=eff,custom_llm_provider="openai",
                                                    **local,**deepcopy(fields)))
            proof=compare(normal,via,prepared,fields["tools"],eff,logical)
            rows.append(dict(request_id=c["calibration_id"],session=row["session"],index=row["index"],arm=row["arm"],
                             step=c["step"],attempt=c["attempt"],alias=name,effort=eff,trace_sha256=trace,**proof))
    try:asyncio.run(replay())
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()
    return rows


def validate(rows,events,traces,final):
    """Bind transport proofs to the exact trajectory replayed by the selector."""
    need={e["key"]:e for e in events if e["arm"] in ("alias","complexity")}
    ids={r["request_id"] for r in rows}
    if len(ids)!=len(rows) or final and ids!=set(need):
        raise ValueError("duplicate or incomplete LiteLLM replay")
    valid=[]
    for r in rows:
        if r["request_id"] not in need:continue
        e=need[r["request_id"]]
        keys=("arm","index","step","attempt","effort")
        if any(r[k]!=e[k] for k in keys) or r["alias"]!="luna-"+e["effort"] or r["session"]!=e["choice"]["session"]:
            raise ValueError("LiteLLM mapping mismatch")
        sha=("messages","tools","events","trace","logical","direct","alias")
        if not all(re.fullmatch("[0-9a-f]{64}",r[k+"_sha256"]) for k in sha):
            raise ValueError("LiteLLM message digest")
        if final and traces.get(r["session"])!=r["trace_sha256"]:
            raise ValueError("different trajectory in selector and HTTP replay")
        if r["messages"]<2 or r["results"]<0 or r["calls"]<r["results"] or (
                r["stream_field_added"]!=(r["direct_sha256"]!=r["alias_sha256"])):
            raise ValueError("LiteLLM replay shape")
        valid.append(r)
    if len({r["tools_sha256"] for r in valid})>1:raise ValueError("bash tool changed")
    return sorted(valid,key=lambda r:(r["arm"],r["index"],r["step"],r["attempt"]))


def source():
    # Transmit the read-only scripts and generation reader in memory.
    helper=Path(__file__).with_name("lite_boundary.py").read_bytes()
    setup=("import sys,types\nb=types.ModuleType('lite_boundary')\n"
           "sys.modules[b.__name__]=b\nexec("+repr(helper)+",b.__dict__)\n")
    from .submissions import remote_source
    return setup.encode()+remote_source(__file__).encode()+b"\n"


def collect(node,limit=0):
    from .fleet import remote,RUN,PY,CACHE
    cmd=f"cd {RUN};nice -n 17 timeout --kill-after=20s 900s {PY[node]} -B - {limit}"
    result=remote(node,cmd,source())
    rows=json.loads(gzip.decompress(result))
    if not limit:
        dst=CACHE/f"lite-{node}.json"
        tmp=dst.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows,sort_keys=True),encoding="utf8")
        tmp.replace(dst)
    print(node,len(rows),"prefixes,",sum(v["results"] for v in rows),"visible results,",
          len({v["session"] for v in rows}),"sessions",flush=True)
    return rows


if __name__=="__main__":
    if __package__:
        from .plan import WORKERS
        import argparse
        parser=argparse.ArgumentParser()
        parser.add_argument("nodes",nargs="*",type=int)
        parser.add_argument("--limit",type=int,default=0)
        args=parser.parse_args()
        if args.limit<0 or set(args.nodes)-set(WORKERS):parser.error("unexpected node or limit")
        for node in args.nodes or WORKERS:collect(node,args.limit)
    else:
        with redirect_stdout(sys.stderr):
            rows=run_remote(int(sys.argv[1]))
        sys.stdout.buffer.write(gzip.compress(json.dumps(rows).encode()))
