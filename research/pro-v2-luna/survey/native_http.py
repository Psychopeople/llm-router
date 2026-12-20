"""Offline integration of native inputs AND the pinned Jev HTTP protocol.

No live model. A score may only serve the exact input that produced it.
Uses the isolated server, Rust protocol validator and request binding from
jev_systemone_replay. No messages or tool outputs are written to the CSV.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch


def check(ok, message):
    if not ok:
        raise ValueError("native HTTP: "+message)


def preparation():
    import plan, yaml, litellm, importlib.metadata
    from minisweagent.models.litellm_model import LitellmModel
    template = Path("../mini.yaml").read_bytes()
    check(sha256(template).hexdigest()==plan.TEMPLATE_SHA and
          importlib.metadata.version("mini-swe-agent")=="2.4.6","template or executor")
    config = yaml.safe_load(template)["model"]
    config.pop("model_class")
    config["model_kwargs"].pop("reasoning_effort",None)
    config["model_kwargs"].update(max_completion_tokens=16384,num_retries=0,timeout=15)
    model = LitellmModel(model_name="openai/gpt-6-luna",**config)

    def prepare(prefix):
        prepared = model._prepare_messages_for_api(deepcopy(prefix))
        with patch.object(litellm,"completion",side_effect=lambda **kw:kw):
            fields = model._query(deepcopy(prepared))
        check(fields.pop("messages")==prepared and fields.pop("model")=="openai/gpt-6-luna","solver boundary")
        return prepared,fields
    return prepare


async def exercise(rt,payload,wire):
    """Only run in the network namespace created by wire.worker."""
    import lite_session_router as hooks
    from jev_systemone import receipt
    spec = payload["native"]
    arms = ("classifier",) if spec["direct_only"] else wire.ARMS
    prepare = None if spec["direct_only"] else preparation()
    results = []
    checked = set()
    with wire.loopback(payload["temperature"]) as (service,host):
        async with service.litellm() as lite:
            router = hooks.from_service("user_turn",lite)
            for arm in arms:
                for meta,_,prefix,_ in wire.requests(rt,arm,False):
                    key = meta["request_id"]
                    judge = spec["judges"].get(key)
                    if judge is not None:
                        host.scorer.arm(judge)
                    elif arm!="complexity":
                        # Over-length Direct windows or later CodeWhale steps.
                        continue
                    reply = None
                    if arm=="classifier":
                        result = rt.upstream.libsy(prefix,"classifier",service.switchyard)
                        effort,reply = result["effort"],result["judge"]
                    elif arm in wire.CW:
                        check(len(prefix)==2 and prefix[1]["role"]=="user","not a literal opening")
                        effort,reply = service.codewhale_user(rt.cw,prefix[1]["content"],saving=arm=="saving")
                    else:
                        prepared,fields = prepare(prefix)
                        effort,cause = await hooks.route(router,prepared,fields,meta["session"])
                        pin = spec["hooks"][key]
                        check(key not in checked and wire.judgement_hash(prepared)==pin["messages_sha256"]
                              and meta["session"]==pin["session"] and meta["trace_sha256"]==pin["trace_sha256"]
                              and (effort,cause)==(pin["native"],pin["turn"]),"unexpected session pin "+key)
                        checked.add(key)
                        if judge is None:
                            check(cause=="user_turn_continuation" and host.scorer.current is None
                                  and host.received is None,"unexpected additional HTTP call")
                            continue
                        check(cause=="jev_classifier","missing HTTP classification")
                    pair = host.finish()
                    body = pair["request"]
                    answer = receipt(pair["response"],body["questions"])
                    if reply is not None:
                        check(reply==answer,"client/server disagreement")
                    tier = answer["answers"]["tier"]["choice"] if arm=="complexity" else None
                    results.append(dict(**meta,effort=effort,tier=tier,judge_sha256=wire.judgement_hash(judge),
                                        request=body if arm in wire.CW else None,request_sha256=wire.digest(body),
                                        response=answer if arm in wire.CW else wire.public_response(answer)))
    check(set(spec["hooks"])==checked and {x["request_id"] for x in results}==spec["judges"].keys()
          and len(results)==len(spec["judges"]),"incomplete HTTP or user-turn coverage")
    return results


def targets(inputs, scores, events):
    """Use native decisions as transport controls without changing the historical events."""
    source = {e["key"]:e for e in events}
    controls = []
    rows = {}
    for r in inputs:
        if not r["eligible"]:
            continue
        key = r["request_id"]
        e = source[key]
        owner = r.get("source_id",key)
        native = scores[owner]["native"]
        check(key not in rows and r["index"]==e["index"] and r["summary"]==e["effort"]
              and r.get("arm","classifier")==e["arm"] and native["state_hash"]==r["native_hash"]
              and native["question_hash"]==e["choice"]["judge"]["question_hash"]
              and (owner==key if e["arm"]!="saving" else
                   source[owner]["arm"]=="dual" and source[owner]["index"]==e["index"])
              and r["native"] in ("low","medium","high"),
              "score binding "+key)
        rows[key] = r
        controls.append(dict(e,effort=r["native"],choice=dict(e["choice"],judge=native)))
    return controls,rows


def compare(http, inputs, counts):
    check(len(inputs)==len(http) and {r["request_id"] for r in http}==inputs.keys(),"HTTP coverage")
    public = []
    for r in http:
        k = r["request_id"]
        source = inputs[k]
        check(source["native"]==r["actual"] and r["state_sha256"]==source["native_hash"]
              and r["actual"]==r["native"] and not r["different"] and not r["answer_changes"]
              and 0<=r["probability_gap"]<1e-5 and 0<=r["confidence_gap"]<1e-5,"transport change "+k)
        public.append(dict(arm=r["arm"],index=r["index"],step=r["step"],request_id=k,
                           source_id=source.get("source_id",k),state_sha256=r["state_sha256"],
                           question_sha256=r["question_sha256"],trace_sha256=r["trace_sha256"],
                           request_sha256=r["request_sha256"],formal=source["summary"],local=r["actual"],
                           http=r["native"],input_changed=int(source["different"]),http_changed=r["different"],
                           prior_http_fits=source.get("http_fits"),model=r["model"],logical=r["input_tokens"],
                           answer_changes=r["answer_changes"],max_p=r["probability_gap"],
                           max_conf=r["confidence_gap"],cw_valid=r["cw_valid"],continuations=counts.get(k,0)))
    return public


def run(direct_only=False):
    from . import audit, direct_contrast, native_turns, lite_sessions, lite_trace, metrics
    from . import jev_systemone_replay as wire
    from .plan import WORKERS

    def load(name):
        return json.loads((audit.CACHE/(name+".json")).read_bytes())

    events,queues,traces = direct_contrast.closed_ledger()
    recorded = load("direct-contrast")
    inputs = direct_contrast.compare(recorded,[r for n in WORKERS for r in load(f"direct-{n}")],events,queues,True)
    hooks = []
    if not direct_only:
        users = load("native-turns")
        openings = native_turns.validate(users,events,queues,traces,True)
        check(not (recorded.keys() & users.keys()),"duplicated native score IDs")
        recorded.update(users)
        inputs.extend(openings)
        transport = lite_trace.validate([r for n in WORKERS for r in load(f"lite-{n}")],events,traces,True)
        hooks = [r for r in lite_sessions.validate(load("lite-sessions"),openings,transport)
                 if r["turn"]!=lite_sessions.RETRY]
    controls,lookup = targets(inputs,recorded,events)
    source = wire.modules()

    def serve(n):
        judges = {e["key"]:e["choice"]["judge"] for e in controls if e["index"] in queues[n]}
        pins = {r["request_id"]:r for r in hooks if r["index"] in queues[n]}
        return wire.collect(n,source,False,native=dict(direct_only=direct_only,judges=judges,hooks=pins))

    with ThreadPoolExecutor(max_workers=4) as pool:
        items = sum(pool.map(serve,WORKERS),[])
    if direct_only:
        for item in items:
            check(item.pop("request") is None,"private body")
            item["cw_valid"] = None
    else:
        wire.rust_checks(items)
    # The summary-protocol digest applies only to that earlier dataset.
    # Exact coverage of the different native input set is checked by compare().
    validated = wire.validate(items,controls,queues,traces,False)
    counts = Counter(r["source_id"] for r in hooks if r["turn"]==lite_sessions.TURN)
    table = compare(validated,lookup,counts)
    print("native HTTP",len(table),"earlier transport too small",sum(r["prior_http_fits"]==0 for r in table),
          "without another call",sum(counts.values()),"max probability gap",max(r["max_p"] for r in table))
    if not direct_only:
        out = Path(__file__).with_suffix(".csv")
        tmp = out.with_suffix(".csv.tmp")
        metrics.table(tmp,table)
        tmp.replace(out)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--direct-only",action="store_true",help="Check Direct without publishing")
    run(parser.parse_args().direct_only)
