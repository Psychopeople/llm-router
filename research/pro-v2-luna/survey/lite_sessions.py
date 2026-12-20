"""Replay the released LiteLLM tier pins on frozen ComplexityRouter traces.

Separate from paid generation. A probe feeds a fixed archived answer to find out
how often the hook calls the classifier. Only the checked native scores may
produce publishable results. Neither trajectory text nor tools leave the worker.
"""
import asyncio
from collections import defaultdict
from contextlib import redirect_stdout
from copy import deepcopy
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch
from .submissions import submitted
from . import lite_session_router as backend

PINS = {
    "caching/affinity_cache.py": "336c7a6aa3932b509d96d1057908b5381937b04b2cdd8c7e57609b6bbe86465a",
    "router_strategy/complexity_router/config.py": "74ab7527998a6cf0240f8c8e98f0c75c3b80b4d473759159c6b1eb12163a7cfb",
    "redis/stores/router_session_pins/__init__.py": "4333d97cd24bda8b3a8d60364705a946ee22b31e2bd5d162c20cb20b659a5ec2",
    "redis/stores/router_session_pins/keys.py": "c2d2c5a45b0b88de4ae25a73b9ef453a896a3be8596f03e04d5bfee59578d309",
    "redis/stores/router_session_pins/handle.py": "e99079f78a8b4370039f5f6c0599c45a4461b72cf2c56a6ffe61c3c0f7b01d43",
}
MODES = dict(every="every_request", anonymous="user_turn", turn="user_turn", affinity="session_affinity")
CLASSIFY = "jev_classifier"
TURN = "user_turn_continuation"
PIN = "session_affinity_pin"
RETRY = "format_retry"


def require(value, reason):
    if not value:
        raise ValueError("LiteLLM session replay: "+reason)


