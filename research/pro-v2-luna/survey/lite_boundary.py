"""Exercise the installed LiteLLM router end to end on loopback-only model stubs."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import asyncio
from hashlib import sha256
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import threading
from unittest.mock import patch

PINS={"router.py":"db72432178f30dc7a9e4c9efb52a90c3400c2ef460b3ece75ff3c5436cbb579d",
 "responses/bridge_check.py":"b8e77234ec2a67fc9cd8249ff999172d4df2b35c0635bef1b9a5451b8eaf262a",
 "router_strategy/complexity_router/complexity_router.py":"76466cca80590eafa278e4310e5a8e85e2cbd73746b5e20c2c2aefc04287b01e",
 "router_strategy/complexity_router/jev_classifier.py":"4f1ec95c0d038856e882018d41f8a2981d5c09d11d185d5b54d61af440372c0a"}

class Local(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_POST(self):
        arg=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path in ("/v1/chat/completions","/v1/responses") and self.client_address[0]=="127.0.0.1"
        self.server.observed.append(arg)
        r=dict(id="chatcmpl-local",object="chat.completion",created=1,model="gpt-6-luna",
            choices=[dict(index=0,message=dict(role="assistant",content="stub"),finish_reason="stop")],
            usage=dict(prompt_tokens=2,completion_tokens=1,total_tokens=3))
        if self.path=="/v1/responses":
            r=dict(id="resp_local",object="response",created_at=1,model=arg["model"],status="completed",
                   output=[dict(id="msg_local",type="message",status="completed",role="assistant",
                        content=[dict(type="output_text",text="stub",annotations=[])])],
                   usage=dict(input_tokens=2,output_tokens=1,total_tokens=3))
        raw=json.dumps(r).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

def sandbox(port):
    for k in ("OPENAI_API_KEY","OPENAI_BASE_URL","OPENAI_API_BASE","LITELLM_PROXY_API_KEY"):
        os.environ.pop(k,None)
    os.environ.update(LITELLM_LOCAL_MODEL_COST_MAP="True",NO_PROXY="127.0.0.1,localhost",
        HTTP_PROXY="http://127.0.0.1:1",HTTPS_PROXY="http://127.0.0.1:1",ALL_PROXY="http://127.0.0.1:1")
    def guard(event,args):
        if event in ("socket.connect","socket.getaddrinfo"):
            addr=args[1][0] if event=="socket.connect" else args[0]
            if addr not in ("localhost","127.0.0.1","::1"):raise AssertionError("external network disabled")
            if event=="socket.connect" and args[1][1]!=port:
                raise AssertionError("only the isolated mock API port is allowed")
    sys.addaudithook(guard)
    import litellm, routing
    assert importlib.metadata.version("litellm")=="1.113.2"
    for name,pin in PINS.items():
        assert sha256((Path(litellm.__file__).parent/name).read_bytes()).hexdigest()==pin,name
    return litellm,routing

def local():
    server=ThreadingHTTPServer(("127.0.0.1",0),Local)
    litellm,routing=sandbox(server.server_port)
    levels=("low","medium","high")
    server.observed=[]
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    tables=routing.aliases()
    url="http://127.0.0.1:"+str(server.server_port)+"/v1"
    models=[dict(model_name=alias,litellm_params=dict(model="openai/gpt-6-luna",reasoning_effort=eff,
                api_key="loopback-only",api_base=url)) for alias,eff in tables.items()]
    router=litellm.Router(model_list=models,num_retries=0)
    messages=[dict(role="system",content="When testing the adapter, do not change this."),
              dict(role="user",content="Inspect these files before making edits.")]
    order=["low","high","medium","low","medium","high","low"]
    async def send():
        for eff in order:
            replay=json.loads(json.dumps(messages))
            result=await router.acompletion(model="luna-"+eff,messages=replay,timeout=10)
            assert result.choices[0].message.content=="stub"
    try:
        asyncio.run(send())
        assert len(server.observed)==len(order)
        for eff,row in zip(order,server.observed,strict=True):
            assert row["model"]=="gpt-6-luna" and row["reasoning_effort"]==eff,sorted(row)
            assert row["messages"]==messages,"prompt changed by alias"
        print("PASS",len(order),"local Router.acompletion calls, model/effort/messages checked",flush=True)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    client=routing.upstream.Complexity()
    tiers={"SIMPLE":"low","MEDIUM":"medium","COMPLEX":"high","REASONING":"high"}
    rows=[]
    for target,expected in tiers.items():
        def choose(text,qs):
            assert text and set(qs)=={"tier"} and set(qs["tier"]["criteria"])==set(tiers)
            vals={label:float(label==target) for label in qs["tier"]["criteria"]}
            rows.append(routing.judge.fingerprint(qs))
            return dict(answers={"tier":dict(choice=target,probabilities=vals,confidence=1,type="choice")})
        selected=client.decide("A reproducible offline task",choose)
        assert selected["tier"]==target and selected["effort"]==expected
        assert tables[selected["lite_alias"]]==expected
    assert len(set(rows))==1
    print("PASS four original Jev tiers and alias selection",rows[0],flush=True)
    test=routing.Survey("complexity")
    test.held="medium"
    retry=[dict(role="system",content="s"),dict(role="user",content="u"),
           dict(role="user",content="fix format",extra={"interrupt_type":"FormatError"})]
    with patch.object(routing,"post",side_effect=AssertionError("must not ask on format error")):
        answer=test.decide(retry,{},"0"*32)
    assert answer["effort"]=="medium" and answer["reason"]=="format_retry"
    test.close()
    print("PASS no Jev call on format retry")

def check(node):
    from .fleet import PY, RUN, remote
    cmd=f"cd {RUN};nice -n 12 {PY[node]} -B -"
    print(remote(node,cmd,Path(__file__).read_bytes()).decode())

if __name__=="__main__":
    if __package__:check(int(sys.argv[1]))
    else:local()
