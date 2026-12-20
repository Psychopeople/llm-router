"""Bounded offline timing of the deployment's gh-aw selector, without ledger writes."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import time


def require(ok, what):
    if not ok:
        raise ValueError("gh-aw timing: " + what)


def evidence(event):
    return dict(sequence=event["sequence"] + 1, index=event["index"], prior_hash=event["prior_hash"],
                decision_hash=sha256(json.dumps(event["decision"], sort_keys=True).encode()).hexdigest())


def measure(sequence, choose, clock=time.perf_counter_ns):
    history, rows = [], []
    for i, e in enumerate(sequence):
        require(e["sequence"] == i and e["prior_hash"] ==
                sha256(json.dumps(history, sort_keys=True).encode()).hexdigest(), "incorrect prefix")
        times = []
        for _ in range(3):
            start = clock()
            observed = choose(history.copy())
            times.append(clock() - start)
            require(observed == e["decision"], "decision changed")
        rows.append(dict(**evidence(e), elapsed_ns=times))
        # Measure a selector from past evidence only. Its own future feedback is
        # not an input. Only the very last decision may still be unconfirmed.
        if "feedback" in e:
            history.append(e["feedback"])
        else:
            require(i+1==len(sequence), "missing intermediate feedback")
    return rows


def validate(rows, sequence, final):
    require(len(rows) <= len(sequence) and (not final or len(sequence) == len(rows) == 50), "coverage")
    times = []
    for row, event in zip(rows, sequence):
        ns = row["elapsed_ns"]
        require(("feedback" in event or event is sequence[-1]) and row == dict(**evidence(event), elapsed_ns=ns)
                and len(ns) == 3 and all(type(n) is int and n > 0 for n in ns), "timing evidence")
        times.append(sorted(ns)[1]/1e6)
    return times


def local(sample):
    from . import audit
    from .fleet import remote, RUN, CACHE
    mode = "sample" if sample else "all"
    out = remote(0, f"cd {RUN};/root/llm-router/.venv/bin/python -B - {mode} " +
                 audit.PINS["files"]["gh_native.py"] + " " + audit.PINS["files"]["gh_driver.cjs"],
                 Path(__file__).read_bytes())
    rows = json.loads(out)
    times = validate(rows, audit.load()[0]["adaptive"], not sample)
    require(bool(times), "empty sequence")
    if not sample:
        dst = CACHE / "gh-clock.json"
        tmp = dst.with_suffix(".tmp")
        tmp.write_bytes(out)
        tmp.replace(dst)
    print("verified", len(times), "original prefixes x 3, median-of-three range ms",
          round(min(times), 2), round(max(times), 2))


if __name__ == "__main__":
    if __package__:
        require(sys.argv[1:] in ([], ["--sample"]), "usage [--sample]")
        local(len(sys.argv) > 1)
    else:
        import gh_native
        require(gh_native.root() == Path.cwd() and gh_native.digest(Path("gh_native.py")) == sys.argv[2]
                and gh_native.digest(Path("gh_driver.cjs")) == sys.argv[3], "source")
        node = Path("node").resolve() if Path("node").is_file() else "node"
        require(isinstance(node,Path) and gh_native.digest(node)
                == "8142d37c6f2f372ef040419e7a111a6baf17df89f8078d02447d6c639ae20c1d", "Node executable")
        require(subprocess.check_output([node, "--version"]).strip() == b"v22.16.0", "Node version")
        path = Path("adaptive.json")
        before = path.read_bytes()
        seq = json.loads(before)
        sample = sys.argv[1] == "sample"
        require(sample or len(seq) == 50, "missing decisions")
        data = measure(seq[:3] if sample else seq, gh_native.adaptive)
        require(path.read_bytes() == before, "workflow changed while measuring")
        print(json.dumps(data))
