"""Package a reproducible, offline experiment. Only allow listed result, source and data types."""
from __future__ import annotations

import argparse
from pathlib import Path
import zipfile

from training.effort_pilot.prepare import check, read, sha
from .assessment import assess
from .bench import verified_benchmark
from .dataset import legacy, load_split
from .design import plan_at
from .quality import quality
from .matrix import TABLE, load_matrix

RESULT_FILES = ("training.json","refit_checks.json","router.json","deltas.json","task.json","repository.json",
                "example_features.json","validation_predictions.json","decisions.csv","choice_reasons.csv","train.csv","validation.csv",
                "final_info.json","quality.json","weights/schema.json")
SOURCE = Path(__file__).resolve().parents[2]


EXCLUSIONS = SOURCE/"training/effort_expand/data/exclude_issues.txt"


def exposed_issues(previous, pilot, generations):
    """Known development IDs. Keep interrupted cases, leave unused reserves alone."""
    issues = set(previous)
    issues.update(row["task"] for row in pilot)
    for run in generations:
        issues.add(run["case"]["iid"])
        issues.update(event["case"]["iid"] for event in run.get("interruptions", []))
    return sorted(issues)


def members(root):
    folder = root/"results/run_1"
    extra = "extension" in read(folder/"training.json")["plan"]
    names = ["index.html", "dataset/plan.json","dataset/pilot.json", "versions.txt","results/bench.json"]
    if extra:
        names += ["dataset/extension.json"]
    for part in ("train","validation"):
        for f in (root/"dataset"/part).glob("G*.json"):
            check(f.stem == read(f)["job"], "Unexpected dataset member")
            names.extend(["dataset/"+part+"/"+f.name, "dataset/diagnostics/"+part+"/"+f.name])
    names.extend(["figures/figures.tex", *(f"figures/Figure_{n}.{ext}" for n in (1,2) for ext in ("png","pdf"))])
    for run in (["run_1","primary_32"] if extra else ["run_1"]):
        d = root/"results"/run
        report = assess(root,d,verify=True)
        check(quality(root,primary_only="cohorts" not in report) == read(d/"quality.json"), "Audit mismatch")
        if run == "run_1":
            splits = [load_split(root, part) for part in ("train", "validation")]
            generations = [job for _, group in splits for job in group.values()]
            expected = exposed_issues(plan_at(root)["exclude"], legacy(root), generations)
            check(EXCLUSIONS.read_text(encoding="utf-8").splitlines() == expected,
                  "Benchmark exclusion list differs from recorded exposure")
            samples = [row for rows, _ in splits for row in rows]
            verified_benchmark(read(root/"results/bench.json"), report["new_checkpoints"], samples)
        names.extend("results/"+run+"/"+f for f in RESULT_FILES)
        names.extend("results/"+run+"/weights/"+k+"_"+str(s)+".cbm" for k in ("cost","quality") for s in (17,29,43))
    result = {f:root/f for f in names}
    for folder in ("effort_pilot","effort_expand"):
        d = SOURCE/"training"/folder
        for pattern in ("*.py","README.md","RESULTS.md","requirements.txt","checkpoint/*.json",
                        "contrast-plan.md","viewer.html","notes.txt"):
            for f in d.glob(pattern):
                if not f.name.startswith("test_"):
                    result[f.relative_to(SOURCE).as_posix()] = f
    load_matrix()
    check(TABLE.read_bytes() == (root/"results/run_1/train.csv").read_bytes(), "Different Git training matrix")
    result[TABLE.relative_to(SOURCE).as_posix()] = TABLE
    result[EXCLUSIONS.relative_to(SOURCE).as_posix()] = EXCLUSIONS
    for f in ("router.json","deltas.json","example_features.json"):
        folder_path = SOURCE/"training/effort_expand/checkpoint"/f
        check(folder_path.is_file()
              and folder_path.read_bytes() == (root/"results/run_1"/f).read_bytes(), "Wrong Git checkpoint")
    check(all(not v.is_symlink() and v.is_file() for v in result.values()), "Missing result or source file")
    return result


def verify_archive(path):
    with zipfile.ZipFile(path) as z:
        lines = z.read("SHA256SUMS").decode("utf-8").splitlines()
        records = {k:v for v,k in [line.split("  ",1) for line in lines]}
        check(len(z.namelist()) == len(records)+1 and set(z.namelist()) == {"SHA256SUMS",*records},
              "Unknown members or duplicate filenames")
        for name, digest in records.items():
            check(sha(z.read(name)) == digest, "Archive content changed")
        return len(records)


def release(root, target):
    inventory = members(root)
    hashes = []
    with zipfile.ZipFile(target,"x",compression=zipfile.ZIP_DEFLATED,compresslevel=8) as z:
        for name,f in sorted(inventory.items()):
            data = f.read_bytes()
            hashes.append(sha(data)+"  "+name)
            z.writestr(name,data)
        z.writestr("SHA256SUMS","\n".join(hashes)+"\n")
    n = verify_archive(target)
    digest = sha(target.read_bytes())
    # GNU sha256sum reads a CR from a Windows text-mode line ending as part of the filename.
    target.with_suffix(".sha256").write_bytes((digest+"  "+target.name+"\n").encode("utf-8"))
    print("VERIFIED ARCHIVE",n,digest,flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root",type=Path,required=True)
    ap.add_argument("--output",type=Path,required=True)
    args = ap.parse_args()
    release(args.root.resolve(),args.output.resolve())
