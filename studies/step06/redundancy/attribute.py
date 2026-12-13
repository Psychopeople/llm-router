"""Descriptive, offline labels. No part of this script makes an online stopping decision."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from .reader import episodes, require
from ..live.campaign import write_csv

ABSENT = re.compile(r"(?m)^(/[^\n:]+/python): No module named pytest[ \t]*$")
SINGLE = re.compile(r"(?:[A-Z_]+=[A-Za-z_./0-9-]+ )?python -m pytest [^;&|<>\n$`]+")
READ = re.compile(r"(sed|grep|cat|head|tail|ls|find|git|pwd|rg|nl)\b")
EXCLUDE = re.compile(r"patch\.txt|python|pytest|git diff|sed -i|runtests|>>|rm |tee ")
BUCKETS = ("seen_output","no_coverage","blocked_again","terminal_reject")


def pieces(text):
    return Counter(x.rstrip() for x in text.splitlines() if len(x.strip()) >= 8)


def mass(lines):
    return sum(len(line.strip())*n for line,n in lines.items())


def green(s):
    return s["tests"] == "passed" and s["tested_version"] == s["version"]


def label(name, row, items, patch):
    shown, old_lines, missing, checks, commands = [], Counter(), {}, defaultdict(list), set()
    last = max((t["n"] for t in items if t["s"]["changed"]), default=0)
    reviewed = seen_pass = seen_file = seen_ready = seen_safe = seen_edit_pass = False
    for t in items:
        s,e,j = t["s"],t["e"],t["n"]
        cmd = t["cmd"].strip().removeprefix("cd /testbed && ")
        if s["changed"]:
            shown, old_lines, checks, commands = [], Counter(), defaultdict(list), set()
        payload = t["raw"].strip()
        solid = bool(payload and payload in t["visible"])
        observational = bool(t["code"] == 0 and not s["changed"] and not t["submitted"] and
                             e["detail"] == "other" and solid and READ.match(cmd) and not EXCLUDE.search(cmd))
        hit = next((k for k,body in shown if payload in body), 0) if observational and len(payload)>=50 else 0
        lines = pieces(t["raw"])
        overlap = (mass(old_lines & lines) / mass(lines)
                   if observational and mass(lines)>=100 and sum(lines.values())>=3 else 0.)
        exact_cmd = int(bool(cmd and cmd in commands))
        commands.add(cmd)
        old_lines |= lines & pieces(t["visible"])
        shown.append((j,t["visible"]))

        # new_coverage is reported by the instrumented runner. A narrower selection
        # after a failure can still be useful, even when no additional ID is executed.
        cs = s["checks"]
        valid = [x for x in cs if "selection" in x]
        repeat_tests = bool(valid and len(cs)==len(valid) and not s["changed"] and
                            all(c["new_coverage"]==0 and checks[c["environment"]] for c in valid))
        same_selection = bool(repeat_tests and all(
            any(prev["selection"] == c["selection"] for _,prev in checks[c["environment"]]) for c in valid))
        clean_pass = bool(repeat_tests and s["kind"]=="tests_passed" and
                          all(not p["failed"] for c in valid for _,p in checks[c["environment"]]))
        test_prior = min((checks[c["environment"]][-1][0] for c in valid),default=0) if repeat_tests else 0
        for c in valid:
            checks[c["environment"]].append((j,c))

        # An identical missing interpreter module is tracked through source edits.
        # Unlike a test rerun, no test was executed by this particular invocation.
        match = ABSENT.search(t["raw"])
        miss_key = (s["environment_id"], match[1]) if match else None
        prior_miss = missing.get(miss_key,0)
        if match:
            require(row["no_pytest"], "Preflight disagrees with missing module")
            missing[miss_key] = j
        pure_miss = bool(match and not s["changed"] and t["code"] != 0 and
                         SINGLE.fullmatch(cmd) and ABSENT.fullmatch(payload))
        wrong_path = bool(not s["changed"] and t["code"] != 0 and
                          re.fullmatch(r"(python runtests\.py|\./runtests\.py) [^;&|<>\n$]+",cmd) and
                          re.fullmatch(r"[^\n]*runtests\.py[^\n]*No such file or directory",payload))
        changed_later = any(x["s"]["changed"] for x in items[j:])
        file_seen = bool(not t["submitted"] and "patch.txt" in cmd and "diff --git " in t["visible"])
        passed = green(s) and s["kind"]=="tests_passed"
        ready = file_seen and t["code"]==0 and green(s)
        # Candidate signals only depend on data up to the current action.
        edit_pass = bool(passed and s["revision"]>0)
        safe = bool(ready and s["revision"]>0 and not s["changed"] and solid and
                    e["detail"] in ("inspect","combined"))
        terminal = int(reviewed)
        # Uses future knowledge ONLY for retrospective attribution.
        if (patch and not reviewed and j>=last and not t["submitted"] and t["code"]==0 and
                e["detail"] in ("inspect","combined") and "patch.txt" in cmd and patch in t["visible"]):
            reviewed = True
        labels = [bool(hit), repeat_tests, bool(prior_miss), bool(terminal and e["action"]=="format_error")]
        require(sum(labels)<=1, "Overlap between primary labels")
        bucket = next((b for b,yes in zip(BUCKETS,labels) if yes),"other")
        require(not terminal or t["submitted"] or bucket=="terminal_reject", "Check additional late activity")
        yield dict(round=name,issue=row["issue"],arm=row["arm"],resolved=int(row["resolved"]),
                   step=e["step"],attempt=e["attempt"],ordinal=j,request=e["request"],revision=s["revision"],
                   kind=s["kind"],detail=e["detail"],changed=int(bool(s["changed"])),nano=t["nano"],
                   reasoning=t["reasoning"],output=t["output"],bucket=bucket,
                   prior=hit or test_prior or prior_miss, exact_cmd=exact_cmd,overlap=round(overlap,6),
                   same_selection=int(same_selection),clean_pass=int(clean_pass),
                   pure_test=int(bool(repeat_tests and SINGLE.fullmatch(cmd))),
                   no_pytest=int(bool(match)),pure_miss=int(pure_miss),wrong_path=int(wrong_path),
                   terminal=terminal,after_gate=int(seen_safe),after_edit_pass=int(seen_edit_pass),
                   first_edit_pass=int(edit_pass and not seen_edit_pass),first_gate=int(safe and not seen_safe),
                   submit=int(t["submitted"]),after_edit=int(bool(last and j>last and patch)),
                   first_pass=int(passed and not seen_pass),first_file=int(file_seen and not seen_file),
                   first_ready=int(ready and not seen_ready),changed_later=int(changed_later),
                   equal_patch=int(bool(patch and patch in t["visible"] and not t["submitted"])))
        seen_safe |= safe
        seen_edit_pass |= edit_pass
        seen_pass |= passed
        seen_file |= file_seen
        seen_ready |= ready


def counts(rows, total):
    return dict(steps=len(rows), runs=len({(x["issue"],x["arm"]) for x in rows}),
                issues=len({x["issue"] for x in rows}),nano=sum(x["nano"] for x in rows),
                pct=100*sum(x["nano"] for x in rows)/total,
                reasoning_nano=500*sum(x["reasoning"] for x in rows))


def summary(rows):
    total = sum(x["nano"] for x in rows)
    masks = dict(
        **{name:(lambda x,name=name:x["bucket"]==name) for name in BUCKETS},
        flagged=lambda x:x["bucket"]!="other",
        same_command=lambda x:x["exact_cmd"],
        mostly_seen=lambda x:x["overlap"]>=.8 and x["bucket"]!="seen_output",
        rerun_pass=lambda x:x["clean_pass"],
        same_selection=lambda x:x["same_selection"],
        standalone_green_test=lambda x:x["pure_test"] and x["clean_pass"],
        missing_pytest=lambda x:x["no_pytest"],
        standalone_missing=lambda x:x["pure_miss"],
        standalone_repeat=lambda x:x["pure_miss"] and x["bucket"]=="blocked_again",
        after_full_patch=lambda x:x["terminal"],
        normal_submit=lambda x:x["terminal"] and x["submit"],
        after_edit=lambda x:x["after_edit"],
        wrong_runner=lambda x:x["wrong_path"],
        probe=lambda x:x["wrong_path"] or x["pure_miss"],
        probe_format=lambda x:x["wrong_path"] or x["pure_miss"] or x["bucket"]=="terminal_reject",
        repeated_validation=lambda x:x["bucket"] in ("no_coverage","blocked_again"),
        after_gate=lambda x:x["after_gate"],
        gated_reject=lambda x:x["after_gate"] and x["bucket"]=="terminal_reject",
        after_pass=lambda x:x["after_edit_pass"],
        all_submits=lambda x:x["submit"],
        **{k:(lambda x,k=k:x[k]) for k in ("first_pass","first_file","first_ready","first_edit_pass","first_gate")})
    result = {"all":counts(rows,total)}
    for k,fn in masks.items():
        subset=[x for x in rows if fn(x)]
        result[k]=counts(subset,total)
        if k.startswith("first_"):
            result[k].update(later_edits=sum(x["changed_later"] for x in subset),
                             later_edits_solved=sum(x["changed_later"]*x["resolved"] for x in subset),
                             equal_patch=sum(x["equal_patch"] for x in subset),solved=sum(x["resolved"] for x in subset))
    return result


def summarize(rows):
    report = {n:summary([x for x in rows if n=="pooled" or x["round"]==n]) for n in ("live","holdout","pooled")}
    report["arms"]={a:summary([x for x in rows if x["arm"]==a]) for a in ("base","review","tools","both")}
    return report


def generate(root, output):
    rows = [x for run in episodes(root) for x in label(*run)]
    require(len({x["request"] for x in rows})==len(rows), "Duplicate record")
    report = summarize(rows)
    output.mkdir(parents=True, exist_ok=False)
    write_csv(output/"steps.csv",rows)
    (output/"summary.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")
    print(report["pooled"]["all"])


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("out", type=Path)
    cli.add_argument("--root", type=Path, default=Path("experiments"))
    args=cli.parse_args()
    generate(args.root,args.out)
