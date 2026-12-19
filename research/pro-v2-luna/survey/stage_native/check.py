"""Exercise native libsy routing with local fixtures and a fake decision service."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess

OPEN = [{"role": "system", "content": "private system instructions"},
        {"role": "user", "content": "Fix the issue in the demo."}]
READ = ("cat ./file", 0, "MemoryError")
WRITE = ("sed -i 's/bug/fix/' src/file.py", 0, "")
FATAL = ("make", 1, "Cannot allocate memory")
FAIL = ("make", 1, "AssertionError: test failed at /tmp/2/file:12")
RETRY = dict(role="user", content="retry", extra={"interrupt_type": "FormatError"})


def batch(*items):
    calls, results = [], []
    for i, (command, code, output) in enumerate(items):
        fn = dict(name="bash", arguments=json.dumps(dict(command=command)))
        calls.append(dict(id=str(i), type="function", function=fn))
        results.append(dict(role="tool", tool_call_id=str(i), extra=dict(returncode=code, raw_output="hidden"),
                            content=json.dumps(dict(returncode=code, output=output))))
    return [dict(role="assistant", tool_calls=calls)] + results


def run(exe, mode, requests):
    lines = "".join(json.dumps(item) + "\n" for item in requests)
    r = subprocess.run([str(exe.resolve()), mode], input=lines, capture_output=True, text=True,
                       encoding="utf-8", timeout=30, check=True)
    return [json.loads(line) for line in r.stdout.splitlines()]


def check(exe):
    cases = [
        (OPEN, "medium", "dimensions"),
        (OPEN + batch(READ), "medium", "dimensions"),
        (OPEN + batch(WRITE), "low", "dimensions"),
        (OPEN + batch(FATAL), "high", "override"),
        (OPEN + batch(FAIL, READ, FAIL), "high", "override"),
        (OPEN + batch(WRITE) + [RETRY], "low", "format_retry"),
        (OPEN + batch(WRITE) + [RETRY] + batch(FATAL), "low", "efficient_hold"),
        (OPEN + batch(WRITE) + [RETRY] + batch(FATAL) + batch(READ), "low", "efficient_hold"),
        (OPEN + batch(WRITE) + [RETRY] + batch(FATAL) + batch(READ) * 2, "high", "override"),
        (OPEN + batch(FATAL, READ, READ, READ), "medium", "dimensions"),
        (OPEN + batch(FATAL) + batch(READ) * 3 + batch(WRITE), "medium", "pool_hold"),
        (OPEN + batch(FATAL) + batch(READ) * 3 + batch(WRITE) + batch(FATAL), "high", "override"),
        (OPEN + batch(("rg 'MemoryError' src", 1, "")), "medium", "fall_open"),
        (OPEN + batch(FAIL) * 1, "medium", "fall_open"),
        (OPEN + batch(READ) * 3 + batch(FAIL), "high", "dimensions"),
        (OPEN, "medium", "dimensions"),
    ]
    results = run(exe, "stage", [c[0] for c in cases])
    assert len(results) == len(cases), results
    for i, ((_, effort, source), got) in enumerate(zip(cases, results)):
        assert got["effort"] == effort and got["reason"] == source, (i, effort, source, got)
        assert got["reason"] == "format_retry" or got["upstream"]["source"] == source, (i, got)
        assert not any(k in str(got) for k in ("hidden", "private system", "Fix the issue", "file.py"))
    inputs = [{"messages": OPEN, "target": k} for k in ("low", "medium", "high", "invalid")]
    inputs += [{"messages": OPEN + batch(READ)}, {"target": "medium"}]
    direct = run(exe, "classifier", inputs)
    assert len(direct) == 6, direct
    for effort, got in zip(("low", "medium", "high", "medium"), direct[:3] + direct[5:]):
        assert got["effort"] == effort and got["reason"] == "decision_classifier", got
        assert got["upstream"] == {"source":"decision_classifier","verdict":"direct","selected":effort}, got
    assert "error" in direct[3] and "effort" not in direct[3], direct[3]
    question = direct[4]
    assert list(question["questions"]["route"]["criteria"]) == ["low", "medium", "high"], question
    assert "Fix the issue" in str(question) and "MemoryError" in str(question), question
    assert "hidden" not in str(question) and "private system" not in str(question)
    print("NATIVE PASS", len(cases), "stage cases, 3 direct selections, 1 rejected, 1 interactive")
    print("sha256", sha256(exe.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    check(parser.parse_args().binary)
