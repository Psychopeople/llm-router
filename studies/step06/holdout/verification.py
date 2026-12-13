"""Check any extra evaluations of a patch, and flag certificate errors in primary logs."""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import sys

from ..live.crosscheck import digest, load, require, summarize, verify


def collect(snapshot, records):
    verified = verify(snapshot, records)
    signatures = defaultdict(list)
    selected = set()
    warnings = defaultdict(list)
    for log in sorted(snapshot.glob("*/evaluation/logs/run_evaluation/*/*/*/report.json")):
        folder = log.parent
        host = log.relative_to(snapshot).parts[0]
        iid, arm, job = [p.name for p in (folder, folder.parent, folder.parent.parent)]
        script = digest(folder/"eval.sh")
        patch = digest(folder/"patch.diff")
        summary = summarize(load(log)[iid])
        signatures[host, iid, arm, patch].append((script, summary["sha256"]))
        if job in records:
            require(summary == records[job] and job not in selected, "Primary evaluation mismatch")
            selected.add(job)
            output = (folder/"test_output.txt").read_bytes()
            if b"CERTIFICATE_VERIFY_FAILED" in output:
                warnings[iid].append(arm)
    require(len(selected) == verified and verified == len(signatures), "Missing or unassigned reports")
    repeats = []
    for (host, iid, arm, patch), values in signatures.items():
        if len(values) > 1:
            require(len(set(values)) == 1, f"Different repeat judgments on {iid} {arm}")
            repeats.append(dict(host=host, issue=iid, arm=arm, patch=patch, extra=len(values)-1,
                                script=values[0][0], report=values[0][1]))
    return dict(independently_parsed=verified, extra_evaluations=sum(x["extra"] for x in repeats),
                repeats=repeats, certificate_error={k:sorted(v) for k,v in sorted(warnings.items())})


def main(snapshot, parsed, dest):
    result = collect(snapshot, load(parsed))
    if dest.exists():
        require(load(dest) == result, "Verification summary changed")
    else:
        with dest.open("x", encoding="utf8") as f:
            json.dump(result, f, indent=2)
            f.write("\n")
    print({k:v for k,v in result.items() if k != "repeats"})


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
