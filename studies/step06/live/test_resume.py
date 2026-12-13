import json

import pytest

from .resume import interrupted


def test_only_manual_selection_of_transport_failure(tmp_path):
    example = dict(calibration_id="id", outcome="error", error_class="InternalServerError")
    (tmp_path/"attempts.jsonl").write_text(json.dumps(example))
    (tmp_path/"prediction.json").write_text('{"model_patch": ""}')
    end = {"messages": [{"extra": {"error": "RemoteProtocolError"}}]}
    (tmp_path/(tmp_path.name+".traj.json")).write_text(json.dumps(end))
    assert interrupted(tmp_path, []) is None
    assert interrupted(tmp_path, ["id"]) == "id"
    for key, val in [("outcome", "action"), ("estimate", 0.04), ("error_class", "other")]:
        (tmp_path/"attempts.jsonl").write_text(json.dumps({**example, key: val}))
        with pytest.raises(ValueError):
            interrupted(tmp_path, ["id"])
