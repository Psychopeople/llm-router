"""Read generation records for offline routing without opening any verdict files."""
import inspect
from pathlib import Path


def submitted(path):
    # This function is sent with read-only collectors. Keep it self-contained.
    import json
    from hashlib import sha256
    import re
    task,arm,runs,run,root=path.resolve(strict=True).parents[:5]
    if path.name!="generated.json" or runs.name!="runs" or run.name!="survey05n":
        raise ValueError("unexpected generation path")
    case_ids=[c["id"] for c in json.loads((root/"cases.json").read_bytes())]
    if case_ids.count(task.name)!=1:
        raise ValueError("unknown or duplicate submission task")
    row=json.loads(path.read_bytes())
    session=sha256(f"{run.name}/{arm.name}/{task.name}".encode()).hexdigest()[:32]
    if row["id"]!=task.name or row["session"]!=session or set(row).intersection({
            "index","arm","estimated_nano","ids","resolved","verify_s","passed","required","reward","result"}):
        raise ValueError("invalid or graded submission")
    records=[json.loads(s) for s in (task/"attempts.jsonl").read_bytes().splitlines()]
    ids=[r["calibration_id"] for r in records]
    if not ids or len(ids)!=len(set(ids)) or any(not re.fullmatch("[0-9a-f]{32}",k) for k in ids):
        raise ValueError("invalid submission request ids")
    if any((r["session"],r["policy"])!=(session,arm.name) for r in records):
        raise ValueError("submission request mismatch")
    return dict(row,index=case_ids.index(task.name),arm=arm.name,ids=ids)


def before_grading(row):
    """Keep the same fields as submitted(), even when a verdict is available."""
    return {k:v for k,v in row.items() if k not in ("resolved","verify_s","estimated_nano")}


def remote_source(path):
    """Inline the standalone reader for a remote interpreter with no checkout."""
    line="from .submissions import submitted"
    text=Path(path).read_text(encoding="utf8")
    if text.count(line)!=1:
        raise ValueError("reader import must be unique")
    return text.replace(line,inspect.getsource(submitted))
