"""Stage verified nonempty patches and outputs without original grades for a second evaluator."""
from pathlib import Path
import json
import shutil
from .audit import audit
from ..live.crosscheck import verify


def stage(home: Path, dest: Path):
    rows, _ = audit(home)
    dest.mkdir(exist_ok=False, parents=True)
    records = []
    for pattern in ("*/scores/*/*.json", "*/recovery/*/scores/*/*.json"):
        for p in sorted(home.glob(pattern)):
            grade = json.loads(p.read_bytes())
            job = grade["grade_id"]
            if not job:
                continue
            side = home/p.relative_to(home).parts[0]
            logs = side/"evaluation/logs/run_evaluation"/job/grade["arm"]/grade["issue"]
            target = dest/job
            target.mkdir()
            for name in ("patch.diff", "test_output.txt"):
                shutil.copyfile(logs/name, target/name)
            records.append(dict(job=job, issue=grade["issue"], arm=grade["arm"],
                                patch=grade["patch_sha256"], output=grade["output"]))
    if sum(r["submitted"] for r in rows) != len(records):
        raise ValueError("Incomplete coverage")
    (dest/"index.json").write_text(json.dumps(records), encoding="utf8")


def confirmed(snapshot, parsed):
    return verify(snapshot, json.loads(parsed.read_bytes()))
