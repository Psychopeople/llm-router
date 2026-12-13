"""Build an offline evidence package with no chat text, commands or patch bodies."""
from __future__ import annotations

import csv
import gzip
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path

from .analysis import analyze
from .drafts import validate
from .legacy import calibration, legacy
from .observations import read, require
from .records import branches, check_collection, full_runs


HERE = Path(__file__).resolve().parent
REVIEW = HERE/"evidence"/"drafts.json"
SUMMARY = HERE/"evidence"/"groups.csv"
CONTENT = "records.json.gz"
ARCHIVE_ID = "54b87f9b0d54a8e012132526d712dff7774b21e42e6ea30bd8ceb13b99c60bf2"


def serialize(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def collect(experiments, metadata):
    all_runs = check_collection(full_runs(experiments) + branches(experiments, metadata))
    drafts = validate(read(REVIEW), experiments/"step05-cache-20261212T1416Z"/"runs")
    return dict(version=1, runs=all_runs, legacy=legacy(experiments), calibration=calibration(experiments),
                drafts=drafts)


def load(path):
    data = json.loads(gzip.decompress((path/CONTENT).read_bytes()))
    require(data["version"] == 1, "Wrong version")
    require(sha256(serialize(data)).hexdigest() == ARCHIVE_ID, "Unrecognized archive")
    check_collection(data["runs"])
    require(data["drafts"] == validate(read(REVIEW)), "Review mismatch")
    return data


def csv_bytes(rows):
    stream = StringIO(newline="")
    writer = csv.DictWriter(stream, list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


def summary_csv(stats):
    rows = []
    for family in ("cohorts", "arms"):
        for name, report in sorted(stats[family].items()):
            item = dict(section=family, group=name, **report["total"])
            for k in ("prefetch", "strict_preview", "terminal_pair", "terminal_triple", "same_preview",
                      "reads_preview", "timeout", "loop", "after_pass_other",
                      "rg_missing", "rg_zero", "rg_only", "rg_fallback", "rg_same_pattern"):
                unavailable = k.startswith("rg_") and name in {"branches", "train", "pilot", "validation"}
                fields = ("calls", "nano", "estimate_nano") if k in ("rg_fallback", "rg_same_pattern") else ("calls", "nano")
                for field in fields:
                    item[k+"_"+field] = None if unavailable else report["tags"].get(k, {}).get(field, 0)
            for name_of_case in ("subset", "broad"):
                for field in ("runs", "involved_calls", "avoided_calls", "estimate_nano"):
                    item[name_of_case+"_"+field] = (report["combined"][name_of_case][field]
                                                      if report["combined"] else None)
            rows.append(item)
    return csv_bytes(rows)


def call_csv(runs):
    rows = []
    for r in runs:
        for c in r["calls"]:
            row = {k: r[k] for k in ("cohort", "group", "issue", "id", "status", "passed")}
            row.update({k: c.get(k) for k in (
                "step", "attempt", "effort", "bucket", "action", "kind", "success", "changed", "revision",
                "tested", "test_signal", "tests", "targets", "new_tests", "prompt", "cached", "writes",
                "extended", "output", "reasoning", "nano", "model_ms", "action_ms", "capture_ms", "search_estimate_nano")})
            row.update(usd="" if c["nano"] is None else f'{c["nano"]/1e9:.9f}',
                       flags=" ".join(c["flags"]), request_digest=c["tool_id"])
            rows.append(row)
    return csv_bytes(rows)


def legacy_csv(cases):
    return csv_bytes([dict(arm=r["arm"], issue=r["issue"], passed=r["passed"], status=r["status"], **dict(sorted(c.items())))
                      for r in cases for c in r["calls"]])


def web(runs, stats):
    template = (HERE/"viewer.html").read_text(encoding="utf-8")
    require(template.count("__EVIDENCE__") == 1, "Invalid viewer")
    entries = []
    for r in runs:
        row = {k: r[k] for k in ("id", "issue", "group", "status", "cohort", "passed")}
        row["calls"] = [[c["step"], c["bucket"], c["nano"], c["flags"], c.get("reasoning"),
                         c.get("action_ms"), c["effort"], c.get("tests"), c.get("changed"),
                         c.get("prompt"), c.get("output")] for c in r["calls"]]
        entries.append(row)
    payload = serialize(dict(runs=entries, stats=stats)).decode().replace("<", "\\u003c")
    return template.replace("__EVIDENCE__", payload).encode()


def render(data):
    runs, stats = analyze(data)
    return {"summary.json": serialize(stats)+b"\n", "groups.csv": summary_csv(stats),
            "calls.csv": call_csv(runs), "legacy.csv": legacy_csv(data["legacy"]),
            "index.html": web(runs, stats)}


def export(data, folder):
    require(sha256(serialize(data)).hexdigest() == ARCHIVE_ID, "Unrecognized dataset")
    computed = render(data)
    if SUMMARY.is_file():
        require(SUMMARY.read_bytes() == computed["groups.csv"], "Different archived figures")
    folder.mkdir(exist_ok=False, parents=True)
    for name, buf in computed.items():
        (folder/name).write_bytes(buf)
    (folder/CONTENT).write_bytes(gzip.compress(serialize(data), mtime=0))


def verify(folder):
    data = load(folder)
    computed = render(data)
    require(SUMMARY.read_bytes() == computed["groups.csv"], "Reference totals differ")
    for name, buf in computed.items():
        require((folder/name).read_bytes() == buf, "Out of date: "+name)
    return sha256(serialize(data)).hexdigest()
