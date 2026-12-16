"""Retrospective only. No model, tool execution, verifier access or online decisions."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

from decision import Decisions
from evidence import batch,_commands,_argv

# Deliberately a broad text mention, including comments and heredoc text.
pattern=re.compile(r"(?<![\w.])(?:py\.?test|unittest|go\s+test|cargo\s+test|(?:npm|yarn|pnpm|npx)\s+(?:run\s+)?test|jest|vitest)(?![\w.])")
root=Path(".")
engine=Decisions("ladder",root)
engine.decide([dict(role="user")],{})
out={}


def measure(directory):
    def rows(name):
        return [json.loads(x) for x in (directory/(name+".jsonl")).read_bytes().splitlines()]
    messages=json.loads((directory/"traj.json").read_bytes())["messages"]
    anchors={m.get("extra",{}).get("calibration_id"):i for i,m in enumerate(messages) if m["role"]=="assistant"}
    choices=rows("choices")
    count=Counter()
    for i,x in enumerate(choices):
        if x["evidence"]["kind"]!="tools":
            continue
        previous=choices[i-1]["calibration_id"]
        a=anchors[previous]
        end=a+1
        while end<len(messages) and messages[end]["role"]=="tool":
            end+=1
        actual=batch(messages[a:end])
        commands=_commands(messages[a])
        raw=actual["calls"]
        assert len(raw)==len(x["tests"])
        actual.update({k:x["evidence"][k] for k in ("prompt","output","cached","micro")})
        b=json.dumps(actual,separators=(",",":")).encode()
        assert sha256(b).hexdigest()==x["input_sha256"],(directory,i)
        count["batches"]+=1
        above_low=choices[i-1]["effort"]!="low"
        clean=not any(c["issue"]=="error" for c in raw)
        count["above_low"]+=int(above_low)
        clean_pass="pass" in x["tests"] and clean
        count["clean_pass_low"]+=int(clean_pass and not above_low)
        count["clean_pass_higher"]+=int(clean_pass and above_low)
        excluded_pass=False
        for pos,c in enumerate(raw):
            count["calls"]+=1
            command=commands.get(messages[a+1+pos].get("tool_call_id"),"")
            count["eligible"]+=int(c["test_runner"])
            if pattern.search(command):
                count["mention"]+=1
                if not _argv(command):
                    count["compound_mention"]+=1
                    if c["issue"]=="missing":
                        count["compound_missing"]+=1
            if x["tests"][pos]:
                count["accepted"]+=1
            # Probe what a content-only policy would mark, never feed the result back.
            if not c["test_runner"] and c["issue"] in ("normal","error"):
                probe=dict(kind="tools",calls=[dict(c,test_runner=True)])
                engine.proc.stdin.write(json.dumps(probe).encode()+b"\n")
                engine.proc.stdin.flush()
                signal=json.loads(engine.proc.stdout.readline())["tests"][0]
                if signal:
                    count["excluded_"+signal]+=1
                    if not _argv(command):
                        count["compound_"+signal]+=1
                        excluded_pass|=signal=="pass"
        # A diagnostic upper bound at the observed decision boundary, not a policy replay.
        if excluded_pass and not clean_pass and clean:
            count["excluded_clean_higher" if above_low else "excluded_clean_low"]+=1
    return count


try:
    for done in root.glob("runs/*/*/done.json"):
        d=done.parent
        out.setdefault(d.parent.name,{})[d.name]=measure(d)
finally:
    engine.close()
print(json.dumps(out))
