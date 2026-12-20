"""Read-only consistency checks for published Survey 005 tables (Python stdlib).

No model calls, repositories, private receipts or SSH. Does not authenticate
the source data or re-run SWE-bench. For a primary-source audit use audit.py.
"""
from collections import Counter, defaultdict
import csv
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
TIMEOUT_PIN = "e23051d212b9107b8eba40578a272ae0572509899cd050d4b7f96adb5ce14a24"
HISTORY = ("none", "low", "medium", "high", "ladder", "session")
NEW = ("mom", "task", "classifier", "stage", "dual", "catalog", "saving", "complexity", "alias", "table", "adaptive")
LEVELS = ("low", "medium", "high")
JEV = ("classifier", "dual", "saving", "complexity")
TOKENS = ("prompt", "hit", "write", "long", "output", "reasoning")
BILL = (*TOKENS, "nano")
NAMES = (*BILL, "unpriced", "calls", "main_calls", "router_calls", "judge_calls", "main_nano", "router_nano")
MOVES = (*LEVELS, "up", "down", "changed", "retry", "wire_changes", "tool_calls", "multi", "incomplete", "jev_tokens")
TASK_DIGEST = "66d8f7ab10f573410339a44cebd0ba0d25b8bb46b2b9d6093d83c288c6dcb9b1"


def check(value, message):
    if not value:
        raise ValueError(message)


def rows(folder, name):
    with (folder / (name + ".csv")).open(encoding="utf8", newline="") as f:
        yield from csv.DictReader(f)


def unique(records, key, table):
    result = {}
    for r in records:
        k = key(r)
        check(k not in result, f"{table}: duplicate {k}")
        result[k] = r
    return result


def episode(r):
    return r["arm"], int(r["index"])


def money(nano):
    return f"{Decimal(nano) / 1_000_000_000:.9f}"


def charge(r, prefix, ctx):
    result = Counter({k: int(r[prefix + k]) for k in BILL})
    p, h, w, long, out, reasoning = (result[k] for k in TOKENS)
    check(min(result.values()) >= 0 and long <= w and h + w <= p and reasoning <= out, ctx + " invalid tokens")
    check(result["nano"] == 100*(p-h-w) + 10*h + 125*(w-long) + 250*long + 500*out, ctx + " bad price " + prefix)
    return result


def compare_totals(expected, record, keys, ctx):
    for k in keys:
        check(int(record[k]) == expected[k], f"{ctx} {k} {record[k]} != {expected[k]}")
    for k in ("", "main_", "router_"):
        check(record[k + "usd"] == money(expected[k + "nano"]), ctx + " USD " + k)
    check(record["cost_basis"] == ("known_subtotal" if expected["unpriced"] else "complete"), ctx + " basis")


def sequence(pair, requests, seen):
    arm, idx = episode(pair)
    name = f"{arm}[{idx}]"
    check(requests and pair.get("verify_limit_s","3000")=="3000",name+" deadline")
    if pair.get("verification")=="verifier_timeout":
        check((arm,idx)==("adaptive",20) and pair["solved"]=="0" and
              all(pair[k]=="" for k in ("passed","required","official_solved","verify_s")),
              name+" no official grade on timeout")
    else:
        check(pair.get("verification","official")=="official" and pair.get("official_solved",pair["solved"])==
              pair["solved"]==str(int(int(pair["passed"])==int(pair["required"]))),name+" verdict")
        check(0<=int(pair["passed"])<=int(pair["required"]) and int(pair["required"])>0,name+" tests")
    step = attempt = 1
    baseline = prior = committed = ""
    updates = 0
    total = Counter()
    for pos, r in enumerate(requests):
        ctx = name + " " + r["request_id"]
        level = r["effort"]
        kind = "retry" if attempt > 1 else "tools" if pos else "opening"
        check(episode(r) == (arm, idx) and r["session"] == pair["session"] and
              (int(r["step"]), int(r["attempt"])) == (step, attempt) and r["kind"] == kind, ctx + " prefix")
        check(r["opening_sha256"] == requests[0]["opening_sha256"] and level in LEVELS and
              r["previous"] == prior and (kind != "retry" or level == prior) and
              (arm not in ("adaptive", "table", "mom") or level == requests[0]["effort"]), ctx + " effort")
        if r["expired_idle_s"]:
            check(float(r["expired_idle_s"]) > 1800, ctx + " expiry")
            baseline = committed = ""
            updates = 0
        changed = int(bool(committed) and committed != level)
        delta = LEVELS.index(level) - LEVELS.index(prior or level)
        check((r["level0"], r["committed"], int(r["updates"]), int(r["delta"]), int(r["change"])) ==
              (baseline or level, committed, updates + changed, delta, changed), ctx + " cache history")
        local = arm in JEV and kind != "retry"
        catalog = arm == "catalog" and kind != "retry"
        for k in ("judge_input", "judge_question", "judge_answers", "jev_tokens"):
            check(bool(r[k]) == local, ctx + " " + k)
        check(bool(r["routing_id"]) == catalog, ctx + " catalog calls")
        if local:
            answers = {k:v["choice"] for k,v in json.loads(r["judge_answers"]).items()}
            if arm == "classifier":
                check(answers == {"route": level}, ctx + " DirectClassifier")
            elif arm == "complexity":
                mapping = dict(SIMPLE="low", MEDIUM="medium", COMPLEX="high", REASONING="high")
                check(answers == {"tier": r["tier"]} and mapping[r["tier"]] == level, ctx + " complexity")
            else:
                check(answers == {"tier": r["tier"], "thinking": r["thinking"]}, ctx + " CodeWhale")
        if arm == "alias" or arm == "complexity" and local:
            check(r["alias"] == "luna-" + level, ctx + " LiteLLM alias")
        for key in (r["request_id"], r["routing_id"]) if catalog else (r["request_id"],):
            check(re.fullmatch("[0-9a-f]{32}", key) and key not in seen, ctx + " duplicate request")
            seen.add(key)
        failed = r["status"] == "error"
        check(r["status"] in ("error", "action", "format_error") and int(r["unpriced"]) == int(failed), ctx + " status")
        if failed:
            check(pos == len(requests)-1 and r["http_status"] in ("500", "504") and r["finish"] == "http_error"
                  and all(not r[k] for k in (*BILL, "usd")), ctx + " missing receipt")
        else:
            check(r["http_status"] == "200" and r["finish"] in ("stop","tool_calls","length","content_filter"), ctx + " HTTP")
        main = Counter() if failed else charge(r, "", ctx)
        extra = charge(r, "router_", ctx)
        check(catalog or not any(extra.values()), ctx + " extra charge")
        known = money(main["nano"] + extra["nano"])
        check(r["known_usd"] == known and (failed or r["usd"] == known), ctx + " request USD")
        total.update(main)
        total.update(extra)
        partial = r["finish"] in ("length", "content_filter")
        total.update({level: 1, "main_calls": 1, "calls": 1 + catalog, "unpriced": int(failed),
                      "main_nano": main["nano"], "router_nano": extra["nano"], "router_calls": int(catalog),
                      "judge_calls": int(local), "jev_tokens": int(r["jev_tokens"] or 0), "incomplete": int(partial),
                      "up": int(delta>0), "down": int(delta<0), "retry": int(attempt>1), "wire_changes": changed,
                      "tool_calls": int(r["tools"]), "multi": int(int(r["tools"])>1)})
        if not (partial or failed):
            committed, baseline = level, baseline or level
            updates += changed
        prior = level
        if r["status"] == "action":
            step, attempt = step+1, 1
        else:
            attempt += 1
    total["changed"] = int(bool(total["up"] + total["down"]))
    check(pair["efforts"] == "".join(r["effort"][0].upper() for r in requests), name + " action list")
    compare_totals(total, pair, NAMES + MOVES, name)


def comparisons(folder, pairs, count):
    expected = {(a,b) for a in NEW for b in ("low","medium","high","session")} | {("saving","dual")}
    table = unique(rows(folder,"paired"), lambda r:(r["arm"],r["baseline"]), "paired")
    check(set(table)==expected, "missing comparisons")
    for (a,b), r in table.items():
        ctx = a+" vs "+b
        votes = Counter(int(pairs[a,i]["solved"])-int(pairs[b,i]["solved"]) for i in range(count))
        check([int(r[k]) for k in ("wins","ties","losses","n")] == [votes[1],votes[0],votes[-1],count], ctx+" votes")
        known, ref = [sum(int(pairs[x,i]["nano"]) for i in range(count)) for x in (a,b)]
        missing = sum(int(pairs[a,i]["unpriced"]) for i in range(count))
        check(int(r["known_nano"])==known and int(r["reference_nano"])==ref and int(r["unpriced"])==missing,ctx+" bill")
        check(r["missing_to_parity_usd"]==(money(ref-known) if missing and ref>known else ""), ctx+" parity")
        check(abs(float(r["saved_pct"])-100*(1-known/ref))<=0.000051 and
              abs(float(r["pp"])-100*(votes[1]-votes[-1])/count)<=0.000051, ctx+" deltas")


