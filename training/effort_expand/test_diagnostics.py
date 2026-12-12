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
