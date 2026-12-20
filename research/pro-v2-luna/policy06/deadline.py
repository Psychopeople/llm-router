"""Allow one independently proven verifier timeout. Never write an official reward for it."""
from collections import Counter
from hashlib import sha256
import json

from dynamic import audit as raw
from .fleet import HERE, ROOT, QUEUES, RUN, WORKER_SHA

check = raw.check
PIN = "3447e53e5fdf777cd7291ebcb7e0b4e0a6abb3a3b2cef055ab1dca018dd2aa2b"
TASK = "instance_element-hq__element-web-b007ea81b2ccd001b00f332bee65070aa7fc00f9-vnan"


def proof():
    content = (HERE/"timeout20.json").read_bytes()
    check(sha256(content.replace(b"\r\n", b"\n")).hexdigest() == PIN, "deadline evidence modified")
    rec = json.loads(content)
    a,b = rec["observed"], rec["ended"]
    check(all(a[k] == b[k] for k in a if k != "active_at"), "verification inputs changed")
    check(b["limit_s"] == 3000 and abs(float(b["wait_s"]) - 3000) < .1
          and b["verification_ns"] < a["active_at"]*10**9 < b["end_ns"]
          and b["begin_s"]*10**9 <= b["verification_ns"]
          and b["end_ns"] - b["begin_s"]*10**9 >= 3000*10**9
          and b["worker_sha256"] == WORKER_SHA, "unproven deadline")
    g = b["generated"]
    session = sha256(f"{RUN}/C/{TASK}".encode()).hexdigest()[:32]
    check(g["id"] == TASK and g["session"] == session and g["status"] == "Submitted"
          and g["sha256"] == b["files"]["model.patch"] and g["image"].endswith("@"+json.loads(
              (ROOT/"pins.json").read_bytes())[TASK]), "unproven submission")
    return rec


def supplement(data, groups, events):
    rec = proof()
    submission = rec["ended"]["generated"]
    sid = submission["session"]
    v = data[2]["exported"]["C"][TASK]
    check(v["generated"] and "row" not in v and "reward" not in v, "not a pending submission")
    indices, required = raw.audit_tests.required_counts(ROOT)
    ids = []
    for host, node in enumerate(data):
        check(not node["interruptions"], "unexpected interruptions")
        for arm, cases in node["exported"].items():
            for task, case in cases.items():
                check(indices[task] in QUEUES[host], "wrong host")
                check(case is v or "row" in case, "another missing verdict")
                ids.extend(x["calibration_id"] for x in case["attempts"])
    wires = raw.unique_id(data[0]["wire"], "id")
    q = raw.unique_id(data[0]["routing"], "calibration_id")
    check(len(ids) == len(set(ids)) and wires.keys() == q.keys() == set(ids), "unmatched billing")
    check(len(v["attempts"]) == len(v["choices"]) == 6 and indices[TASK] == 20, "wrong request count")
    check([x["calibration_id"] for x in v["attempts"]] == rec["request_ids"], "deadline request IDs")
    totals = Counter(ungraded=1)
    prev = None
    prior = Counter()
    for step,(c,a) in enumerate(zip(v["choices"], v["attempts"]),1):
        key = a["calibration_id"]
        w,r = wires[key],q[key]
        check(c["calibration_id"] == key and a["step"] == c["step"] == r["step_index"] == step
              and a["attempt"] == c["attempt"] == r["attempt_index"] == 1
              and a["session"] == c["session"] == r["session_id"] == w["session"] == w["prompt_cache_key"] == sid
              and c["policy"] == a["policy"] == "C", key+" scope")
        check(a["outcome"] == "action" and a["finish"] == "tool_calls"
              and r["status_code"] == r["http_status_code"] == 200
              and a["model"] == w["wire_model"] == r["upstream_model"] == "gpt-6-luna", key+" status")
        check(c["effort"] == a["effort"] == w["wire_effort"] == w["baseline_effort"] == w["requested"]
              == r["recommended_profile"] == r["profile"] == r["target_effort"] == "low"
              and r["prev_profile"] == prev and not w["updates"] and r["decision_path"] == "explicit"
              and not any(r[k+"_triggered"] for k in ("handoff","masking","switch")), key+" routing")
        ev = c["evidence"]
        check(ev["kind"] == ("tools" if prev else "opening") and bool(ev["calls"]) == bool(prev)
              and len(ev["calls"]) == len(c["tests"]) and len(c["input_sha256"]) == 64
              and (ev["prompt"],ev["output"],ev["cached"],ev["micro"]) ==
              (prior["prompt"],prior["output"],prior["hit"],prior["micro"]), key+" evidence")
        cash = raw.bill(a,r,key)
        cash["low"] = 1
        totals.update(cash)
        events.append(dict(arm="C",index=20,step=step,attempt=1,effort="low",previous=prev,request_id=key,
                           input_sha256=c["input_sha256"],gateway_previous=prev,wire_switch=0,
                           finish=a["finish"],committed=1,reason=c["reason"],delta=0,latency_us=c["latency_us"],
                           calls=len(ev["calls"]),issues=[x["issue"] for x in ev["calls"]],tests=c["tests"],
                           status=a["outcome"],counts=cash))
        prior = cash.copy()
        prior["micro"] = round(a["estimate"]*1e6)
        prev = "low"
    check(totals["nano"] == 2558840 and len(groups["C"]) == 49 and 20 not in groups["C"]
          and len(groups["E"]) == 50, "unexpected count or cost")
    groups["C"][20] = totals
    # C20 contributes no observed success under the common deadline. Official fields stay empty.
    return dict(task=TASK,node=2,session=sid,verdict="TIMEOUT",passed="",required=required[TASK],
                patch=submission["sha256"],status=submission["status"],seconds=submission["seconds"],verify_s="")
