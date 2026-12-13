"""Validate per-request accounting and grading linkage, export measurements only."""
from pathlib import Path
import json

def read(p):
    return json.loads(p.read_bytes())

items=[]
for path in sorted(Path("scores").glob("*/*.json")):
    score=read(path)
    a=path.parent.name
    t=path.stem
    folder=Path("runs")/a/t
    result=read(folder/"result.json")
    assert score["issue"]==t and score["arm"]==a
    assert score["patch_sha256"]==result["patch_sha256"]
    assert score["outcome"] in ("passed","failed","empty") and score["resolved"]==(score["outcome"]=="passed")
    assert result["status"] in ("Submitted","LimitsExceeded","TimeExceeded","RepeatedFormatError")
    rows=[json.loads(x) for x in (folder/"attempts.jsonl").read_text().splitlines()]
    ids=[r["calibration_id"] for r in rows]
    assert len(ids)==len(set(ids))==result["model_calls"]
    total=0
    for row in rows:
        assert row["session"]==result["session"] and row["model"]=="gpt-6-luna"
        usage=row["usage"]
        nano=usage["prompt_tokens"]*100+usage["completion_tokens"]*500
        if Path.cwd().name=="routefm150-original":
            d=usage["prompt_tokens_details"]
            hit,write=d["cached_tokens"],d["cache_write_tokens"]
            long=(d.get("cache_write_tokens_details") or {}).get("ttl_12h_tokens") or 0
            assert 0<=long<=write and 0<=hit<=usage["prompt_tokens"]-write
            nano+=25*write+125*long-90*hit
        assert nano==round(row["estimate"]*1e9)
        total+=nano
    assert total==round(result["cost"]*1e9)
    items.append(dict(task=t,arm=a,session=result["session"],ids=ids,estimated_nano=total,
                      resolved=score["resolved"],grade_id=score["grade_id"],status=result["status"],
                      patch=score["patch_sha256"],outcome=score["outcome"]))
print(json.dumps(items))
