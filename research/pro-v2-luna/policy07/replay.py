"""Worker-side offline replay on visible prefixes. No prompts, outputs or patches exported."""
from pathlib import Path
import json
import sys

from policy06.simple import Simple, LEVELS
from dynamic.decision import Decisions as Original
from policy07.decision import Decisions
from prefixes import inputs

ROOT = Path.cwd()


def trajectory(folder, arm):
    control = Decisions("E", ROOT)
    policy = Decisions("bidir", ROOT)
    baseline = (control if arm == "E" else Simple() if arm == "C" else Original("session", ROOT))
    old = "low"
    rows = []
    try:
        for event, msgs, prior in inputs(folder):
            original = baseline.decide(msgs, prior)
            for field in ("input_sha256", "effort", "reason", "move", "failures", "evidence", "tests", "utility"):
                if original.get(field) != event.get(field):
                    raise ValueError((arm, folder.name, event["calibration_id"], field))
            e = original if arm == "E" else control.decide(msgs, prior)
            b = policy.decide(msgs, prior)
            gate = b.get("guard", {})
            trace = b.get("utility", {})
            action = gate.get("applied", "keep")
            delta = LEVELS.index(b["effort"]) - LEVELS.index(old)
            assert abs(delta) <= 1 and delta == {"keep":0, "down":-1, "effort_up":1}[action]
            assert e["tests"] == b["tests"] and e["failures"] == b["failures"]
            assert [c["issue"] for c in e["evidence"]["calls"]] == [c["issue"] for c in b["evidence"]["calls"]]
            if trace:
                assert not trace.get("pace")
                expected = {"keep"}
                if old != "high":
                    expected.add("effort_up")
                if old != "low":
                    expected.add("down")
                assert expected == set(trace["actions"])
            if delta < 0:
                assert gate["official"] == "keep" and trace["rule"] == "down_needs_a_reason"
                assert gate["down_gain_micro_usd"] >= gate["margin_micro_usd"]
                assert gate["pending_tests"] == 0 and gate["signal"] in ("passed_test", "distinct_reads", "checked_patch")
                assert all(not c["barrier"] for c in b["evidence"]["calls"])
            rows.append(dict(request_id=event["calibration_id"], original=original["effort"],
                             control=e["effort"], held=old, effort=b["effort"], delta=delta,
                             kind=b["evidence"]["kind"], tests="|".join(b["tests"]),
                             roles="|".join(c["activity"] for c in b["evidence"]["calls"]),
                             barriers="|".join(c["barrier"] for c in b["evidence"]["calls"]),
                             signal=gate.get("signal",""), reason=b["reason"],
                             official=gate.get("official",""), pending=gate.get("pending_tests",0),
                             gain_micro=gate.get("down_gain_micro_usd",""), input_hash=b["input_sha256"]))
            old = b["effort"]
    finally:
        if baseline is not control:
            baseline.close()
        control.close()
        policy.close()
    return rows


if __name__ == "__main__":
    # Only E comes from real E histories. Other batches are supplemental stress tests.
    payload = {}
    for run, arm in (("policy06","E"), ("policy06","C"), ("dynamic04","session")):
        payload[arm] = {d.name:trajectory(d,arm) for d in (ROOT.parent/run/"runs"/arm).glob("*")
                        if (d/"generated.json").exists()}
    json.dump(payload, sys.stdout, separators=(",", ":"))