def check_workflow(timeline,groups,pairs):
    prior=[]
    finish=0
    for pos,r in enumerate(timeline,1):
        key="adaptive",int(r["index"])
        pair=pairs[key]
        ctx=f"adaptive[{key[1]}] decision {pos}"
        expected=sha256(json.dumps(prior,sort_keys=True).encode()).hexdigest()
        check(int(r["sequence"])==pos and float(r["started"])>=finish and r["prior_hash"]==expected
              and {x["effort"] for x in groups[key]}=={r["effort"]},ctx+" history")
        if pair.get("verification")=="verifier_timeout":
            check(pos==len(timeline) and r["feedback_received"]=="0" and
                  all(not r[k] for k in ("solved","usd","usd_basis","patch","finished")),ctx+" unconfirmed")
            continue
        check(r["feedback_received"]=="1" and r["usd"]==pair["usd"] and r["usd_basis"]==pair["cost_basis"]
              and r["solved"]==pair["solved"] and r["patch"]==pair["patch"]
              and float(r["finished"])>=float(r["started"]),ctx+" feedback")
        prior.append(dict(effort=r["effort"],solved=int(r["solved"]),usd=float(r["usd"])))
        finish=float(r["finished"])


def controller(folder,pairs,timeline,offers,plain,selectors,totals):
    """Reconstruct each independent replay from its chosen fixed-arm observations."""
    modes=("aliases_fixed","aliases_ranked","aliases_cold","model_fixed","model_ranked","model_cold")
    matrix=unique(rows(folder,"awf_controller"),lambda r:(r["mode"],int(r["sequence"])),"AWF controller")
    check(set(totals)==set(modes) and set(matrix)=={(m,s) for m in modes for s in range(1,51)},
          "controller coverage")
    for m in modes:
        tests=0
        stats=Counter(n=50)
        for seq,h in enumerate(timeline,1):
            i=int(h["index"])
            r=matrix[m,seq]
            other=matrix["aliases_fixed",seq]
            rank=r["table_order"].split("|")
            expected=["medium","low","high"] if m.endswith("_fixed") else rank
            check(int(r["index"])==i and r["issue_sha256"]==plain[i,"issue","luna"]["text_sha256"] and
                  r["label"]==offers[i]["label"] and r["table_order"]==other["table_order"] and
                  rank[0]==offers[i]["strict"] and sorted(rank)==sorted(LEVELS) and
                  r["guard_order"].split("|")==expected and r["ordinary"]==expected[0] and
                  r["role"] in ("test","serve") and int(r["tests"])==tests and
                  re.fullmatch("[0-9a-f]{64}",r["receipt_sha256"]),m+" candidate order")
            chosen=r["effort"]
            if m.endswith("_fixed"):
                ref="aliased" if m.startswith("aliases") else "same_model"
                check(all(r[k]==selectors[seq][ref+suffix] for k,suffix in
                          (("effort",""),("role","_role"),("reason","_reason"))),m+" selector reference")
            check(chosen in LEVELS and all(r[k]==pairs[chosen,i][k] for k in ("nano","solved")),
                  m+" history feedback")
            tests+=int(r["role"]=="test")
            stats.update({chosen:1,"solved":int(r["solved"]),"nano":int(r["nano"]),
                          "from_reference":int(other["effort"]!=chosen),"from_table":int(rank[0]!=chosen)})
        stats["tests"]=tests
        check(tests<=20 and set(totals[m])==set(LEVELS)|{"n","tests","solved","nano","from_reference","from_table"}
              and all(stats[k]==v for k,v in totals[m].items()),m+" replay statistics")


def evidence(folder, groups, pairs, details):
    """Bind the published cross-checks for all five projects back to their requests."""
    openings = unique(rows(folder,"vllm_routes"), lambda r:int(r["index"]), "vllm_routes")
    check(set(openings)==set(range(50)), "Vela coverage")
    for i, v in openings.items():
        for arm in ("mom","task","table"):
            first = groups[arm,i][0]
            check(v["opening_sha256"]==first["opening_sha256"] and v[arm+"_effort"]==first["effort"],
                  f"{arm}[{i}] Vela opening")
    timeline = list(rows(folder,"workflow"))
    check(len(timeline)==50 and {int(r["index"]) for r in timeline}==set(range(50)), "workflow coverage")
    check_workflow(timeline,groups,pairs)
    awf=unique(rows(folder,"awf_models"),lambda r:int(r["sequence"]),"awf_models")
    offers=unique((r for r in rows(folder,"offers") if r["origin"]=="table"),lambda r:int(r["index"]),"offers")
    plain=unique(rows(folder,"awf_labels"),lambda r:(int(r["index"]),r["input"],r["pool"]),"awf_labels")
    check(set(awf)==set(range(1,51)) and set(offers)==set(range(50)) and
          set(plain)=={(i,t,p) for i in range(50) for t in ("issue","full") for p in ("luna","projected")},
          "gh-aw default input coverage")
    controller(folder,pairs,timeline,offers,plain,awf,details["awf_controller"])
    for pos,h in enumerate(timeline,1):
        i=int(h["index"])
        check(int(awf[pos]["index"])==i, "gh-aw arrival order")
        for label in ("aliased","same_model"):
            arm=awf[pos][label]
            check(arm in LEVELS and awf[pos][label+"_role"] in ("serve","test") and
                  all(awf[pos][label+"_"+k]==pairs[arm,i][k] for k in ("solved","nano")),
                  f"gh-aw #{i} historical cell")
    for (i,t,pool),x in plain.items():
        first=groups["table",i][0]
        original=offers[i]
        check(first["opening_sha256"]==x["opening_sha256"]==original["opening_sha256"] and
              (t!="full" or x["text_sha256"]==first["opening_sha256"]) and
              original["actual"]==first["effort"] and x["with_difficulty"]==original["label"] and
              x["native_label"].endswith("/unknown") and x["native"] in LEVELS and
              x["native_pair"].endswith(":"+x["native"]) and
              x["prior"]==original["strict" if pool=="luna" else "actual"] and
              int(x["changed"])==int(x["prior"]!=x["native"]),f"gh-aw #{i} default offers")
    direct_windows(folder,groups,details)
    checks = [
        ("stage_observations", ("stage",), "request_id", "effort"),
        ("lite_transport", ("alias","complexity"), "request_id", "effort"),
        ("same_state", ("dual","saving"), "id", None),
        ("decision_check", JEV, "request_id", None),
        ("direct_contrast", ("classifier",), "request_id", "summary"),
        ("native_inputs", ("complexity","dual","saving"), "request_id", "summary"),
    ]
    for name, arms, field, selected in checks:
        src = unique(rows(folder,name),lambda r:r[field],name)
        targets = {r["request_id"]:r for (a,_),records in groups.items() if a in arms for r in records
                   if (name=="lite_transport" or r["kind"]!="retry") and (name!="native_inputs" or r["kind"]=="opening")}
        check(src.keys()==targets.keys(), name+" coverage")
        for key, r in targets.items():
            other = src[key]
            check(other["index"]==r["index"] and other.get("arm",r["arm"])==r["arm"], f"{name} {key} task")
            label = r["arm"] if name=="same_state" else selected
            if label:
                check(other[label]==r["effort"], f"{name} {key} target")
            if name in ("direct_contrast", "native_inputs"):
                limit = int(other["native_longest" if name=="direct_contrast" else "max_tokens"])
                check((limit<=4096)==bool(other["native"])==bool(int(other["eligible"])) and
                      other["summary_hash"]==r["judge_input"], f"{name} {key} native input")


