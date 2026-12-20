"""Test the actual coding policy's outbound effort changes in the 004 mock gateway."""
import asyncio
import json
import httpx

from policy07.decision import Decisions
from dynamic.test_evidence import assistant, result
from gateway04 import service, root


async def check():
    history = [dict(role="user",content="offline")]
    route = Decisions("bidir",root)
    session = "6"*32
    expected = ["low","medium","high","high","medium","medium","low","medium","low"]
    tools = [
        ("false",1,"error"), ("false",1,"error"), ("cat f",0,"code"),
        ("git status",0,"M f"), ("cat a",0,"first"), ("head b",0,"second"),
        ("pytest",1,"1 failed in 0.1s"), ("pytest",0,"1 passed in 0.1s"),
    ]
    app = service(True)
    try:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://127.0.0.1") as client:
                for i, level in enumerate(expected):
                    choice = route.decide(history,{})
                    assert choice["effort"] == level
                    messages = [{k:v for k,v in m.items() if k != "extra"} for m in history]
                    body = dict(messages=messages, model=choice["effort"], max_completion_tokens=16384)
                    headers = {"X-Session-Id":session, "X-Agent-Step":str(i+1),
                               "X-Agent-Attempt":"1", "X-Router-Calibration-Id":f"{i+100:032x}"}
                    r = await client.post("/v1/chat/completions",json=body,headers=headers)
                    assert r.status_code == 200, (i,r.status_code)
                    if i < len(tools):
                        cmd, code, text = tools[i]
                        m = assistant(cmd)
                        m["tool_calls"][0]["id"] = m["extra"]["actions"][0]["tool_call_id"] = str(i)
                        history.extend([m,result(i,code,text)])
    finally:
        route.close()

    def read(name):
        rows = (root/f"check-{name}.jsonl").read_bytes().splitlines()
        return [json.loads(line) for line in rows if json.loads(line).get("session_id" if name=="routing" else "session")==session]
    wires, ledger = read("wire"), read("routing")
    assert len(wires)==len(ledger)==len(expected)
    prior, updates = None, []
    for i, (level,w,r) in enumerate(zip(expected,wires,ledger)):
        if level != (prior or "low"):
            updates.append(level)
        assert w["id"] == r["calibration_id"] == f"{i+100:032x}"
        assert w["baseline_effort"] == "low" and w["prompt_cache_key"] == session
        assert [x["effort"] for x in w["updates"]] == updates
        assert w["requested"] == w["wire_effort"] == r["profile"] == r["target_effort"] == level
        assert r["status_code"] == 200 and r["prev_profile"] == prior
        prior = level
    print("BIDIR WIRE OK", len(wires), len(updates))


if __name__ == "__main__":
    asyncio.run(check())
