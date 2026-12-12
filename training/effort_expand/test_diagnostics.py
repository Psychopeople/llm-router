import json

import pytest

from .diagnostics import failures
from .quality import count_errors
from training.effort_pilot.prepare import write


def test_tool_observations_keep_only_structured_evidence(tmp_path):
    pair = [{"role":"assistant", "extra":{"calibration_id":"k"}},
            {"role":"tool","extra":{"exception_info":"Command contained private text and timed out after 60 seconds"}}]
    write(tmp_path/"trajectory.json",dict(messages=pair))
    action = dict(calibration_id="k", action_ms=60019., exit_code=-1, exception=True)
    target = tmp_path/"actions.jsonl"
    target.write_text(json.dumps(action)+"\n")
    errors = failures(tmp_path)
    assert errors == [dict(key="k", timeout_seconds=60., action_ms=60019., exit_code=-1)]
    assert count_errors(errors) == dict(exceptions=1, timeouts=1)
    target.write_text(json.dumps(dict(action,calibration_id="other"))+"\n")
    with pytest.raises(ValueError):
        failures(tmp_path)


def test_natural_end_and_snapshot_gap_are_distinct():
    from .quality import truncation
    task = {"case":{"split":"validation"}}
    context = {"job":"G206","end":{"status":"Submitted","steps":5}}
    early = [dict(stage="early",first_step=3)]*3
    assert truncation(context,task,early)["branches"] == 3
    with pytest.raises(ValueError):
        truncation(context,task,[])
    with pytest.raises(ValueError):
        truncation(context,task,early+[dict(stage="later",first_step=5)]*3)
    full = dict(context,end=dict(status="Captured",steps=4))
    assert truncation(full,task,early+[dict(stage="later",first_step=5)]*6) is None
    with pytest.raises(ValueError):
        truncation(full,task,early)
    assert truncation(context,{"case":{"window":[6,9,12],"split":"train"}},[])["branches"] == 0


def test_inspect_timeout_counts_without_adding_outcome_features(tmp_path):
    from .report import branch_diagnostics
    folder = tmp_path/"dataset/diagnostics/train"
    folder.mkdir(parents=True)
    events = [{"timeout_seconds":60}, {"timeout_seconds":None}]
    write(folder/"G101.json",{"arms":{"G101A1/low":{"exceptions":events}}})
    rows = [dict(split="train",episode="G101",point="G101A1",effort="low")]
    assert branch_diagnostics(tmp_path,rows,1) == {"G101A1/low":1}
    assert "timeouts" not in rows[0]
    with pytest.raises(ValueError,match="diagnostic"):
        branch_diagnostics(tmp_path,rows,2)
    with pytest.raises(ValueError,match="diagnostic"):
        branch_diagnostics(tmp_path,[dict(rows[0],effort="high")],1)
