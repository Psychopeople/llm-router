"""Offline precedence matrix for native LiteLLM aliases and explicit overrides.

Each invocation runs in its own process, talks only to its own loopback stub
and checks the frozen worker's real setup before exercising the native router.
"""
import asyncio
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import threading
from unittest.mock import patch

LEVELS = ("low", "medium", "high")
PATHS = ("/v1/chat/completions", "/v1/responses")


def require(ok, what):
    if not ok:
        raise ValueError("LiteLLM precedence: "+what)


def cases():
    for url in PATHS:
        for alias in LEVELS:
            for caller in (None, *LEVELS, None):
                yield url,alias,caller


def fingerprint(item):
    return sha256(json.dumps(item, sort_keys=True, ensure_ascii=True, separators=(",",":")).encode()).hexdigest()


def inspect(url, body, alias, caller):
    require(body.get("model") == "gpt-6-luna" and not body.get("stream"), "model or streaming")
    if url == PATHS[0]:
        require("messages" in body and "reasoning" not in body, "chat body")
        actual = body["reasoning_effort"]
        stripped = {k:v for k,v in body.items() if k != "reasoning_effort"}
    else:
        require(url == PATHS[1] and body.get("input") and body.get("tools") and
                body.get("max_output_tokens") == 16384 and "reasoning_effort" not in body and
                set(body["reasoning"]) == {"effort"}, "Responses body")
        actual = body["reasoning"]["effort"]
        stripped = {k:v for k,v in body.items() if k != "reasoning"}
    require(actual == (caller or alias), "wrong effort")
    return dict(path=url, alias=alias, caller=caller, actual=actual,
                override=int(actual!=alias), other_fields_sha256=fingerprint(stripped))


def verify(rows):
    require(len(rows) == 30, "request count")
    by_path = {}
    for pos, (row, (url, alias, caller)) in enumerate(zip(rows,cases(),strict=True)):
        require((row["path"],row["alias"],row["caller"],row["position"]) == (url,alias,caller,pos+1),
                "wrong test order")
        require(row["actual"] == (caller or alias) and row["override"] == int(caller is not None and caller!=alias),
                "selection")
        h = row["other_fields_sha256"]
        require(len(h)==64 and all(c in "0123456789abcdef" for c in h) and h == by_path.setdefault(url,h),
                "changes outside effort")
    require(len(by_path)==2 and len(set(by_path.values()))==2, "distinct protocols")


def run_remote():
    from lite_boundary import Local, ThreadingHTTPServer, sandbox
    class Receiver(Local):
        def do_POST(self):
            self.server.paths.append(self.path)
            super().do_POST()
    server = ThreadingHTTPServer(("127.0.0.1",0),Receiver)
    server.observed,server.paths = [],[]
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        litellm,routing=sandbox(server.server_port)
        import plan,yaml
        from minisweagent.models.litellm_model import LitellmModel
        raw=Path("../mini.yaml").read_bytes()
        require(sha256(raw).hexdigest()==plan.TEMPLATE_SHA,"template")
        template=yaml.safe_load(raw)["model"]
        require(template["model_kwargs"]["reasoning_effort"]=="high","unexpected template")
        import worker05
        kw=worker05.base.setup()["model"]["model_kwargs"]
        require("reasoning_effort" not in kw and "reasoning" not in kw and
                kw["max_completion_tokens"]==16384 and kw["api_base"]=="http://127.0.0.1:28708/v1",
                "active worker must first remove the fixed High value")
        # Exercise both native protocols without retaining a real API endpoint.
        template.pop("model_class")
        template["model_kwargs"]={k:v for k,v in kw.items()
            if k not in ("api_base","api_key","custom_llm_provider","timeout")}
        model=LitellmModel(model_name="openai/gpt-6-luna",**template)
        msg=[dict(role="system",content="Synthetic alias check"),dict(role="user",content="Read a file.")]
        with patch.object(litellm,"completion",side_effect=lambda **args:args):
            fields=model._query(deepcopy(msg))
        fields.pop("model")
        require(fields.get("tools") and fields["messages"]==msg and "reasoning_effort" not in fields,"agent request")
        aliases=routing.aliases()
        url=f"http://127.0.0.1:{server.server_port}/v1"
        router=litellm.Router(model_list=[dict(model_name=name,litellm_params=dict(
                model="openai/gpt-6-luna",reasoning_effort=eff,api_base=url,api_key="loopback-only"))
                for name,eff in aliases.items()],num_retries=0)
        rows=[]
        async def send():
            for route,alias,caller in cases():
                payload=deepcopy(dict(messages=msg) if route==PATHS[0] else fields)
                if caller:
                    payload["reasoning_effort"]=caller
                reply=await router.acompletion(model="luna-"+alias,timeout=15,**payload)
                require(reply.choices[0].message.content=="stub" and len(server.observed)==1 and
                        server.paths==[route],"unexpected request count or path")
                server.paths.clear()
                result=inspect(route,server.observed.pop(),alias,caller)
                rows.append(dict(position=len(rows)+1,**result))
        asyncio.run(send())
        verify(rows)
        return rows
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def collect(node):
    from .fleet import CACHE,PY,RUN,remote
    from .plan import WORKERS
    require(node in WORKERS,"worker node")
    helper=Path(__file__).with_name("lite_boundary.py").read_bytes()
    setup=("import sys,types\nb=types.ModuleType('lite_boundary')\n"
           "sys.modules[b.__name__]=b\nexec("+repr(helper)+",b.__dict__)\n")
    raw=remote(node,f"cd {RUN};nice -n 17 {PY[node]} -B - precedence",setup.encode()+Path(__file__).read_bytes())
    rows=json.loads(raw)
    verify(rows)
    path=CACHE / f"precedence-{node}.json"
    tmp=path.with_suffix(".tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)
    print(node,"verified",len(rows),"local requests, overrides",sum(r["override"] for r in rows),flush=True)


def load(folder, workers, final):
    all_rows=[]
    for node in workers:
        path=folder / f"precedence-{node}.json"
        if not final and not path.exists():
            continue
        rows=json.loads(path.read_bytes())
        verify(rows)
        if all_rows:
            require([dict(row,node=all_rows[0]["node"]) for row in rows]==all_rows[:len(rows)],
                    "different wire payloads across hosts")
        all_rows.extend(dict(node=node,**row) for row in rows)
    return all_rows


if __name__ == "__main__":
    if __package__:
        from .plan import WORKERS
        for node in (list(map(int,sys.argv[1:])) or WORKERS):
            collect(node)
    else:
        with redirect_stdout(sys.stderr):
            rows=run_remote()
        print(json.dumps(rows,separators=(",",":")))
