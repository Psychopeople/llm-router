"""Validate the paired measurements against local raw transport receipts, fail closed."""
from collections import Counter
import json, sys
from pathlib import Path
root=Path(__file__).resolve().parent

def rows(name):
    return [json.loads(line) for line in (root/name).read_text().splitlines()]

def audit():
    calls=rows("local/usage.jsonl")
    outcomes=Counter(row.get("error","response") for row in calls)
    bykey={row["request"]:row for row in calls if "usage" in row}
    assert len(bykey)==outcomes["response"]
    pairs=Counter()
    used=set()
    accepted=[]
    cases=json.loads((root/"cases.json").read_bytes())
    for c in cases:
        task=c["issue"]
        episode=[]
        for arm in ["low","medium","high"]:
            path=root/"local"/"records"/task/(arm+".json")
            if not path.exists():continue
            r=json.loads(path.read_bytes())
            assert r["task"]==task and r["arm"]==arm and r["resolved"]==(r["outcome"]=="passed")
            amount=0
            for rid in r["ids"]:
                assert rid not in used
                used.add(rid)
                q=bykey[rid]
                assert (q["task"],q["session"],q["effort"],q["model"])==(task,r["session"],arm,"gpt-6-luna")
                u=q["usage"]
                amount+=100*u["prompt_tokens"]+500*u["completion_tokens"]
            assert amount==r["estimated_nano"]
            episode.append(r)
        if len(episode)==3:
            pairs[c["split"]]+=1
            accepted.extend(episode)
    print("Transport attempts",dict(outcomes),"audited complete triples",dict(pairs))
    return pairs,accepted

if __name__=="__main__":
    pairs,accepted=audit()
    if "--snapshot" in sys.argv:
        (root/"audited.json").write_text(json.dumps(accepted,indent=2)+"\n")
    elif pairs["profile"]!=100 or ("--test" in sys.argv and pairs["test"]!=50):
        sys.exit("Incomplete paired data. Do not publish aggregate results.")
