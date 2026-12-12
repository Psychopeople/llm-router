"""Verify released labels, prices, held-out decisions and portable weights without CatBoost or network."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .audit import review
from .export import recost, TOKENS
from .prepare import check, read, EFFORTS
from .restore import cohort_at, COHORT_SHA
from .runtime import Router


def verify_rows(cohort, data):
    rows = data["samples"]
    check(data["cohort"] == COHORT_SHA and len(rows) == 3 * len(cohort)
          and {(r["point"], r["effort"]) for r in rows} == {(p, e) for p in cohort for e in EFFORTS},
          "Expected the complete frozen set of triples")
    bindings, grades, identities = {}, {}, set()
    for r in rows:
        pid, level = r["point"], r["effort"]
        p = cohort[pid]
        check(r["task"] == p["instance_id"] and r["features"] == p["features"] and r["first_step"] == p["request"]
              and r["v2"] == p["v2"] and r["order"] in (1, 2, 3) and p["order"][r["order"]-1] == level,
              "Wrong feature, comparison or task")
        key = r["snapshot"], r["first_input"]
        check(bindings.setdefault(pid, key) == key, "Mismatch across arms")
        grade, reqs = r["grade"], r["receipts"]
        check(grade["instance_id"] == r["task"] and grade["patch_sha256"] == r["patch_sha256"]
              and grade["resolved"] == r["resolved"] and r["resolved"] in (0, 1)
              and grades.setdefault((r["task"], r["patch_sha256"]), grade) == grade, "Grade mismatch")
        check((grade["kind"] == "official" and all(sum(grade["tests"][s].values()) > 0
                for s in ("FAIL_TO_PASS", "PASS_TO_PASS"))) or
              (grade["kind"] == "empty_submission" and r["resolved"] == 0), "Ungraded submission")
        check(0 < len(reqs) == r["calls"] <= p["remaining"]["requests"], "Unexpected length")
        step, attempt = p["request"], 1
        for index, a in enumerate(reqs):
            check(a["request"] not in identities and a["status"] == 200 and a["step"] == step
                  and a["attempt"] == attempt and a["target"] == (level if step == p["request"] else "medium")
                  and a["reported_effort"] in (None, a["target"])
                  and abs(recost(a) - a["estimate"]) < 1e-10, "Invalid request or price")
            identities.add(a["request"])
            # The next request either advances to the next action or repeats this step after a format error.
            if index+1 < len(reqs) and reqs[index+1]["step"] == step:
                attempt += 1
            else:
                step, attempt = step+1, 1
        check(abs(sum(a["estimate"] for a in reqs) - r["cost"]) < 1e-10 and
              all(sum(a[k] or 0 for a in reqs) == r["tokens"][k] for k in TOKENS), "Token or cost mismatch")
    return len(identities)


def verify_model(folder, cohort):
    scorer = Router(folder / "router.json")
    original = read(folder / "refit_checks.json")
    check(set(original) == set(cohort), "Missing reference outputs")
    max_diff = 0.
    for pid, p in cohort.items():
        expected, actual = original[pid], scorer.recommend(p["features"])
        check(expected["suggestion"] == actual["suggestion"], "Suggestion changed")
        for e in EFFORTS:
            for k in ("p_solved", "remaining_usd"):
                err = abs(expected["estimates"][e][k] - actual["estimates"][e][k])
                check(err <= 1e-10, "Numerical mismatch")
                max_diff = max(max_diff, err)
    return max_diff


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--folder", default="run_1")
    args = parser.parse_args()
    cohort = cohort_at(args.root)
    data = read(args.root / "dataset/triples.json")
    folder = args.root / "results" / args.folder
    n = verify_rows(cohort, data)
    check(json.loads(json.dumps(review(data, folder))) == read(folder / "diagnostics.json"), "Stale audit")
    err = verify_model(folder, cohort)
    from .contrast_audit import verify_contrast
    if verify_contrast(folder, cohort):
        print("Verified exploratory paired actions against observed branch results.")
    print("Checked", len(cohort), "points,", n, "receipts, both evaluation splits and all refit predictions.",
          "Max output difference", err)


if __name__ == "__main__":
    main()
