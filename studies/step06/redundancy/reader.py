"""Recover the metered Step 06 episodes from the two original local snapshots."""
from __future__ import annotations

import json
from pathlib import Path

from ..live.recheck import read_csv, decode, bill
from ..observations import digest, require, read, lines, index

HERE = Path(__file__).resolve().parent
SETS = {"live":"step06-live-18x4-20261213T0527Z", "holdout":"step06-holdout-20261213T0735Z"}


def episodes(root=Path("experiments")):
    seen = set()
    for name, title in SETS.items():
        snap = root/title/"snapshots/final"
        folder = HERE.parent/name/"evidence"
        runs = [decode(x) for x in read_csv(folder/"episodes.csv")]
        receipts = {x["request"]:x for x in read_csv(folder/"events.csv")}
        info = read(folder/"final_info.json")
        require(len(receipts) == info["ledger"]["calls"], "Missing events")
        valid = {(r["issue"],r["arm"]):r for r in runs if not r["transport"]}
        require(len(valid) == len([r for r in runs if not r["transport"]]) == info["complete"]["paired_tasks"]*4, "Cohort")
        issues = {i for i,_ in valid}
        require(seen.isdisjoint(issues), "Shared issues")
        seen.update(issues)
        count = amount = 0
        for row in runs:
            iid, arm = row["issue"], row["arm"]
            base = snap/row["host"]
            d = base/"runs"/arm/iid
            for _ in range(row["iteration"]):
                ident = lines(d/"attempts.jsonl")[-1]["calibration_id"]
                require(len(ident) == 32 and all(c in "0123456789abcdef" for c in ident), "Recovery key")
                d = base/"recovery"/ident/"runs"/arm/iid
            attempts = lines(d/"attempts.jsonl")
            if row["transport"]:
                for a in attempts:
                    e = receipts.pop(digest(a["calibration_id"]))
                    bill(e)
                continue
            require(len(attempts) == row["calls"], "Request count")
            patch = read(d/"prediction.json")["model_patch"]
            require(digest(patch) == row["patch"], "Patch digest")
            messages = read(d/(iid+".traj.json"))["messages"]
            commands = {m["extra"]["calibration_id"]:m["tool_calls"][0] for m in messages if
                        m["role"] == "assistant" and m.get("tool_calls")}
            tools = {m["tool_call_id"]:m for m in messages if m["role"] == "tool"}
            actions = index(lines(d/"actions.jsonl"))
            env = read(d/'environment.json')
            row = dict(row, no_pytest=env.get('pytest') is None)
            items = []
            for j,(a,s) in enumerate(zip(attempts, lines(d/"progress.jsonl"),strict=True),1):
                uid = a["calibration_id"]
                e = receipts.pop(digest(uid))
                require((arm,iid,row["iteration"],a["step"],a["attempt"],uid) ==
                        (e["arm"],e["issue"],int(e["iteration"]),int(e["step"]),int(e["attempt"]),s["calibration_id"]), "Detached step")
                event = actions.pop(uid,None)
                cmd = raw = visible = ""
                code = None
                if event:
                    call = commands[uid]
                    cmd = json.loads(call["function"]["arguments"])["command"]
                    require(digest(cmd) == event["command_sha256"] and event["workspace"]["version"] == s["version"], "Tool mismatch")
                    code = event["exit_code"]
                    if not event["submitted"]:
                        reply = tools[call["id"]]
                        raw,visible = reply["extra"].get("raw_output") or "",reply["content"]
                        require((digest(json.dumps(raw)) if raw.strip() else None) == event["observation_sha256"], "Output mismatch")
                else:
                    require(e["action"] == "format_error", "Missing action")
                items.append(dict(**bill(e), n=j, cmd=cmd, raw=raw, visible=visible, code=code, s=s,
                                  e=e, submitted=bool(event and event["submitted"]), event=event))
            require(not actions and sum(t["nano"] for t in items) == row["nano"], "Cost mismatch")
            count += len(items)
            amount += row["nano"]
            yield name, row, items, patch
        require(not receipts and count == sum(t["calls"] for t in info["complete"]["arms"].values())
                and amount == sum(t["nano"] for t in info["complete"]["arms"].values()), "Cohort costs")
