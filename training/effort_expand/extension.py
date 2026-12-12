"""A separately frozen, resource-gated later-window cohort. No test outcomes enter activation."""
from __future__ import annotations

import argparse
from pathlib import Path

from training.effort_pilot.prepare import check, fingerprint, read, write
from .design import build, CALL_LIMIT, COST_LIMIT, RESERVE, plan_at

# First six unseen recent issues per repo with public descriptions >= 1000 characters,
# sorted by descending issue number. The remainder may replace ineligible environments.
LATER = {
    "scikit-learn__scikit-learn": [26323, 26194, 25973, 25931, 25747, 25232, 25102, 15100, 14983],
    "matplotlib__matplotlib": [26466, 26291, 26208, 26113, 25479, 25332, 25287, 25122, 24970],
}
PUBLIC = {
    "scikit-learn__scikit-learn": ["sklearn/utils/tests/test_class_weight.py", "sklearn/utils/tests/test_fixes.py",
                                   "sklearn/tests/test_base.py"],
    "matplotlib__matplotlib": ["lib/matplotlib/tests/test_cbook.py", "lib/matplotlib/tests/test_scale.py",
                                "lib/matplotlib/tests/test_colors.py"],
}
WINDOW = [6,9,12]


def capacity(total):
    """Allow up to 150 requests and $0.09 in planning headroom per new task. Runtime caps stay global."""
    calls, usd = total["calls"], total["usd"] + total.get("withheld_usd",0.)
    check(total.get("withheld_usd",0.) >= 0, "Negative interruption reserve")
    check(type(calls) is int and 0 <= calls <= CALL_LIMIT and 0 <= usd <= COST_LIMIT, "Unknown prior usage")
    for n in (6,4):
        if CALL_LIMIT-calls >= 2*n*150 and COST_LIMIT-RESERVE-usd >= 2*n*.09:
            return n
    return 0


def build_extension(prior):
    base = build()
    n = capacity(prior)
    check(n, "Insufficient headroom for later windows")
    previous = set(base["exclude"]) | {r["iid"] for r in base["cases"].values()}
    queue = {}
    for g, (repo, numbers) in enumerate(LATER.items(),5):
        for i, num in enumerate(numbers,1):
            job, iid = f"G{g}{i:02d}", f"{repo}-{num}"
            check(iid not in previous, "Reused issue")
            previous.add(iid)
            queue[job] = dict(job=job, iid=iid, repository=repo, position=i, pool=g, window=WINDOW, slots=n,
                              image="swebench/sweb.eval.x86_64."+iid.replace("__","_1776_")+":latest",
                              public_files=PUBLIC[repo],
                              planned=("reserve" if i>n else "validation" if i in (3,6) else "train"))
    return dict(primary=fingerprint(base), prior=prior, cases=queue, model=base["model"], active_per_repository=n,
                limit_per_task=base["limit_per_task"], budget_usd=COST_LIMIT, requests=CALL_LIMIT, window=WINDOW)


def extension_at(root):
    plan = read(root/"dataset/extension.json")
    check(plan == build_extension(plan["prior"]) and plan["primary"] == fingerprint(plan_at(root)),
          "Different secondary plan or primary queue")
    return plan


def for_job(root,name):
    if name.startswith(("G5","G6")):
        return extension_at(root)
    return plan_at(root)


def activate(root):
    # Only sealed receipt totals. Neither model scores nor validation labels are consulted.
    plan = plan_at(root)
    reports = [read(p) for p in (root/"jobs").glob("G*/generated.json")]
    check(len(reports) == 32 and {r["case"]["serial"] for r in reports} == set(range(32))
          and all(r["plan"] == fingerprint(plan) for r in reports), "Complete the primary cohort first")
    interruptions = [e for r in reports for e in r.get("interruptions",[])]
    sealed = [read(f) for f in sorted((root/"jobs").glob("G*/interruption.json"))]
    check(sorted(map(fingerprint,interruptions)) == sorted(map(fingerprint,sealed)), "Unallocated interruption")
    total = dict(max(reports,key=lambda r:r["cumulative"]["calls"])["cumulative"])
    if interruptions:
        total["withheld_usd"] = sum(e["withheld_usd"] for e in interruptions)
    check(all(abs(sum(r["total"][k] for r in reports+interruptions)-total[k]) < 1e-9 for k in ("calls","usd")),
          "Mismatched primary ledger")
    print("PRIMARY",total,"EXTRA SLOTS PER REPO",capacity(total),flush=True)
    if capacity(total):
        extra = build_extension(total)
        write(root/"dataset/extension.json",extra)
        print("EXTENSION", fingerprint(extra),flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root",type=Path,required=True)
    activate(cli.parse_args().root.resolve())
