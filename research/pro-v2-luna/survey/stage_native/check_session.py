"""Exercise the *compiled* append-only transport against the frozen stage05 CLI."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess

if __package__:
    from .check import OPEN, READ, FAIL, WRITE, FATAL, RETRY, batch
else:
    from check import OPEN, READ, FAIL, WRITE, FATAL, RETRY, batch


def require(ok, message):
    if not ok:
        raise ValueError("compiled session test: "+message)


def exchanges(program, frames):
    raw = b"".join(json.dumps(f).encode()+b"\n" for f in frames)
    r = subprocess.run(program, input=raw, capture_output=True, check=True, timeout=30)
    require(b"hidden" not in r.stdout and b"private system" not in r.stdout,"leaked inputs")
    return [json.loads(v) for v in r.stdout.splitlines()]


def check(old, new):
    def frame(n, suffix):
        return dict(session="1"*32, sequence=n, append=suffix)
    tests = [
        [OPEN,batch(WRITE),[RETRY]+batch(FATAL),batch(READ),batch(READ)],
        [OPEN,batch(FATAL),batch(READ),batch(READ),batch(READ),batch(WRITE),batch(FATAL)],
        [OPEN,batch(FAIL,READ,FAIL),batch(WRITE),batch(READ),batch(READ),batch(FAIL)],
        [OPEN,batch(FATAL,READ,READ,READ),batch(("rg memory",1,""))],
    ]
    checked = 0
    for suffixes in tests:
        original = [sum(suffixes[:i+1],[]) for i in range(len(suffixes))]
        expected = exchanges([str(old),"stage"],original)
        live = exchanges([str(new)], [frame(i,m) for i,m in enumerate(suffixes)])
        require(len(live)==len(expected)==len(suffixes),"truncated response")
        for i,(actual, reference) in enumerate(zip(live,expected)):
            require(actual==dict(session="1"*32, drives=i+1, messages=len(original[i]),
                                 decision=reference),"decision, hold or diagnostics changed")
            checked += 1
    opening = frame(0,OPEN)
    following = frame(1,batch(READ,FATAL))
    duplicate = deepcopy(following)
    duplicate["append"][0]["tool_calls"][1]["id"] = "0"
    duplicate["append"][2]["tool_call_id"] = "0"
    broken = deepcopy(following)
    broken["append"][2]["tool_call_id"] = "unused"
    cases = [opening,dict(following,session="2"*32),dict(following,sequence=2),
             frame(1,[RETRY]),frame(1,batch(READ)[:-1]),frame(1,batch(READ)+batch(FATAL)),
             frame(1,batch(READ,FATAL)[:-1]),frame(1,[]),duplicate,broken]
    for invalid in cases:
        replies = exchanges([str(new)],[opening,invalid,following])
        require(len(replies)==2 and "decision" in replies[0] and set(replies[1])=={"error"},
                "invalid frame accepted or channel reused")
    require(len(exchanges([str(new)],[following,opening]))==1,"non-opening on fresh channel")
    return dict(decisions=checked,rejected=len(cases)+1,episodes=len(tests))


if __name__=="__main__":
    import sys
    print(check(*(Path(p).resolve() for p in sys.argv[1:])))
