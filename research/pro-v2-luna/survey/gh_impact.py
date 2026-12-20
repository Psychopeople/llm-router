"""How much could the missing cost at adaptive selection 43 matter?

Change exactly one cost input to the original gh-aw JS. A changed action has
no paired outcome at that position, so never feed a later grade into that run.
"""
from hashlib import sha256
import json
from . import gh_runtime, readonly_timeout as timeout

POSITION = 42  # zero-based, confirmed by the lease in the authenticated trace


def require(ok, msg):
    if not ok:
        raise ValueError("adaptive fee replay: "+msg)


def fingerprint(obj):
    return sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def scenarios(sequence, events):
    before = {e["index"] for e in sequence[:POSITION]}
    costs = sorted(e["main"]["nano"] for e in events if e["arm"] == "adaptive" and
                   e["index"] in before and e["effort"] == "low" and not e["main"]["unpriced"])
    require(costs and costs[0] > 0, "no earlier complete low charges")
    missing = [e for e in events if e["arm"] == "adaptive" and e["main"]["unpriced"]]
    require(len(missing) == 1 and missing[0]["index"] == timeout.INDEX and
            missing[0]["key"] == timeout.FAILED, "unrecognized missing receipt")
    return [("recorded", 0), ("prior_low_lower_median", costs[(len(costs)-1)//2]),
            ("prior_low_max", costs[-1]), ("plus_005", 5_000_000), ("plus_010", 10_000_000),
            ("plus_025", 25_000_000), ("plus_100", 100_000_000), ("plus_3000", 3_000_000_000)]


def replay(sequence, events, *, final=False, choose=gh_runtime.decisions):
    if not final and len(sequence) <= POSITION+1:
        return []
    require(POSITION+1 < len(sequence) <= 50 and (not final or len(sequence)==50), "sequence length")
    entry = sequence[POSITION]
    require(entry["index"] == timeout.INDEX and entry["feedback"] == dict(effort="low",solved=0,
            usd=timeout.MAIN_NANO/1e9), "unexpected incident")
    prior = []
    for i, e in enumerate(sequence):
        require(e["sequence"] == i and fingerprint(prior) == e["prior_hash"], "prefix")
        if "feedback" not in e:
            # No selection after the terminal request consumes its feedback.
            require(i == len(sequence)-1, "missing intermediate verdict")
        else:
            prior.append(e["feedback"])
    active = scenarios(sequence, events)
    rows = []
    for i in range(POSITION+1,len(sequence)):
        event = sequence[i]
        inputs = []
        for _, extra in active:
            prefix = [dict(item) for item in prior[:i]]
            prefix[POSITION]["usd"] = (timeout.MAIN_NANO+extra)/1e9
            inputs.append(prefix)
        outcomes = choose(inputs)
        expected = event["decision"]
        require(outcomes[0] == expected and active[0] == ("recorded",0), "original choice")
        carry = []
        for (label,extra), data, result in zip(active,inputs,outcomes,strict=True):
            changed = result["effort"] != expected["effort"]
            rows.append(dict(scenario=label,extra_nano=extra,feedback_nano=timeout.MAIN_NANO+extra,
                sequence=i+1,index=event["index"],prior_hash=fingerprint(data),recorded=expected["effort"],
                predicted=result["effort"],role=result["role"],reason=result["reason"],
                choice_changed=int(changed),decision_hash=fingerprint(result)))
            if not changed:
                carry.append((label,extra))
        active = carry
    return rows


def summary(rows):
    out = {}
    for row in rows:
        item = out.setdefault(row["scenario"],dict(extra_nano=row["extra_nano"],checked=0,first_change=None))
        require(item["first_change"] is None, "continued after changed effort")
        item["checked"] += 1
        if row["choice_changed"]:
            item["first_change"] = row["sequence"]
    return out