def native_choice(arm, scores, key):
    """Reconstruct selected levels from exported probabilities without inference."""
    def best(name, labels):
        p = scores[name]
        check(set(p)==set(labels) and all(type(x) in (int,float) and 0<=x<=1 for x in p.values())
              and abs(sum(p.values())-1)<1e-5, key+" probabilities")
        choice = max(p, key=p.get)
        # Model confidences are normalized top-one margins over the uniform distribution.
        uniform = 1/len(labels)
        confidence = (p[choice]/sum(p.values())-uniform)/(1-uniform)
        return choice, int(confidence*10000+.5)>=5000
    if arm=="classifier":
        check(set(scores)=={"route"},key+" Switchyard options")
        return {"native":best("route",LEVELS)[0]}
    if arm=="complexity":
        mapping = dict(SIMPLE="low", MEDIUM="medium", COMPLEX="high", REASONING="high")
        check(set(scores)=={"tier"},key+" LiteLLM options")
        tier,_ = best("tier",mapping)
        return dict(native=mapping[tier], native_tier=tier, accepted="", gate="")
    check(arm in ("dual","saving") and set(scores)=={"tier","thinking"},key+" CodeWhale options")
    tier,accepted = best("tier",("fast","strong"))
    thought,used = best("thinking",("off","high","max"))
    gated = accepted and arm=="saving" and tier=="strong" and int(scores["tier"]["strong"]*10000+.5)<7500
    chosen = ("fast" if gated else tier) if accepted else ("fast" if arm=="saving" else "strong")
    thinking = thought if accepted and used else "high"
    new = ("medium" if thinking=="max" else "low") if chosen=="fast" else ("medium" if thinking=="off" else "high")
    return dict(native=new, native_tier=tier, accepted=str(int(accepted)),gate=str(int(gated)))


def native_scores(folder, groups, details):
    direct = list(rows(folder,"direct_contrast"))
    users = unique(rows(folder,"native_inputs"),episode,"native turns")
    prior = {s["request_id"]:s for (a,_),g in groups.items() if a in JEV for s in g}
    headers = unique((r for r in rows(folder,"openings") if r["arm"] in JEV),episode,"native headers")
    controls = defaultdict(list)
    for r in direct+list(users.values()):
        key = r["request_id"]
        step = prior[key]
        arm = step["arm"]
        heading = headers[episode(step)]
        if arm=="classifier":
            if int(r["replicated_summary"]):
                check(r["kind"]=="opening",key+" summary control")
                controls[arm].append(heading["node"])
            check(r["step"]==step["step"] and r["kind"]==step["kind"],key+" DirectClassifier prefix")
            if r["eligible"]=="0":
                check(not any(r[x] for x in ("native","delta","different","native_compute_ms","native_processed",
                    "low_p","medium_p","high_p")),key+" overlength selection")
                continue
            scores = {"route":{k:float(r[k+"_p"]) for k in LEVELS}}
        else:
            src = users["dual" if arm=="saving" else arm,int(step["index"])]
            if int(r["control"]):
                controls[arm].append(heading["node"])
            check(r["source_id"]==src["request_id"] and r["trace"]==heading["trace_sha256"] and
                  r["opening"]==step["opening_sha256"] and r["question_hash"]==step["judge_question"] and
                  all(r[x]==src[x] for x in ("native_hash","native_scores","max_tokens","summary_hash","opening"))
                  and (not r["compute_ms"] if arm=="saving" else float(r["compute_ms"])>0),
                  key+" original user input binding")
            scores = json.loads(r["native_scores"])
        choice = native_choice(arm,scores,key)
        delta = LEVELS.index(choice["native"])-LEVELS.index(step["effort"])
        check(all(r[k]==v for k,v in choice.items()) and int(r["delta"])==delta and
              int(r["different"])==int(bool(delta)),key+" native level")
    check(set(controls)=={"classifier","dual","complexity"} and all(
          sorted(v)==["0","1","2","4"] for v in controls.values()), "native replay controls")
    for label, values in details["direct_stats"]["comparison"].items():
        subset = [r for r in direct if label=="all" or r["kind"]==label]
        valid = [r for r in subset if int(r["eligible"])]
        check(values==dict(n=len(subset),scored=len(valid),over=len(subset)-len(valid),
              changed=sum(int(r["different"]) for r in valid),higher=sum(int(r["delta"])>0 for r in valid),
              lower=sum(int(r["delta"])<0 for r in valid),over_http=sum(not int(r["http_fits"]) for r in valid),
              over_model_only=sum(not int(r["eligible"]) and int(r["http_fits"]) for r in subset),
              controls=sum(int(r["replicated_summary"]) for r in subset),
              summary=dict(Counter(r["summary"] for r in valid)),native=dict(Counter(r["native"] for r in valid))),
              "DirectClassifier summary "+label)
    for arm in ("dual","saving","complexity"):
        subset = [r for (a,_),r in users.items() if arm==a]
        check(details["native_inputs"][arm]==dict(n=len(subset),scored=len(subset),
              changed=sum(int(r["different"]) for r in subset),higher=sum(int(r["delta"])>0 for r in subset),
              matched_multi=sum(int(r["matched_levels"] or 0)>1 for r in subset),
              levels=dict(Counter(r["native"] for r in subset)),
              **{k:sum(int(r[k] or 0) for r in subset) for k in ("calls","same_as_opening","outer_changes",
                 "retry","skipped","matched","matched_changes","accepted","gate","control","cutoff")}),
              arm+" native summary")


def native_transport_row(item, source, trace, repeats):
    key = item["request_id"]
    arm = source.get("arm","classifier")
    direct = arm=="classifier"
    check(item["arm"]==arm and item["index"]==source["index"] and
          item["step"]==source.get("step","1") and item["trace_sha256"]==trace and
          item["source_id"]==source.get("source_id",key) and item["state_sha256"]==source["native_hash"]
          and item["question_sha256"]==source["question" if direct else "question_hash"]
          and item["prior_http_fits"]==source.get("http_fits","")
          and item["model"]=="Qwen/Qwen3.5-2B" and re.fullmatch("[a-f0-9]{64}",item["request_sha256"]),
          key+" native HTTP binding")
    amount = int(item["logical"])
    longest = int(source["native_longest" if direct else "max_tokens"])
    check(0<longest<=amount<=longest*(3 if direct else 4 if arm=="complexity" else 5)
          and (not direct or item["logical"]==source["native_logical"])
          and item["formal"]==source["summary"] and item["local"]==item["http"]==source["native"]
          and item["input_changed"]==source["different"] and item["http_changed"]==item["answer_changes"]=="0"
          and all(0<=float(item[k])<1e-5 for k in ("max_p","max_conf"))
          and item["cw_valid"]==("1" if arm in ("dual","saving") else "")
          and int(item["continuations"])==repeats, key+" native HTTP behavior")


def native_http(folder):
    raw = (folder/"native_http.csv").read_bytes().replace(b"\r\n",b"\n")
    check(sha256(raw).hexdigest()=="499beeaf6b2a53b83e3a546fa34c729772be6ab08be11535f50962b4919cc194",
          "changed native HTTP evidence")
    actual = unique(rows(folder,"native_http"),lambda r:r["request_id"],"native HTTP")
    source = unique((r for t in ("direct_contrast","native_inputs") for r in rows(folder,t)
                     if r["eligible"]=="1"),lambda r:r["request_id"],"native input")
    check(source.keys()==actual.keys(),"native HTTP coverage")
    traces = unique(rows(folder,"direct_inputs"),lambda r:r["request_id"],"native traces")
    repeats = Counter(r["source_id"] for r in rows(folder,"lite_sessions") if r["turn"]=="user_turn_continuation")
    check(repeats.keys()<=source.keys(),"native HTTP unknown continuation")
    for key,item in actual.items():
        row = source[key]
        trace = row["trace"] if "trace" in row else traces[key]["trace_sha256"]
        native_transport_row(item,row,trace,repeats[key])
        if item["arm"]=="saving":
            other = actual[item["source_id"]]
            check(other["arm"]=="dual" and all(other[k]==item[k] for k in
                ("index","state_sha256","question_sha256","request_sha256","logical","max_p","max_conf")),
                key+" different CodeWhale HTTP input")


def check_dispatch(folder, groups, details):
    src = {r["request_id"]:r for (a,_),group in groups.items() if a in ("dual","saving")
           for r in group if r["kind"]!="retry"}
    table = unique(rows(folder,"same_state"),lambda r:r["id"],"CodeWhale dispatch")
    check(src.keys()==table.keys(), "dispatch coverage")
    mapping = {"fast":{"off":"low","high":"low","max":"medium"},
               "strong":{"off":"medium","high":"high","max":"high"}}
    counts = Counter(n=0,accepted=0,fallback=0,qualified=0,used=0,gate=0)
    for key, step in src.items():
        r = table[key]
        reply = json.loads(step["judge_answers"])
        tier = reply["tier"]
        thought = reply["thinking"]
        conf = int(tier["confidence"]*10000+.5)
        strong = int(tier["probabilities"]["strong"]*10000+.5)
        qualified = int(thought["confidence"]*10000+.5)>=5000 and not thought.get("abstained",False)
        accepted = conf>=5000 and not tier.get("abstained",False)
        gate = accepted and tier["choice"]=="strong" and strong<7500
        used = qualified and accepted
        dual = tier["choice"] if accepted else "strong"
        saving = "fast" if gate or not accepted else dual
        effort = thought["choice"] if used else "high"
        expected = {"tier":tier["choice"],"confidence_bp":str(conf),"strong_bp":str(strong),
                    "accepted":str(int(accepted)),"gate":str(int(gate)),"qualified":str(int(qualified)),
                    "used":str(int(used)),"native_reason":"accepted" if accepted else "fallback",
                    "native_dual":dual,"native_saving":saving,"native_thinking":effort,
                    "dual":mapping[dual][effort],"saving":mapping[saving][effort],
                    "difference":"gate" if gate else "no_change" if accepted else "fallback"}
        check(all(r[k]==v for k,v in expected.items()) and
              r["native_"+step["arm"]]==step["effective_tier"] and r["native_thinking"]==step["effective_thinking"]
              and step["thinking_accepted"]==str(used) and r[step["arm"]]==step["effort"],"dispatch "+key)
        counts.update(n=1,accepted=int(accepted),fallback=int(not accepted),qualified=int(qualified),
                      used=int(used),gate=int(gate))
    check(details["dispatcher"]==dict(counts), "dispatch totals")