def digest(obj, sort=False):
    return sha256(json.dumps(obj, sort_keys=sort, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


async def boundary(make_client):
    """Same user twice, an independent task and a new human ask in the first task."""
    first = [dict(role="user", content="Read the project notes.")]
    call = dict(id="a", type="function", function=dict(name="bash", arguments="{}"))
    tools = first + [dict(role="assistant", content=None, tool_calls=[call]),
                     dict(role="tool", tool_call_id="a", content="ok")]
    second = tools + [dict(role="user", content="Now add an integration test.")]
    after = second + tools[1:]
    controls = [(first, "A"), (tools, "A"), (first, "B"), (second, "A"), (after, "A")]
    expected = {"every": "CCCCC", "anonymous": "CCCCC", "turn": "CTCCT", "affinity": "CPCPP"}
    for label, mode in MODES.items():
        client = make_client()
        router = backend.build(mode, client)
        asked = []

        def choose(state, questions):
            target = "COMPLEX" if asked else "SIMPLE"
            asked.append(target)
            scores = {k: float(k==target) for k in questions["tier"]["criteria"]}
            return dict(answers={"tier": dict(choice=target, probabilities=scores, confidence=1, type="choice")})

        client.decide = choose
        for j, (prefix, session) in enumerate(controls):
            n = len(asked)
            effort, cause = await backend.route(router, prefix, {}, None if label=="anonymous" else session)
            reason = expected[label][j]
            correct = (j==0 or reason=="P" or j==1 and reason=="T")
            require(cause=={"C": CLASSIFY, "T": TURN, "P": PIN}[reason]
                    and len(asked)==n+int(reason=="C") and effort==("low" if correct else "high"),
                    f"independent session or new human ask {label}/{j}")


async def replay(payload):
    def guard(event, args):
        if event in ("socket.connect", "socket.getaddrinfo"):
            raise RuntimeError("network disabled")
    sys.addaudithook(guard)
    for name in list(os.environ):
        if name.startswith(("OPENAI_", "AZURE_", "LITELLM_")):
            os.environ.pop(name)
    os.environ.update(LITELLM_LOCAL_MODEL_COST_MAP="True", HF_HUB_OFFLINE="1")
    import importlib.metadata
    import litellm
    import routing as rt
    import plan
    import yaml
    from minisweagent.models.litellm_model import LitellmModel
    require(importlib.metadata.version("litellm")=="1.113.2"
            and importlib.metadata.version("mini-swe-agent")=="2.4.6", "versions")
    for name, pin in (payload["pins"] | PINS).items():
        require(sha256((Path(litellm.__file__).parent/name).read_bytes()).hexdigest()==pin, name)
    template = Path("../mini.yaml").read_bytes()
    require(sha256(template).hexdigest()==plan.TEMPLATE_SHA, "template")
    cfg = yaml.safe_load(template)["model"]
    cfg.pop("model_class")
    cfg["model_kwargs"].pop("reasoning_effort", None)
    cfg["model_kwargs"].update(max_completion_tokens=16384, num_retries=0, timeout=15)
    model = LitellmModel(model_name="openai/gpt-6-luna", **cfg)
    await boundary(rt.upstream.LiteJudge)
    clients = {label: rt.upstream.LiteJudge() for label in MODES}
    routers = {label: backend.build(mode, clients[label]) for label, mode in MODES.items()}
    require(all(r.config.session_affinity_ttl_seconds==3600 for r in routers.values()), "tier pin TTL")
    rows = []
    for path in sorted(Path("runs/complexity").glob("*/generated.json")):
        task = submitted(path)
        raw = (path.parent/"traj.json").read_bytes()
        trace = sha256(raw).hexdigest()
        history = json.loads(raw)["messages"]
        positions = [i for i, m in enumerate(history) if m.get("extra", {}).get("calibration_id")]
        choices = [json.loads(s) for s in (path.parent/"choices.jsonl").read_bytes().splitlines()]
        require(positions[0]==2 and task["ids"]==[c["calibration_id"] for c in choices], "history")
        source = task["ids"][0]
        answer = choices[0]["judge"] if payload["probe"] else payload["scores"][source]
        observed = []
        session = task["session"]


        def capture(state, questions):
            pair = (digest(state), digest(questions))
            if not payload["probe"]:
                require(pair==(answer["state_hash"], answer["question_hash"]), "unscored state")
            observed.append(pair)
            return answer

        for client in clients.values():
            client.decide = capture
        for pos, c in zip(positions, choices, strict=True):
            key = c["calibration_id"]
            require(history[pos]["extra"]["calibration_id"]==key and c["session"]==session, "request order")
            prepared = model._prepare_messages_for_api(deepcopy(history[:pos]))
            with patch.object(litellm, "completion", side_effect=lambda **kw: kw):
                fields = model._query(deepcopy(prepared))
            require(fields.pop("messages")==prepared and fields.pop("model")=="openai/gpt-6-luna", "template fields")
            row = dict(index=task["index"], step=c["step"], attempt=c["attempt"], session=session, request_id=key,
                       source_id=source, formal=c["effort"], trace_sha256=trace, messages_sha256=digest(prepared, True))
            if c["reason"]==RETRY:
                require(pos!=2 and rows[-1]["session"]==session, "retry without prior decision")
                row.update(native=rows[-1]["native"], native_hash=None, question_hash=None,
                           **{k: RETRY for k in MODES})
            else:
                selected = set()
                for label, router in routers.items():
                    n = len(observed)
                    effort, cause = await backend.route(router, prepared, fields, None if label=="anonymous" else session)
                    require(cause in (CLASSIFY, PIN, TURN) and len(observed)==n+int(cause==CLASSIFY), "call count")
                    selected.add(effort)
                    row[label] = cause
                require(len(selected)==1 and observed and observed[-1][1]==c["judge"]["question_hash"] and
                        len(set(observed))==1 and row["every"]==CLASSIFY, "different repeated input or target")
                state_hash, question_hash = observed[0]
                row.update(native=selected.pop(), native_hash=state_hash, question_hash=question_hash)
            rows.append(row)
    return rows

def run_node(node, scores, probe):
    from .fleet import remote, RUN, PY
    from .submissions import remote_source
    from .lite_boundary import PINS as base_pins
    import base64
    library = Path(backend.__file__).read_bytes()
    insert = f"import types\nbackend=types.ModuleType('lite_session_router')\nexec({library!r},backend.__dict__)"
    source = remote_source(__file__).replace("from . import lite_session_router as backend", insert, 1)
    encoded = base64.b64encode(gzip.compress(source.encode())).decode()
    command = f'cd {RUN} && nice -n 15 timeout 900s unshare --net -- {PY[node]} -B -c ' + (
        f"""'import base64,gzip;exec(gzip.decompress(base64.b64decode("{encoded}")))'""")
    payload = dict(scores=scores, probe=probe, pins=base_pins)
    raw = remote(node, command, gzip.compress(json.dumps(payload, allow_nan=False).encode()))
    return json.loads(gzip.decompress(raw))


def stats(rows):
    routed = [r for r in rows if r["every"]!=RETRY]
    return dict(requests=len(rows), retries=len(rows)-len(routed), tasks=len({r["session"] for r in rows}),
                changes=sum(r["formal"]!=r["native"] for r in routed),
                **{k: sum(r[k]==CLASSIFY for r in routed) for k in MODES})


def summary(rows, probe):
    counts = stats(rows)
    if probe:
        counts.pop("changes")
    return counts


def validate(rows, openings, transport):
    """Join real user-turn scores, the prior HTTP replay and all four hook results."""
    expected = {r["index"]:r for r in openings if r["arm"]=="complexity"}
    wire = [r for r in transport if r["arm"]=="complexity"]
    mapped = {r["request_id"]:r for r in wire}
    require(len(rows)==len(wire)==len(mapped) and mapped.keys()=={r["request_id"] for r in rows}
            and expected.keys()=={r["index"] for r in rows}, "request coverage")
    joined = sorted(rows, key=lambda r:(r["index"], r["step"], r["attempt"]))
    matches = defaultdict(list)
    for r in joined:
        key = r["request_id"]
        t = mapped[key]
        op = expected[r["index"]]
        require(all(r[k]==t[k] for k in ("index","session","step","attempt","messages_sha256","trace_sha256"))
                and r["formal"]==t["effort"] and r["trace_sha256"]==op["trace"] and
                r["source_id"]==op["request_id"] and r["native"]==op["native"] and
                r["native"] in ("low", "medium", "high"), "binding "+key)
        if r["attempt"]>1:
            require(all(r[k]==RETRY for k in MODES) and r["native_hash"] is None and
                    r["question_hash"] is None, "retry "+key)
            continue
        opening = key==r["source_id"]
        require(r["native_hash"]==op["native_hash"] and r["question_hash"]==op["question_hash"]
                and r["every"]==r["anonymous"]==CLASSIFY and r["turn"]==(CLASSIFY if opening else TURN)
                and r["affinity"]==(CLASSIFY if opening else PIN), "pin path "+key)
        matches[r["index"]].append(r)
    for i, op in expected.items():
        scored = matches[i]
        require(scored and scored[0]["request_id"]==op["request_id"]
                and len(scored)==op["calls"]==op["same_as_opening"]==op["matched"]
                and len([r for r in scored if r["formal"]!=r["native"]])==op["matched_changes"]
                and op["matched_levels"]==1 and digest([r["native_hash"] for r in scored])==op["state_chain"]
                and op["retry"]==sum(r["index"]==i and r["attempt"]>1 for r in rows), f"prefixes {i}")
    return joined


def collect(nodes, probe):
    from . import audit, direct_contrast, native_turns, lite_trace
    import concurrent.futures as cf
    scores = {n:{} for n in nodes}
    if not probe:
        events, queues, traces = direct_contrast.closed_ledger()
        raw = json.loads((audit.CACHE/"native-turns.json").read_bytes())
        openings = native_turns.validate(raw, events, queues, traces, True)
        forms = [r for n in nodes for r in json.loads((audit.CACHE/f"lite-{n}.json").read_bytes())]
        transport = lite_trace.validate(forms, events, traces, True)
        for n in nodes:
            scores[n] = {key: {k:v["native"][k] for k in ("state_hash", "question_hash", "answers")}
                         for key,v in raw.items() if v["row"]["arm"]=="complexity" and v["row"]["index"] in queues[n]}
    result = []
    with cf.ThreadPoolExecutor(len(nodes)) as pool:
        work = {pool.submit(run_node, n, scores[n], probe):n for n in nodes}
        for job in cf.as_completed(work):
            n = work[job]
            part = job.result()
            require(probe or {r["index"] for r in part}==set(queues[n]), "work placement")
            print(n, "probe" if probe else "native", summary(part, probe), flush=True)
            result.extend(part)
    if not probe:
        result = validate(result, openings, transport)
        dst = audit.CACHE/"lite-sessions.json"
        tmp = dst.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, allow_nan=False), encoding="utf8")
        tmp.replace(dst)
    print("probe" if probe else "native", summary(result, probe))


if __name__=="__main__":
    if __package__:
        from .plan import WORKERS
        import argparse
        parser = argparse.ArgumentParser()
        parser.add_argument("--probe", action="store_true", help="Measure call counts on a fixed reply without publishing")
        parser.add_argument("nodes", nargs="*", type=int)
        args = parser.parse_args()
        if args.nodes and (not args.probe or set(args.nodes)-set(WORKERS) or len(set(args.nodes))!=len(args.nodes)):
            parser.error("only --probe accepts a list of distinct worker ids")
        collect(args.nodes or WORKERS, args.probe)
    else:
        with redirect_stdout(sys.stderr):
            rows = asyncio.run(replay(json.loads(gzip.decompress(sys.stdin.buffer.read()))))
        sys.stdout.buffer.write(gzip.compress(json.dumps(rows).encode()))
