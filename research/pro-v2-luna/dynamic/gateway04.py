"""Loopback-only, one in-flight operation per request ID across SSH reconnects."""
from contextlib import asynccontextmanager
from contextvars import ContextVar
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import httpx
import uvicorn
import yaml
from fastapi import FastAPI, Request
from fastapi.responses import Response

root = Path(__file__).resolve().parent
home = root.parent
os.chdir(home)
sys.path[:0] = [str(home / "code"), str(home)]
from native.gateway import prepare
from bridge.gateway import wire_details

key_var = ContextVar("key")


def append(name, row):
    with (root / name).open("a", encoding="utf8") as f:
        print(json.dumps(row), file=f)


def service(smoke):
    prepare(home)
    if not smoke:
        for line in Path("/root/llm-router/.env").read_text().splitlines():
            if line.startswith(("OPENAI_API_KEY=", "OPENAI_BASE_URL=")):
                name, value = line.split("=", 1)
                os.environ[name] = value.strip().strip('"')
        assert os.environ['OPENAI_BASE_URL'].rstrip('/') == 'https://api.openai.com/v1'
    else:
        os.environ['OPENAI_API_KEY'] = 'offline'
        os.environ['OPENAI_BASE_URL'] = 'https://api.openai.com/v1'
    from app.main import create_app
    from scripts.run_calibration import plan_for
    cases = json.loads(Path("cases.json").read_bytes())
    _, cfg = plan_for(home.name, mode="effort", strategies=["low", "medium", "high"],
                      cases={c["id"] + "-1": "unused.py" for c in cases})
    assert not cfg["progress_routing"] and not cfg["progress_shadow"]
    for profile in cfg["profiles"]:
        assert profile["id"] == profile["extra_body"]["reasoning_effort"]
        profile["use_configuration_update"] = True
    prefix = "check-" if smoke else ""
    config = root / (prefix + "profiles.yaml")
    config.write_text(yaml.safe_dump(cfg))
    log = root / (prefix + "routing.jsonl")
    if not smoke and log.exists() and log.stat().st_size:
        raise RuntimeError("Existing ledger: do not lose in-flight request identities")
    def simulated(req):
        return httpx.Response(200, json=dict(id="resp_offline", object="response", status="completed",
            model="gpt-6-luna", created_at=1, output=[dict(type="function_call", id="fc_example",
            call_id="call_example", name="bash", arguments='{"command":"echo hello"}', status="completed")],
            usage=dict(input_tokens=10, output_tokens=8, total_tokens=18, input_tokens_details={"cached_tokens":0},
                       output_tokens_details={"reasoning_tokens":2})))
    frozen = create_app(config, log, httpx.MockTransport(simulated) if smoke else None)
    pending = {}
    async def sent(req):
        key, effort, session = key_var.get()
        details = wire_details(json.loads(req.content))
        append(prefix + "wire.jsonl", dict(id=key, session=session, requested=effort, **details))
        if details["wire_effort"] != effort or details["wire_model"] != "gpt-6-luna" or details["prompt_cache_key"] != session:
            raise RuntimeError("Outbound effort/model/cache key mismatch")

    @asynccontextmanager
    async def lifespan(app):
        async with frozen.router.lifespan_context(frozen):
            frozen.state.upstream.event_hooks["request"].append(sent)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=frozen),
                                         base_url="http://127.0.0.1") as client:
                app.state.client = client
                yield

    entry = FastAPI(lifespan=lifespan)
    @entry.get("/health")
    async def health():
        return {"ready":True,"smoke":smoke}

    @entry.post("/v1/chat/completions")
    async def chat(request: Request):
        raw = await request.body()
        head = {k: v for k, v in request.headers.items() if k.startswith("x-") or k=="content-type"}
        key, session = head["x-router-calibration-id"], head["x-session-id"]
        obj = json.loads(raw)
        effort = obj["model"]
        if effort not in ("low","medium","high") or obj.get("stream"):
            return Response(status_code=400)
        fingerprint = sha256(raw + json.dumps(sorted((k,v) for k,v in head.items()
                             if k.startswith(("x-agent-","x-router-","x-session-")))).encode()).hexdigest()
        if key in pending:
            digest, task = pending[key]
            if digest != fingerprint:
                return Response(status_code=409)
            append(prefix+"redeliveries.jsonl", {"id":key})
        else:
            key_var.set((key, effort, session))
            task = asyncio.create_task(entry.state.client.post("/v1/chat/completions", content=raw, headers=head))
            pending[key] = fingerprint, task
        r = await asyncio.shield(task)
        return Response(r.content, status_code=r.status_code, media_type="application/json")
    return entry


if __name__ == "__main__":
    smoke = sys.argv[1] == "check"
    if smoke:
        async def test():
            app = service(True)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                             base_url="http://127.0.0.1") as client:
                    turns = [{"role":"user","content":"offline"}]
                    for n, level in enumerate(("low","medium","high","medium"),1):
                        headers = {"X-Session-Id":"7"*32, "X-Agent-Step":str(n), "X-Agent-Attempt":"1",
                                   "X-Router-Calibration-Id":f"{n:032x}"}
                        data = dict(model=level, messages=turns, max_completion_tokens=16384)
                        async def post():
                            return await client.post("/v1/chat/completions",json=data,headers=headers)
                        x,y = await asyncio.gather(post(),post())
                        assert x.status_code == 200 and x.content==y.content,(n,x.status_code,x.text[:180])
                        data["max_completion_tokens"]=4096
                        assert (await post()).status_code==409
                        turns.extend([{"role":"assistant","content":"ok"},{"role":"user","content":"next"}])
            print("GATEWAY MOCK OK")
        asyncio.run(test())
    else:
        assert sys.argv[1]=="live"
        uvicorn.run(service(False),host="127.0.0.1",port=28696,access_log=False,log_level="warning")