def judge_clock(folder, groups, details, summary):
    pieces = defaultdict(Counter)
    stats = details["judge_time"]
    for (arm, i), series in groups.items():
        if arm not in JEV:
            continue
        for r in series:
            if r["kind"]=="retry":
                check(not r["judge_input"] and not r["judge_compute_ms"] and not r["queue_ms"],
                      "retry unexpectedly classified")
                continue
            tag = "opening" if r["kind"]=="opening" else "switch" if int(r["change"]) else "hold"
            c, q = [Decimal(r[k])*1000 for k in ("judge_compute_ms","queue_ms")]
            total = int(r["latency_us"])
            check(c==int(c) and q==int(q) and min(c,q,total-c-q)>=0, r["request_id"]+" classifier time")
            split = dict(n=1, total_us=total, compute_us=int(c), queue_us=int(q), other_us=int(total-c-q))
            for label in (arm,"all"):
                pieces[label,tag].update(split)
                peak = stats[label]["peak"]
                check(peak["other_us"]>=split["other_us"],"larger time residual")
                if peak["request_id"]==r["request_id"]:
                    check(peak==dict(arm=arm,index=i,step=int(r["step"]),attempt=int(r["attempt"]),
                                     request_id=r["request_id"],**split),"largest delay")
                    pieces[label,"peak"].update(n=1)
    published = unique(rows(folder,"judge_time"),lambda r:(r["arm"],r["phase"]),"timing records")
    check(set(published)=={k for k in pieces if k[1]!="peak"} and set(stats)==set(JEV)|{"all"},"timer coverage")
    for key,row in published.items():
        check(all(count==int(row[k]) for k,count in pieces[key].items()), str(key)+" timer")
    for arm,record in stats.items():
        all_times = Counter()
        for phase in ("opening","hold","switch"):
            all_times.update(pieces[arm,phase])
            check(pieces[arm,phase]["n"]==record[phase],arm+" phase counts")
        check(pieces[arm,"peak"]["n"]==1 and all(record[k]==v for k,v in all_times.items()) and
              record["tool_compute_us"]==record["compute_us"]-pieces[arm,"opening"]["compute_us"],
              arm+" classifier totals")
        if arm!="all":
            check(int(summary[arm]["judge_calls"])==record["n"] and
                  all(int(summary[arm][k])==record[k] for k in ("compute_us","queue_us")), arm+" service totals")


def component_totals(folder, pairs, details):
    rec = unique(rows(folder,"cost_components"), episode, "component invoice")
    check(pairs.keys()==rec.keys(), "component coverage")
    by_arm = defaultdict(Counter)
    for key, r in rec.items():
        p = pairs[key]
        fee = charge(p, "", str(key))
        expected = dict(ordinary=100*(fee["prompt"]-fee["hit"]-fee["write"]),
                        cache_read=10*fee["hit"], cache_write=125*(fee["write"]+fee["long"]),
                        other_output=500*(fee["output"]-fee["reasoning"]), reasoning=500*fee["reasoning"])
        check(all(int(r[k+"_nano"])==v for k,v in expected.items()) and
              int(r["known_nano"])==sum(expected.values())==fee["nano"] and r["cost_basis"]==p["cost_basis"],
              f"{key} component amounts")
        by_arm[key[0]].update(expected)
    check(details["components"]==dict(by_arm), "component group amounts")


def pin_effects(folder, groups, details):
    """Reconstruct all four paths without importing LiteLLM or internal audit helpers."""
    wire = unique((r for r in rows(folder,"lite_transport") if r["arm"]=="complexity"),
                  lambda r:r["request_id"],"LiteLLM wire")
    ids = unique(rows(folder,"lite_sessions"), lambda r:r["request_id"], "LiteLLM sessions")
    inputs = unique((r for r in rows(folder,"native_inputs") if r["arm"]=="complexity"),
                    lambda r:int(r["index"]), "LiteLLM opening")
    check(ids.keys()==wire.keys() and inputs.keys()=={i for a,i in groups if a=="complexity"},
          "LiteLLM pin coverage")
    modes = ("every","anonymous","turn","affinity")
    counts = dict.fromkeys(modes,0)
    changes = retries = 0
    for i, op in inputs.items():
        seq = groups["complexity",i]
        chain = []
        altered = 0
        for step in seq:
            k = step["request_id"]
            item = ids[k]
            original = wire[k]
            reason = "jev_classifier"
            paths = [reason]*4
            ctx = f"LiteLLM tier pins #{i} {k}"
            check(item["source_id"]==op["request_id"]==seq[0]["request_id"] and
                  item["formal"]==step["effort"] and item["native"]==op["native"] in LEVELS and
                  all(item[x]==original[x]==step[x] for x in ("index","step","session","attempt")) and
                  item["trace_sha256"]==original["trace_sha256"]==op["trace"] and
                  item["messages_sha256"]==original["messages_sha256"], ctx+" source")
            if step["kind"]=="retry":
                check(not item["native_hash"] and not item["question_hash"], ctx+" retry")
                retries += 1
                paths = ["format_retry"]*4
            else:
                check(item["native_hash"]==op["native_hash"] and
                      item["question_hash"]==op["question_hash"]==step["judge_question"], ctx+" input")
                chain.append(item["native_hash"])
                altered += int(item["native"]!=item["formal"])
                if step["kind"]!="opening":
                    paths[2:] = ["user_turn_continuation","session_affinity_pin"]
            check([item[m] for m in modes]==paths, ctx+" cause")
            for m in modes:
                counts[m] += int(item[m]==reason)
        check(sha256(json.dumps(chain,separators=(",",":")).encode()).hexdigest()==op["state_chain"] and
              int(op["matched_changes"])==altered and int(op["matched_levels"])==1 and
              len(chain)==int(op["calls"])==int(op["same_as_opening"])==int(op["matched"]) and
              int(op["retry"])==len(seq)-len(chain), ctx+" input sequence")
        changes += altered
    check(details["lite_sessions"]==dict(requests=len(ids),tasks=len(inputs),changes=changes,retries=retries,
          **counts), "LiteLLM session totals")


def session_effects(folder,groups,details):
    for name,pin in (("session_probe","23c006c440f41ab5e968d203efadeed9bb553319b911ae0a997b18b26625fb6b"),
                     ("session_signals","67e80dd2ecb72632bd19c485395825d9a70d35050d7575f235885626163f68d9")):
        data=(folder/(name+".csv")).read_bytes().replace(b"\r\n",b"\n")
        check(sha256(data).hexdigest()==pin,name+" changed")
    history=list(rows(folder.parent/"dynamic","steps"))
    alias=[r for (a,_),rs in groups.items() if a=="alias" for r in rs]
    index=unique(history+alias,lambda r:r["request_id"],"vLLM source")
    obs=unique(rows(folder,"session_probe"),lambda r:r["request_id"],"session probe")
    tools=unique(rows(folder,"session_signals"),lambda r:(r["request_id"],int(r["tool_index"])),"tool attribution")
    headers=unique(rows(folder,"openings"),episode,"openings")
    modes=("value_margin","prior","no_pace","tariff","joint")
    check(obs.keys()==index.keys(),"session probe coverage")
    for k,r in obs.items():
        step=index[k]
        head=headers[episode(r)]
        name=r["arm"]
        src="session_source" if name=="alias" else "input_sha256"
        check(all(step[z]==r[z] for z in ("arm","index","step","attempt")) and
              r["trace_sha256"]==head["trace_sha256"] and r["session"]==head["session"] and
              r["source_hash"]==step[src] and r["tools"]==step["tools" if name=="alias" else "calls"] and
              r["held"]==step["previous"] and r["actual"]==step["effort"],"session probe source "+k)
        active=name!="ladder" and r["kind"]=="tools"
        check(all((r[m] in LEVELS if active else r[m]=="") for m in modes) and
              bool(r["utility_sha256"])==active and bool(int(r["candidates"]))==active,
              "session alternate decision "+k)
    for (k,i),t in tools.items():
        check(episode(t)==episode(obs[k]) and 0<=i<int(obs[k]["tools"]) and
              t["accepted"]==(t["parsed"] if t["why"]=="accepted" else ""),"session tool "+k)
    check(set(details["session_probe"])=={"ladder","session","alias"},"session arms")
    for name,g in details["session_probe"].items():
        subset=[v for v in obs.values() if v["arm"]==name]
        batch=[v for v in subset if v["kind"]=="tools"]
        signals=[t for t in tools.values() if t["arm"]==name]
        check(len(subset)==g["n"] and len(batch)==g["batches"] and
              sum(int(v["valid_calls"])>0 for v in batch)==g["eligible"] and
              dict(Counter(t["why"] for t in signals))==g["admission"] and
              sum(int(t["code"])>=0 and bool(t["parsed"]) and (t["parsed"]=="pass")!=(t["code"]=="0")
                  for t in signals if t["code"])==g["conflicts"],"tool summary "+name)
        for key in ("tools","runners","parsed_pass","parsed_fail","accepted_pass","accepted_fail","candidates"):
            check(sum(int(v[key]) for v in batch)==g[key],"wrong count "+name+" "+key)
            if "_" in key:
                fld,label=key.split("_")
                check(sum(t[fld]==label for t in signals)==g[key],"wrong signals "+name+" "+key)
        check(set(g["effects"])==(set() if name=="ladder" else set(modes)),"session modes")
        for key,result in g["effects"].items():
            changes=[v for v in batch if v[key]!=v["actual"]]
            check(result==dict(changed=len(changes),tasks=len({v["index"] for v in changes}),
                               higher=sum(LEVELS.index(v[key])>LEVELS.index(v["actual"]) for v in changes)),
                  "policy sensitivity "+name+" "+key)


def direct_windows(folder,groups,details):
    raw=(folder/"direct_inputs.csv").read_bytes().replace(b"\r\n",b"\n")
    check(sha256(raw).hexdigest()=="7449716cbf59348e231bdbe0be95b816bd0b8a9e69944879426d077fc624a0ca",
          "changed DirectClassifier windows")
    records=unique(rows(folder,"direct_inputs"),lambda r:r["request_id"],"direct_inputs")
    scores=unique(rows(folder,"direct_contrast"),lambda r:r["request_id"],"direct_contrast")
    traces=unique(rows(folder,"replay"),lambda r:r["session"],"replay")
    targets={s["request_id"]:s for (a,_),steps in groups.items() if a=="classifier"
             for s in steps if s["kind"]!="retry"}
    check(records.keys()==scores.keys()==targets.keys(),"direct window coverage")
    totals=Counter(n=len(records))
    tasks=set()
    for key,w in records.items():
        s=targets[key]
        c=scores[key]
        t=traces[s["session"]]
        check(all(w[k]==s[k] for k in ("index","step","attempt","session","opening_sha256","kind"))
              and w["trace_sha256"]==t["trace_sha256"] and w["node"]==t["node"]
              and w["question_hash"]==s["judge_question"]==c["question"] and
              w["summary_hash"]==s["judge_input"]==c["summary_hash"] and
              w["native_hash"]==c["native_hash"] and w["native_fits"]==c["http_fits"] and
              w["latest_tools"]==s["tools"],"direct task binding "+key)
        avail,kept,dropped,extra=(int(w[x]) for x in ("available","retained","dropped","extended"))
        check(kept==int(w["native_messages"])==avail-dropped==min(11,avail)+extra and
              0<=int(w["latest_tools"])<=int(w["retained_tools"])<=int(w["available_tools"])<avail,
              "direct window size "+key)
        if dropped:tasks.add(w["index"])
        totals.update(dropped=int(dropped>0),extended=int(extra>0),overlap=int(bool(dropped and extra)))
        for label,value in (("max_extra",extra),("max_available",avail),("max_window",kept)):
            totals[label]=max(totals[label],value)
    totals["affected"]=len(tasks)
    check(dict(totals)==details["direct_stats"]["windows"],"direct window summary")


def systemone(folder,groups,details):
    """Tie the two distinct HTTP contracts to the same archived decisions."""
    for name,pin in (
        ("cw_native/contract_requests","e90cb5c9fecade0bd429eb3f424cddf6e48e1dc48cad98ac54294948263f0771"),
        ("systemone","1e2656b73662d0dc9d26f9e8eec814edfb199d4cc80fc9eb296524fa193fdad1"),
    ):
        raw=(folder/(name+".csv")).read_bytes().replace(b"\r\n",b"\n")
        check(sha256(raw).hexdigest()==pin, name+" changed")
    traces=unique(rows(folder,"replay"),lambda r:r["session"],"replay")
    controls=unique(rows(folder,"cw_native/contract_requests"),lambda r:r["request_id"],"CodeWhale contract")
    fresh=unique(rows(folder,"systemone"),lambda r:r["request_id"],"System One")
    steps={r["request_id"]:r for (arm,_),events in groups.items() if arm in JEV for r in events}
    cw=("dual","saving")
    check(set(controls)=={k for k,v in steps.items() if v["arm"] in cw},"CodeWhale contract coverage")
    check(set(fresh)=={k for k,v in steps.items() if v["kind"]!="retry"},"System One coverage")
    totals={a:dict(n=0,different=0,answers=0,max_probability=0,max_confidence=0,logical=0) for a in JEV}
    for key,r in steps.items():
        trace=traces[r["session"]]
        ctx="System One "+r["arm"]+"["+r["index"]+"] "+key
        check(episode(trace)==episode(r),ctx+" source")
        if key in controls:
            c=controls[key]
            check(c["trace_sha256"]==trace["trace_sha256"] and c["kind"]==r["kind"] and
                  c["tool_calls"]==r["tools"] and c["input_sha256"]==r["input_sha256"] and
                  c["summary_sha256"]==r["state_sha256"] and c["state_sha256"]==r["judge_input"] and
                  c["question_sha256"]==r["judge_question"],ctx+" local input")
            verdict=tuple(c[v] for v in ("native_request","local_request","answer_pair","judge_response"))
            check(verdict==( ("",)*4 if r["kind"]=="retry" else
                  ("valid","incompatible","valid","missing_model_usage")),ctx+" local contract")
        if r["kind"]=="retry":
            check(not r["judge_answers"],ctx+" duplicate judgement")
            continue
        f=fresh[key]
        check(all(f[k]==r[k] for k in ("arm","session","step","attempt","index")) and
              f["node"]==trace["node"] and f["trace_sha256"]==trace["trace_sha256"] and
              f["state_sha256"]==r["judge_input"] and f["question_sha256"]==r["judge_question"] and
              f["actual"]==r["effort"] and f["native"] in LEVELS and
              f["cw_valid"]==("1" if key in controls else "") and
              f["model"]=="Qwen/Qwen3.5-2B" and f["input_tokens"]==r["logical"] and
              f["output_tokens"]=="0",ctx+" HTTP contract")
        a=json.loads(r["judge_answers"])
        b=json.loads(f["native_answers"])
        for response, field in ((a,"actual"),(b,"native")):
            scores={k:v["probabilities"] for k,v in response.items()}
            choice=native_choice(r["arm"],scores,key)
            check(choice["native"]==f[field] and all(
                  v["choice"]==max(scores[k],key=scores[k].get) and
                  abs(v["confidence"]-(max(scores[k].values())/sum(scores[k].values())*len(scores[k])-1)
                      /(len(scores[k])-1))<1e-6 for k,v in response.items()), ctx+" recalculated decision")
        check(a.keys()==b.keys() and all(v["probabilities"].keys()==b[k]["probabilities"].keys()
                                         for k,v in a.items()),ctx+" options")
        dp=max(abs(p-b[k]["probabilities"][label]) for k,v in a.items() for label,p in v["probabilities"].items())
        dc=max(abs(v["confidence"]-b[k]["confidence"]) for k,v in a.items())
        changed=sum(v["choice"]!=b[k]["choice"] for k,v in a.items())
        diff=int(f["actual"]!=f["native"])
        check(changed==int(f["answer_changes"]) and diff==int(f["different"]) and
              dp==float(f["probability_gap"]) and dc==float(f["confidence_gap"]),ctx+" deltas")
        item=totals[r["arm"]]
        item["n"]+=1
        item["logical"]+=int(r["logical"])
        item["different"]+=diff
        item["answers"]+=changed
        item["max_probability"]=max(item["max_probability"],dp)
        item["max_confidence"]=max(item["max_confidence"],dc)
    check(totals==details["systemone"],"System One totals")


def matches(pairs, arm, indices, record, targets, context):
    check(list(map(int,record["indices"].split("|")))==indices and int(record["n"])==len(indices),
          context+" different task set")
    check(all(pairs[arm,i]["unpriced"]=="0" for i in indices),context+" unknown amount")
    for k in ("nano","solved","prompt","hit","output","reasoning","calls"):
        check(sum(int(pairs[arm,i][k]) for i in indices)==int(record[k]),context+" "+k)
    check(money(record["nano"])==record["usd"],context+" USD")
    for b in ("session","medium"):
        if b not in targets:
            check(all(record[b+"_"+k]=="" for k in ("wins","losses","saved_pct")),context+" extra control")
            continue
        votes=Counter(int(pairs[arm,i]["solved"])-int(pairs[b,i]["solved"]) for i in indices)
        baseline=sum(int(pairs[b,i]["nano"]) for i in indices)
        check(int(record[b+"_wins"])==votes[1] and int(record[b+"_losses"])==votes[-1]
              and abs(float(record[b+"_saved_pct"])-100*(1-int(record["nano"])/baseline))<=0.000051,
              context+" "+b+" contrast")


def ungraded_indices(pairs):
    return {i for (_,i),p in pairs.items() if p.get("verification")=="verifier_timeout"}


def terminal_selection(decision, last):
    fields={"sequence","index","role","incumbent_before","incumbent_after","effort",
            "reason","tests_used_before","started","prior_hash"}
    check(set(decision)==fields and all(str(decision[k])==last[k] for k in fields),
          "closing selector differs from the unconfirmed workflow record")


def check_verify_time(arm, summary, pairs, missing):
    if arm in HISTORY:
        check(not summary["verify_s"] and not summary["verify_s_known"],arm+" historical verifier duration")
        return
    times=[p["verify_s"] for (a,i),p in pairs.items() if a==arm and p["verification"]=="official"]
    known=Decimal(summary["verify_s_known"])
    check(len(times)==50-missing and all(t and Decimal(t)>=0 for t in times) and
          abs(sum(map(Decimal,times))-known)<=Decimal("0.000501") and
          summary["verify_s"]==("" if missing else summary["verify_s_known"]),arm+" verifier durations")


def verdicts(folder,groups,pairs,summary,details):
    pending={k for k,p in pairs.items() if p["verification"]=="verifier_timeout"}
    check(details["graded"]==550-len(pending) and details["verifier_timeouts"]==len(pending)
          and details["feedback_received"]==50-len(pending),"verdict counts")
    for a,v in summary.items():
        n=sum(k[0]==a for k in pending)
        check_verify_time(a,v,pairs,n)
        check(int(v["graded"])==50-n and int(v["verifier_timeouts"])==n and
              int(v["solved_upper"])==int(v["solved"])+n,a+" grade bounds")
    if not pending:
        check(TIMEOUT_PIN is None and not (folder/"timeout20.json").exists(),"timeout evidence suppressed")
        return
    check(pending=={("adaptive",20)},"unexpected ungraded submission")
    key="adaptive",20
    p=pairs[key]
    doc=json.loads((folder/"timeout20.json").read_bytes())
    terminal_selection(doc["selection"],list(rows(folder,"workflow"))[-1])
    replay=unique(rows(folder,"replay"),episode,"replay")[key]
    stamp=sha256(json.dumps(doc,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    check(stamp==TIMEOUT_PIN and doc["reason"]=="verifier_timeout" and doc["limit_s"]==3000 and
          doc["node"]==int(p["node"])==2 and (doc["arm"],doc["index"])==key and
          doc["session"]==p["session"] and doc["feedback_received"] is False and
          doc["files"]["model.patch"]==p["patch"] and doc["submission_digest"]==replay["evidence"] and
          doc["files"]["traj.json"]==replay["trace_sha256"] and doc["main_nano"]==int(p["nano"]) and
          doc["request_ids"]==[r["request_id"] for r in groups[key]],"timeout evidence mismatch")


def compare_headers(folder,groups,pairs,details):
    headers=unique(rows(folder,"openings"),episode,"openings")
    replays=unique(rows(folder,"replay"),episode,"replay")
    check(headers.keys()==pairs.keys() and replays.keys()==groups.keys(),"opening coverage")
    for key in ("session","first_id","trace_sha256"):
        check(len({x[key] for x in headers.values()})==len(headers),"openings shared "+key)
    for key in ("system_sha256","settings_sha256"):
        check(len({x[key] for x in headers.values()})==1,"openings inconsistent "+key)
    pins=json.loads((folder.parent/"pins.json").read_bytes())
    cases=json.loads((folder.parent/"cases.json").read_bytes())
    scopes={"medium":("medium",),"session":("session",),"primary":("medium","session"),"all":HISTORY}
    off={scope:[] for scope in scopes}
    for i,case in enumerate(cases):
        template=headers[NEW[0],i]
        fingerprint=pins[case["image"].split(":")[1]].removeprefix("sha256:")
        for a in HISTORY+NEW:
            x=headers[a,i]
            ctx=f"opening {a}[{i}]"
            check(x["normalized_sha256"]==template["normalized_sha256"] and x["image_sha256"]==fingerprint,
                  ctx+" image or task content")
            same=x["opening_sha256"]==template["opening_sha256"]
            check(same==(x["kernel"]==template["kernel"]),ctx+" version attribution")
            if a in NEW:
                first=groups[a,i][0]
                rec=replays[a,i]
                check(same and x["opening_sha256"]==first["opening_sha256"] and x["first_id"]==first["request_id"]
                      and x["session"]==first["session"]==rec["session"] and x["node"]==rec["node"]==pairs[a,i]["node"]
                      and rec["trace_sha256"]==x["trace_sha256"],ctx+" ledger")
        for scope,base in scopes.items():
            if any(headers[b,i]["opening_sha256"]!=template["opening_sha256"] for b in base):
                off[scope].append(i)
    matched=unique(rows(folder,"matched"),lambda r:(r["scope"],r["arm"]),"matched")
    exported=unique(details["matched"],lambda r:(r["scope"],r["arm"]),"matched JSON")
    check(matched.keys()==exported.keys()=={(s,a) for s,b in scopes.items() for a in b+NEW},"matched scopes")
    for (s,a),v in matched.items():
        ids=sorted(set(range(50))-{17,18,27,32}-set(off[s])-ungraded_indices(pairs))
        check(details["openings"][s]==dict(n=len(ids),indices=ids,different=off[s]),s+" report scope")
        check({k:"" if t is None else str(t) for k,t in exported[s,a].items()}==v,s+" "+a+" report rows")
        matches(pairs,a,ids,v,scopes[s],s+" "+a)


def omissions(folder,pairs,details):
    table=unique(rows(folder,"sensitivity"),lambda r:r["arm"],"sensitivity")
    published=unique(details["sensitivity"],lambda r:r["arm"],"sensitivity JSON")
    check(table.keys()==published.keys()==set(NEW+HISTORY),"sensitivity coverage")
    masks={"":{18},"exclude_both_":{17,18},"priced_":{17,18,32},
           "clean_":{17,18,27,32},"common_":{17,18,27,32,39},
           "graded_":{17,18,27,32}|ungraded_indices(pairs)}
    for a,v in table.items():
        check({k:str(t) for k,t in published[a].items()}==v,a+" reported sensitivity")
        for base in ("medium","session"):
            definite=possible=uncertain=0
            for omitted in range(50):
                ix=set(range(50))-{omitted}
                def total(arm,key):
                    return sum(int(pairs[arm,i][key]) for i in ix)
                missing=total(a,"unpriced")
                uncertain+=int(missing>0)
                passes=total(a,"solved")>=total(base,"solved") and total(a,"nano")<total(base,"nano")
                possible+=passes
                definite+=passes and not missing
            check(int(v[base+"_count_at_least_as_many_and_cheaper"])==definite and
                  int(v[base+"_possible_count"])==possible and int(v["leave_one_unpriced"])==uncertain,
                  a+" leave-one-out bounds")
        for prefix,skip in masks.items():
            ids=sorted(set(range(50))-skip)
            ctx=a+" "+prefix
            check(int(v[prefix+"n"])==len(ids),ctx+" count")
            missing=sum(int(pairs[a,i]["unpriced"]) for i in ids)
            check(int(v[prefix+"unpriced"])==missing,ctx+" excluded charges")
            if len(skip)<=2:
                check(v[prefix+"cost_basis"]==("known_subtotal" if missing else "complete"),ctx+" basis")
            if len(skip)>2:
                check(v[prefix+"exclude"]=="|".join(map(str,sorted(skip))) and int(v[prefix+"unpriced"])==0 and
                      not any(int(pairs[a,i]["unpriced"]) for i in ids),ctx+" exclusions")
            for k in ("solved","nano","prompt","hit","output","reasoning","calls"):
                if prefix+k in v:
                    check(int(v[prefix+k])==sum(int(pairs[a,i][k]) for i in ids),ctx+" "+k)
            check(money(v[prefix+"nano"])==v[prefix+"usd"],ctx+" amount")
            for base in ("medium","session"):
                expected=100*(1-int(v[prefix+"nano"])/sum(int(pairs[base,i]["nano"]) for i in ids))
                check(abs(expected-float(v[base+"_"+prefix+"saved_pct"]))<=0.000051,ctx+" "+base)


def continued(folder,groups,pairs):
    proof=json.loads((folder/"continuation27.json").read_bytes())
    check({k for k,x in pairs.items() if x["continued_at"]}=={("task",27),("complexity",27)},"continuation coverage")
    for a,step in (("task",15),("complexity",1)):
        doc=proof["arms"][a]
        p=pairs[a,27]
        rec=groups[a,27][step-1]
        check(doc["arm"]==a and doc["step"]==int(rec["step"])==step and rec["attempt"]=="1" and
              doc["session"]==p["session"] and doc["key"]==p["continued_at"]==rec["request_id"] and
              rec["input_sha256"]==doc["request_input"] and rec["http_status"]=="200" and
              doc["requests"]==int(p["main_calls"]) and doc["nano"]==int(p["main_nano"]) and
              doc["elapsed_s"]==float(p["agent_s"]) and doc["final_files"]["model.patch"]==p["patch"] and
              round(doc["cost"]*1e9)==sum(int(x["nano"]) for x in groups[a,27][:step-1]),a+" continuation proof")


def check_reads(summary,totals,groups):
    main=defaultdict(Counter)
    for (arm,_),requests in groups.items():
        for r in requests:
            main[arm].update({k:int(r[k] or 0) for k in ("hit","prompt")})
    for arm,v in summary.items():
        for label,t in (("",totals[arm]),("main_",totals[arm] if arm in HISTORY else main[arm])):
            check(t["prompt"]>0 and int(v[label+"hit"])==t["hit"] and int(v[label+"prompt"])==t["prompt"]
                  and abs(float(v[label+"hit_pct"])-100*t["hit"]/t["prompt"])<=0.000501,
                  arm+" "+label+"cache read share")


def check_cache(folder,groups,details):
    scope=Counter()
    warm=defaultdict(lambda:defaultdict(list))
    zeros=set()
    profiles=defaultdict(Counter)
    gaps=defaultdict(Counter)
    for (arm,i),group in groups.items():
        for pos,r in enumerate(group):
            before=group[pos-1] if pos else None
            if not pos:turn="opening"
            elif r["kind"]=="retry":turn="retry"
            elif r["unpriced"]=="1":turn="unpriced"
            elif r["expired_idle_s"]:turn="expired"
            elif before["finish"] in ("length","content_filter"):turn="incomplete"
            else:turn="down" if int(r["delta"])<0 else "up" if int(r["delta"]) else "stay"
            ctx=arm+" "+str(i)+" "+r["request_id"]
            scope[turn]+=1
            check(r["cache_turn"]==turn,ctx+" cache class")
            if turn not in ("up","down","stay"):
                check(not r["cache_gap"] and not r["previous_prompt"],ctx+" ineligible cache comparison")
                continue
            hit=int(r["hit"])
            gap=int(before["prompt"])-hit
            check(int(r["cache_gap"])==gap and r["previous_prompt"]==before["prompt"],ctx+" cache gap")
            prior_cold=int(before["hit"])+int(before["write"])==0
            if turn=="stay" and hit==0:
                zeros.add((i,int(r["step"]),int(before["prompt"])))
            if not prior_cold:
                warm[arm,i]["stay" if turn=="stay" else "switch"].append((gap,hit,int(r["prompt"])))
            for a in (arm,"all"):
                profiles[a,turn].update(n=1,prompt=int(r["prompt"]),previous_prompt=int(before["prompt"]),
                   hit=hit,writes=int(r["write"]),zero=int(hit==0),positive=int(hit>0),
                   previous_no_cache=int(prior_cold),no_read_after_uncached=int(prior_cold and not hit))
                gaps[a,turn][gap]+=1
    check([list(z) for z in sorted(zeros)]==details["cache"]["zero_stay"],"zero cache reads")
    mixed=unique(rows(folder,"cache_within"),episode,"cache_within")
    matched=unique(details["cache"]["within"],episode,"warm JSON")
    check(mixed.keys()==matched.keys()=={k for k,v in warm.items() if len(v)==2},"within-trajectory coverage")
    for key,v in mixed.items():
        check({k:str(t) for k,t in matched[key].items()}==v,str(key)+" warm JSON")
        for mode,batch in warm[key].items():
            values=[x[0] for x in batch]
            expected=(len(batch),min(values),max(values),sum(values),sum(x[1] for x in batch),sum(x[2] for x in batch))
            check(tuple(int(v[mode+"_"+k]) for k in ("n","min","max","gap","hit","prompt"))==expected,
                  str(key)+" warm "+mode)
    table=unique(rows(folder,"cache_turns"),lambda r:(r["arm"],r["turn"]),"cache_turns")
    summary=unique(details["cache"]["directions"],lambda r:r["turn"],"cache summary")
    check(profiles.keys()==table.keys() and details["cache"]["counts"]==dict(scope)
          and summary.keys()=={d for a,d in profiles if a=="all"},"cache coverage")
    for key,count in profiles.items():
        hist=gaps[key]
        v=table[key]
        text="|".join(f"{k}={hist[k]}" for k in sorted(hist))
        check(all(int(v[k])==count[k] for k in count) and v["gap_counts"]==text
              and (int(v["gap_min"]),int(v["gap_max"]))==(min(hist),max(hist))
              and abs(float(v["hit_pct"])-100*count["hit"]/count["prompt"])<=0.000051,str(key)+" cache totals")
        if key[0]=="all":
            check({k:str(t) for k,t in summary[key[1]].items()}==v,str(key)+" cache summary")


def task_outcomes(folder,pairs,details):
    order=HISTORY+NEW
    table=unique(rows(folder,"outcomes"),lambda r:int(r["index"]),"outcomes")
    check(set(table)==set(range(50)),"task outcomes coverage")
    identical=[]
    unseen=[]
    shared=union=0
    for i,r in table.items():
        v={a:pairs[a,i]["official_solved"] for a in order}
        check(set(v.values())<={"0","1",""} and r["task"]==pairs["medium",i]["task"] and
              r["medium"]==v["medium"] and r["session"]==v["session"],f"outcomes {i} key")
        for label,status in (("passed","1"),("missed","0"),("ungraded","")):
            check(r[label]=="|".join(a for a in order if v[a]==status),f"outcomes {i} {label}")
        counts=Counter(v.values())
        check(int(r["confirmed"])==counts["1"] and int(r["graded"])==len(order)-counts[""],
              f"outcomes {i} counts")
        shared+=counts["1"]==len(order)
        union+=bool(counts["1"])
        if v["medium"]=="0":
            unseen.append(dict(index=i,passed=[a for a in order if v[a]=="1"],ungraded=[a for a in order if not v[a]]))
    for a in order:
        if a!="medium" and all(pairs[a,i]["official_solved"] and
                pairs[a,i]["official_solved"]==pairs["medium",i]["official_solved"] for i in table):
            identical.append(a)
    check(details["overlap"]==dict(tasks=len(table),groups=len(order),identical=identical,
          uncovered=sorted(unseen,key=lambda v:v["index"]),all_solved=shared,any_solved=union),"outcomes total")


def stage_transport(folder,groups,pairs,details):
    """Reconstruct each real libsy boundary independently from published requests."""
    import statistics
    table=unique(rows(folder,"stage_session"),lambda v:v["request_id"],"stage_session")
    traces=unique((r for r in rows(folder,"replay") if r["arm"]=="stage"),episode,"Stage traces")
    stages={k:batch for k,batch in groups.items() if k[0]=="stage"}
    check(stages.keys()==traces.keys() and table.keys()=={s["request_id"] for b in stages.values() for s in b},
          "Stage transport coverage")
    counts=Counter(cases=len(stages),requests=len(table),tools=0,retries=0,multiple=0)
    times={"full":[],"delta":[]}
    for k,batch in stages.items():
        total=length=0
        trace=traces[k]
        check(trace["node"]==pairs[k]["node"] and trace["session"]==pairs[k]["session"]
              and int(trace["calls"])==len(batch),f"Stage trace {k[1]}")
        for j,v in enumerate(batch):
            r=table[v["request_id"]]
            ctx=f"Stage transport {v['request_id']}"
            tools=int(v["tools"])
            active=int(v["kind"]!="retry")
            total+=active
            length=(length+tools+1 if j else 2)
            check(all(v[f]==r[f] for f in ("effort","reason","index","step","attempt","kind")) and
                  all(r[f]==trace[f] for f in ("session","trace_sha256","node")) and r["session"]==v["session"] and
                  re.fullmatch("[0-9a-f]{64}",r["decision_sha256"]) and int(r["tool_calls"])==tools and
                  r["first"]==("delta" if (k[1]+j)%2 else "full") and int(r["prefix_messages"])==length and
                  int(r["delta_drives"])==active and int(r["full_drives"])==active*total,ctx+" boundary")
            counts.update(tools=int(bool(tools)),retries=1-active,multiple=int(tools>1))
            for mode,observations in times.items():
                size=int(r[mode+"_bytes"])
                ns=int(r[mode+"_ns"])
                check(ns>0 and (size>0 if active else size==0),ctx+" timing")
                counts.update({mode+"_bytes":size,mode+"_drives":int(r[mode+"_drives"])})
                if tools:observations.append(ns)
    expected=dict(counts)
    for name,measurements in times.items():
        expected[name+"_tool_ms"]=round(statistics.median(measurements)/1e6,5)
    check(expected==details["stage_session"],"Stage transport totals")


def timings(folder,groups,details):
    table=unique(rows(folder,"streams"),lambda r:r["arm"],"streams")
    stats=unique(details["streams"],lambda r:r["arm"],"stream JSON")
    check(stats.keys()==table.keys()==set(NEW),"paired timing coverage")
    buckets=defaultdict(list)
    task={"first":[],"repeat":[]}
    for (a,i),batch in groups.items():
        used={}
        for pos,v in enumerate(batch):
            x,y,j=[int(v[k]) for k in ("replay_fresh_ns","replay_reused_ns","replay_frames")]
            active=v["reason"] not in ("task_hold","format_retry")
            check(min(x,y)>0 and j>=0 and (not j or active and a not in ("adaptive","alias","complexity")),
                  f"{a}[{i}] transport")
            if a!="adaptive" and active:buckets[a].append((x/1e6,y/1e6,j))
            if a=="task" and v["kind"]!="retry":
                key=(bool(pos),pos>0 and int(batch[pos-1]["prompt"])>=200000)
                fresh=key not in used
                source="first" if fresh else "repeat"
                lane=(v["vela_lane"],v["effort"])
                check(v["task_lookup"]==source and j==int(fresh) and used.setdefault(key,lane)==lane
                      and v["reason"]=="lane_"+lane[0], f"task[{i}] cached Go result")
                task[source].append(int(v["latency_us"])/1000)
            else:check(not v["task_lookup"],f"{a}[{i}] unexpected lookup")
    for source,times in task.items():
        q=details["task_lookups"][source]
        check(len(times)==q["n"]>0,"task input coverage")
        times.sort()
        for level in (50,95):
            pos=(len(times)-1)*level/100
            a=int(pos)
            expected=times[a]+(times[min(a+1,len(times)-1)]-times[a])*(pos-a)
            check(abs(expected-q[f"p{level}_ms"])<=0.000051,"task input timing")
    for r in rows(folder,"workflow"):
        values=[]
        for prefix in ("offline","reused"):
            samples=[int(r[f"{prefix}_ns_{k}"]) for k in (1,2,3)]
            med=sorted(samples)[1]/1e6
            check(min(samples)>0 and float(r[prefix+"_median_ms"])==med,"controller median")
            values.append(med)
        buckets["adaptive"].append((*values,1))
    for a,v in table.items():
        check({k:str(t) for k,t in stats[a].items()}==v,a+" stream report")
        data=buckets[a]
        check(len(data)==int(v["n"]) and sum(j for x,y,j in data)==int(v["frames"]) and
              sum(j>0 for x,y,j in data)==int(v["invoked"]) and
              sum(x>y for x,y,j in data)==int(v["faster"]),a+" timing counts")
        for column,prefix in enumerate(("fresh","reused")):
            vals=sorted(row[column] for row in data)
            for percent in (50,95):
                pos=(len(vals)-1)*percent/100
                lo=int(pos)
                q=vals[lo]+(pos-lo)*(vals[min(lo+1,len(vals)-1)]-vals[lo])
                check(abs(float(v[f"{prefix}_p{percent}_ms"])-q)<=0.000051,a+" timing quantile")


def frozen_tasks(raw):
    # The deployed copy was locked on Windows. Git stores exactly the same list with LF.
    git = raw.replace(b"\r\n",b"\n")
    cases = git.replace(b"\n",b"\r\n")
    check(raw in (git,cases) and sha256(cases).hexdigest()==TASK_DIGEST,"different case list")
    tasks = [x["id"] for x in json.loads(cases)]
    check(len(tasks)==len(set(tasks))==50,"task count")
    return tasks


def verify(folder=ROOT):
    tasks = frozen_tasks((folder.parent/"cases.json").read_bytes())
    base = unique(rows(folder.parent/"dynamic","pairs"),episode,"historical pairs")
    summary = unique(rows(folder,"summary"),lambda r:r["arm"],"summary")
    pairs = unique(rows(folder,"pairs"),episode,"pairs")
    check(set(summary)==set(HISTORY+NEW) and set(pairs)=={(a,i) for a in summary for i in range(50)},"17 x 50")
    groups = defaultdict(list)
    for r in rows(folder,"steps"):
        groups[episode(r)].append(r)
    check(set(groups)=={(a,i) for a in NEW for i in range(50)},"550 request sequences")
    seen = set()
    sessions = set()
    totals = defaultdict(Counter)
    for (arm, idx), p in pairs.items():
        ctx = f"{arm}[{idx}]"
        check(p["task"]==tasks[idx],ctx+" case order")
        if arm in NEW:
            check(re.fullmatch("[0-9a-f]{32}",p["session"]) and p["session"] not in sessions, ctx+" shared session")
            sessions.add(p["session"])
            check(p["verification"] in ("official","verifier_timeout") and p["verify_limit_s"]=="3000" and
                  (p["verification"]!="official" or p["solved"]==p["official_solved"]),ctx+" grade type")
            sequence(p, groups[arm,idx], seen)
        else:
            check(p["verification"]=="history" and p["solved"]==p["official_solved"],ctx+" grade type")
            before = base[arm,idx]
            check(all(p[k]==before[k] for k in (*BILL,"solved","calls","task")) and p["unpriced"]=="0",ctx+" history")
            charge(p,"",ctx)
        total = totals[arm]
        total.update({k:int(p[k]) for k in (*NAMES,"solved",*(MOVES if arm in NEW else ()))})
    for arm, row in summary.items():
        totals[arm]["n"] = 50
        compare_totals(totals[arm],row,(*NAMES,"solved","n",*(MOVES if arm in NEW else ())),arm)
        check(float(row["rate"])==2*totals[arm]["solved"],arm+" rate")
    comparisons(folder,pairs,len(tasks))
    total = sum((totals[a] for a in NEW), Counter())
    check(total["calls"]==len(seen),"receipt coverage")
    details = json.loads((folder/"details.json").read_bytes())
    check(details["final"] and details["task_count"]==550 and details["total_nano"]==total["nano"] and
          details["unpriced"]==total["unpriced"],"report totals")
    evidence(folder,groups,pairs,details)
    systemone(folder,groups,details)
    session_effects(folder,groups,details)
    pin_effects(folder,groups,details)
    component_totals(folder,pairs,details)
    judge_clock(folder,groups,details,summary)
    check_dispatch(folder,groups,details)
    native_scores(folder,groups,details)
    native_http(folder)
    verdicts(folder,groups,pairs,summary,details)
    compare_headers(folder,groups,pairs,details)
    omissions(folder,pairs,details)
    continued(folder,groups,pairs)
    check_reads(summary,totals,groups)
    check_cache(folder,groups,details)
    task_outcomes(folder,pairs,details)
    stage_transport(folder,groups,pairs,details)
    timings(folder,groups,details)
    print(f"17 x 50 tasks, {len(groups)} new episodes, {len(seen)} API requests, "
          f"{total['judge_calls']} local decisions, known USD {money(total['nano'])}, {total['unpriced']} unpriced")


if __name__=="__main__":
    verify()
